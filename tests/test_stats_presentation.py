from copy import deepcopy
import hashlib
from io import BytesIO
import unittest
from zipfile import ZipFile

import crosstab_parser
import survey_plan
from app.services.report_render import _prep_export_md, _prep_feishu_export_md, markdown_to_docx
from app.services.stats_presentation import (
    CATEGORY_ROLLUP_NOTE,
    fold_categorical_tables,
    inject_qualitative_stats,
    is_category_rollup_note,
    parse_partial_stats_spec,
    parse_scale_selection,
    render_qualitative_stats_by_part,
    render_stats_appendix,
    scale_options,
)
from survey_stats import build_comparison_fact_catalog, build_scale_distribution_catalog, compute, structured_tables


TRACK_PROFILE_LABEL = "**按「最常玩的英雄职业」分组（量表均值对比）**"
LOW_SHARE_TABLE = """| 选项 | 频数 | 占比 |
| --- | --- | --- |
| 主选项 | 980 | 98.0% |
| 其他 | 12 | 1.2% |
| 边界 | 5 | 0.5% |
| 小项 A | 2 | 0.2% |
| 小项 B | 1 | 0.1% |
""".rstrip()
LOW_SHARE_NOTE = "所有占比低于 0.5% 的选项已汇入“其他”（共 2 项，合计 0.3%）；完整明细可以通过追问功能获取。"


def _track_profile_stats(*, flat=False, uneven=False):
    tracks = ["曲目 A", "曲目 B", "曲目 C"]
    profile = "最常玩的英雄职业"
    plan = {
        "columns": [
            *[{"index": i, "name": name, "role": "scale", "min": 1, "max": 5} for i, name in enumerate(tracks)],
            {"index": 3, "name": profile, "role": "single_choice", "use_as_profile": True,
             "profile_scope": "analysis", "options": ["坦克", "法师", "辅助|游走"]},
        ],
        "parts": [{"name": "音乐", "column_indexes": [0, 1, 2]}],
    }
    rows = [
        ["配乐评分", "配乐评分", "配乐评分", profile],
        *[[3 if flat else 2, 3, 3 if flat else 5, "坦克"] for _ in range(5)],
        *[[3 if flat else 4, 3, 3 if flat else 2, "法师"] for _ in range(4)],
        [3 if flat else 4, 4, 3 if flat else 2, "法师"],
        *[[4, 3, 4, "辅助|游走"] for _ in range(2)],
    ]
    if uneven:
        rows[1][1] = ""
        for row in rows[-2:]:
            row[2] = ""
    stats, _ = compute(rows, plan)
    return stats, plan, {
        "scale_distributions": build_scale_distribution_catalog(rows, plan),
        "comparison_catalog": build_comparison_fact_catalog(rows, plan),
    }


class StatsPresentationTests(unittest.TestCase):
    def test_rollup_uses_strict_threshold_and_preserves_existing_other(self):
        result = fold_categorical_tables(LOW_SHARE_TABLE)
        self.assertIn("| 其他 | 12 | 1.2% |", result)
        self.assertIn("| 边界 | 5 | 0.5% |", result)
        self.assertTrue(result.endswith(f"| 其他（占比 < 0.5% 项） | 3 | 0.3% |\n\n> {LOW_SHARE_NOTE}"))
        self.assertNotIn("小项", result)
        self.assertEqual(fold_categorical_tables(result), result)

        rare_other = LOW_SHARE_TABLE.replace("| 其他 | 12 | 1.2% |", "| **其他** | 4 | 0.4% |")
        folded = fold_categorical_tables(rare_other)
        self.assertEqual(folded.count("| 其他 |"), 1)
        self.assertIn("| 其他 | 7 | 0.7% |", folded)
        self.assertIn("共 3 项，合计 0.7%", folded)

        lone_rare = LOW_SHARE_TABLE.rsplit("\n", 1)[0]
        self.assertEqual(fold_categorical_tables(lone_rare), lone_rare)

    def test_rollup_appendix_and_export_keep_raw_blocks_for_follow_up(self):
        table = LOW_SHARE_TABLE.replace("选项 | 频数", "画像取值 | 频数")
        blocks = [{"title": "画像", "part": "Part 1 概况", "table_markdown": table}]
        raw_blocks = deepcopy(blocks)
        appendix = render_stats_appendix(blocks, "python")
        self.assertEqual(blocks, raw_blocks)
        self.assertIn(LOW_SHARE_NOTE, appendix)
        self.assertNotIn("小项 A", appendix)
        for prepare in (_prep_export_md, _prep_feishu_export_md):
            with self.subTest(prepare=prepare.__name__):
                body = "# 合成报告\n\n### 样本画像\n\n" + table
                export = prepare(body, "standard")
                self.assertIn(LOW_SHARE_NOTE, export)
                self.assertNotIn("小项 A", export)
                self.assertIn("小项 A", body)
                with ZipFile(BytesIO(markdown_to_docx(export))) as archive:
                    document = archive.read("word/document.xml").decode()
                self.assertIn(LOW_SHARE_NOTE, document)
                self.assertIn("其他（占比 &lt; 0.5% 项）", document)

    def test_rollup_supports_percent_only_and_embedded_counts(self):
        table = "| 类别 | 总体 |\n| --- | --- |\n| A | 990 (99%) |\n| B | 1 人 (0.15%) |\n| C | 2人次（0.20％） |"
        rendered = fold_categorical_tables(table)
        self.assertIn("| 其他 | 0.4% (3) |", rendered)
        self.assertIn("共 2 项，合计 0.4%", rendered)
        percent_only = table.replace("总体", "占比").replace("1 人 (0.15%)", "0.15%").replace("2人次（0.20％）", "0.20％")
        self.assertIn("| 其他 | 0.4% |", fold_categorical_tables(percent_only))
        self.assertTrue(is_category_rollup_note(f"> {CATEGORY_ROLLUP_NOTE}"))

        compact_table = "选项 | 占比\n--- | ---\n甲 | 100%\n乙 | 0.01%\n丙 | 0.02%"
        rendered = fold_categorical_tables(compact_table)
        self.assertTrue(rendered.startswith("| 选项 | 占比 |\n| --- | --- |\n| 甲 | 100% |"))
        self.assertIn("| 其他 | 0.0% |", rendered)

    def test_scale_matrix_cross_table_and_fenced_examples_are_excluded(self):
        scale = "| 取值 | 频数 | 占比 |\n| --- | --- | --- |\n| 1 | 2 | 0.2% |\n| 2 | 3 | 0.3% |\n| 3 | 10 | 1.0% |\n| 4 | 10 | 1.0% |\n| 5 | 975 | 97.5% |"
        cross = LOW_SHARE_TABLE.replace("频数 | 占比", "A 组占比 | B 组占比")
        matrix = "### 2.1 矩阵题\n\n" + LOW_SHARE_TABLE
        for markdown in (scale, scale.replace("取值", "分值"), scale.replace("取值", "评分"),
                         scale.replace("取值", "分数"), cross, matrix, f"```md\n{LOW_SHARE_TABLE}\n```"):
            with self.subTest(markdown=markdown):
                self.assertEqual(fold_categorical_tables(markdown), markdown)

    def test_comparison_selection_controls_previous_tables(self):
        columns = [{"index": i, "name": name, "role": "scale", "min": 1, "max": 5}
                   for i, name in enumerate(("曲目 A", "曲目 B", "曲目 C"))]
        plan = {"columns": columns, "parts": [{"name": "音乐", "column_indexes": [0, 1, 2]}]}
        rows = [[col["name"] for col in columns], *[[1, 2, 4]] * 5, *[[5, 4, 3]] * 5]
        pool = build_scale_distribution_catalog(rows, plan)
        for dist in pool:
            del dist["stddev"]  # Older distributions can still determine it from the exact counts.
        options = scale_options(pool, plan)
        stats, _ = compute(rows, plan)
        cross = (
            "\n\n**按画像分组**\n\n| 画像取值 | 样本量 | 均值 |\n| --- | --- | --- |\n"
            "| 甲 | 5 | 1.00 |\n| 乙 | 5 | 5.00 |\n\n"
        )
        stats = stats.replace("### 曲目 B", cross + "### 曲目 B")
        for keep_single, keep_cross in ((False, True), (False, False), (True, True)):
            raw = ('{"action":"combine","question_ids":["p1-q0","p1-q1"],'
                   f'"keep_single":{str(keep_single).lower()},"keep_cross":{str(keep_cross).lower()}' + '}')
            spec = parse_partial_stats_spec(raw, options)
            selected = parse_scale_selection(spec["question_ids"], options)
            result = render_qualitative_stats_by_part(stats, plan, comparison=(spec, selected))["Part 1 音乐"]
            self.assertIn("**评分横向对比**", result)
            self.assertNotIn("### 量表评分对比", result)
            self.assertIn("| 曲目 A | 3.00 | 3 | 2.00 | 10 | 5 (50.0%)", result)
            self.assertIn("**曲目 C**", result)
            self.assertEqual("**曲目 B**" in result, keep_single)
            self.assertEqual("**按画像分组**" in result, keep_cross)

    def test_default_comparison_preserves_meaningful_cross_tables_and_other_dimensions(self):
        ratings = ["概念1 适合作为配乐的程度", "概念2 适合作为配乐的程度", "可玩性", "趣味性", "难度"]
        plan = {
            "columns": [
                *[{"index": index, "name": name, "role": "scale", "min": 1, "max": 5}
                  for index, name in enumerate(ratings)],
                {"index": 5, "name": "模式", "role": "single_choice", "use_as_profile": True,
                 "profile_scope": "analysis", "options": ["排位", "娱乐"]},
            ],
            "parts": [{"name": "评价", "column_indexes": list(range(5))}],
        }
        rows = [[*ratings, "模式"], *[[2, 3, 3, 4, 5, "排位"]] * 5, *[[5, 4, 3, 4, 5, "娱乐"]] * 5]
        stats, _ = compute(rows, plan)
        report = inject_qualitative_stats(
            "## Part 1 评价\n\n这里是正文。", stats, plan,
            scale_distributions=build_scale_distribution_catalog(rows, plan),
            comparison_catalog=build_comparison_fact_catalog(rows, plan),
        )

        self.assertEqual(report.count("| 量表题目 | 均值 |"), 1)
        cross_label = "**按「模式」分组（量表均值对比）**"
        self.assertEqual(report.count(cross_label), 1)
        self.assertIn("| 排位 | 5 | 2.00 | 3.00 |", report)
        self.assertIn("| 娱乐 | 5 | 5.00 | 4.00 |", report)
        self.assertIn("| 概念1 适合作为配乐的程度 | 3.50 | 3.5 | 1.50 |", report)
        self.assertIn("| 概念2 适合作为配乐的程度 | 3.50 | 3.5 | 0.50 |", report)
        for name in ratings[:2]:
            self.assertNotIn(f"**{name}**", report)
        for name in ratings[2:]:
            self.assertIn(f"**{name}**\n\n- 均值:", report)
        self.assertNotIn("\n### ", report)

    def test_profile_comparison_includes_all_tracks_and_retains_small_samples(self):
        stats, plan, scale_stats = _track_profile_stats()
        for explicit in (False, True):
            with self.subTest(explicit_comparison=explicit):
                comparison = None
                if explicit:
                    options = scale_options(scale_stats["scale_distributions"], plan)
                    selection = parse_scale_selection(["p1-q0", "p1-q1", "p1-q2"], options)
                    comparison = ({"keep_single": True, "keep_cross": True}, selection)
                result = render_qualitative_stats_by_part(stats, plan, comparison=comparison, **scale_stats)["Part 1 音乐"]
                self.assertEqual(result.count(TRACK_PROFILE_LABEL), 1)
                self.assertIn(
                    "| 画像取值 | 样本量 | 曲目 A 均值 | 曲目 B 均值 | 曲目 C 均值 |", result,
                )
                self.assertIn("| 坦克 | 5 | 2.00 | 3.00 | 5.00 |\n| 法师 | 5 | 4.00 | 3.20 | 2.00 |", result)
                self.assertIn(
                    "| 辅助\\|游走 | 2* | 4.00 | 3.00 | 4.00 |\n\n"
                    "> `*` 该画像取值的样本量 < 5，均值不稳定，谨慎解读", result,
                )
                self.assertNotIn("| 画像取值 | 样本量 | 均值 |", result)
                self.assertLess(result.index("| 量表题目 | 均值 |"), result.index(TRACK_PROFILE_LABEL))

    def test_profile_comparison_requires_a_meaningful_or_explicit_member(self):
        stats, plan, scale_stats = _track_profile_stats(flat=True)
        result = render_qualitative_stats_by_part(stats, plan, **scale_stats)["Part 1 音乐"]
        self.assertIn("| 量表题目 | 均值 |", result)
        self.assertNotIn(TRACK_PROFILE_LABEL, result)

        plan["cross_tabs"] = [{"target": "曲目 B"}]
        result = render_qualitative_stats_by_part(stats, plan, **scale_stats)["Part 1 音乐"]
        self.assertEqual(result.count(TRACK_PROFILE_LABEL), 1)
        self.assertIn("| 法师 | 5 | 3.00 | 3.20 | 3.00 |", result)

    def test_profile_comparison_keeps_per_track_counts_and_aligns_by_value(self):
        stats, plan, scale_stats = _track_profile_stats(uneven=True)
        result = render_qualitative_stats_by_part(stats, plan, **scale_stats)["Part 1 音乐"]
        self.assertIn("| 画像取值 | 样本量（曲目 A） | 曲目 A 均值 | 样本量（曲目 B） | 曲目 B 均值 |"
                      " 样本量（曲目 C） | 曲目 C 均值 |", result)
        self.assertIn("| 坦克 | 5 | 2.00 | 4* | 3.00 | 5 | 5.00 |\n| 法师 | 5 | 4.00 | 5 | 3.20 | 5 | 2.00 |", result)
        self.assertIn("| 辅助\\|游走 | 2* | 4.00 | 2* | 3.00 | — | — |", result)

    def test_profile_comparison_missing_a_table_preserves_all_available_tables(self):
        stats, plan, scale_stats = _track_profile_stats()
        stats = stats.rsplit(TRACK_PROFILE_LABEL, 1)[0]
        result = render_qualitative_stats_by_part(stats, plan, **scale_stats)["Part 1 音乐"]
        self.assertEqual(result.count(TRACK_PROFILE_LABEL), 2)
        self.assertEqual(result.count("| 画像取值 | 样本量 | 均值 |"), 2)
        self.assertIn("**曲目 B**", result)
        self.assertIn("| 法师 | 5 | 3.20 |", result)

    def test_default_matrix_comparisons_respect_part_range_and_available_counts(self):
        def matrix_column(index, group, maximum):
            return {"index": index, "name": f"{group} - 子项{index}", "role": "matrix_scale",
                    "matrix_group": group, "matrix_row": f"子项{index}", "min": 1, "max": maximum}

        columns = [matrix_column(i, "音乐" if i < 5 else "音效", 7 if i == 2 else 5) for i in range(7)]
        plan = {
            "columns": columns,
            "parts": [{"name": "评价", "column_indexes": [0, 1, 2, 3, 5, 6]},
                      {"name": "补充评价", "column_indexes": [4]}],
        }
        rows = [[col["name"] for col in columns], *[[3, 4, 6, 2.5, 2, 4, 5]] * 5]
        stats, _ = compute(rows, plan)
        parts = render_qualitative_stats_by_part(
            stats, plan, scale_distributions=build_scale_distribution_catalog(rows, plan),
        )
        primary = parts["Part 1 评价"]
        self.assertIn("**评分横向对比｜音乐（1–5 分）**", primary)
        self.assertIn("**评分横向对比｜音效（1–5 分）**", primary)
        self.assertEqual(primary.count("| 量表题目 | 均值 |"), 2)
        self.assertEqual(primary.count("| 子项0 |"), 1)
        self.assertEqual(primary.count("| 子项1 |"), 1)
        self.assertIn("| 子项2 | 5 | 6.00 |", primary)
        self.assertIn("| 子项3 | 5 | 2.50 |", primary)
        self.assertNotIn("评分横向对比", parts["Part 2 补充评价"])

    def test_injection_replaces_repeated_part_notice_and_preserves_other_quotes(self):
        stats = """## Part 1 评分
### 总体
| 取值 | 频数 | 占比 |
| --- | --- | --- |
| 4 | 5 | 100.0% |
"""
        report = """## Part 1 评分
**本节总结**
玩家普遍反馈积极。

> 本节仅用于理解定性样本，不作总体推断。
> 仅反映本次定性样本，不宜用于总体推断。
### 玩家反馈
> 这首曲子适合高光视频。
## Part 2 其他
> 这里是另一个章节的说明。
"""
        result = inject_qualitative_stats(report, stats)
        self.assertEqual(result.count("不作总体推断"), 1)
        self.assertNotIn("不宜用于总体推断", result)
        self.assertIn("> 这首曲子适合高光视频。", result)
        self.assertIn("> 这里是另一个章节的说明。", result)
        self.assertLess(result.index("以下统计"), result.index("### 玩家反馈"))

    def test_legacy_and_split_profile_plans_are_byte_identical(self):
        rows = [
            ["段位", "模式"],
            ["黄金", "排位"],
            ["白银", "娱乐"],
            ["黄金", "娱乐"],
        ]
        legacy = {
            "columns": [
                {
                    "index": 0,
                    "name": "段位",
                    "role": "profile_dim",
                    "options": ["黄金", "白银"],
                },
                {
                    "index": 1,
                    "name": "模式",
                    "role": "single_choice",
                    "options": ["排位", "娱乐"],
                },
            ],
            "parts": [{"name": "整体", "column_indexes": [0, 1]}],
            "cross_tabs": [{"profile_index": 0, "question_index": 1}],
            "open_questions": [],
        }
        current = deepcopy(legacy)
        current["columns"][0]["role"] = "single_choice"
        current["columns"][0]["use_as_profile"] = True

        self.assertEqual(
            survey_plan.render_plan_for_user(legacy, rows[0]),
            survey_plan.render_plan_for_user(current, rows[0]),
        )
        self.assertEqual(compute(rows, legacy), compute(rows, current))

    def test_no_profile_plan_and_stats_match_pre_change_golden_bytes(self):
        rows = [["模式", "反馈"], ["A", "好"], ["B", ""]]
        plan = {
            "columns": [
                {
                    "index": 0,
                    "name": "模式",
                    "role": "single_choice",
                    "options": ["A", "B"],
                },
                {"index": 1, "name": "反馈", "role": "open_text"},
            ],
            "parts": [{"name": "整体", "column_indexes": [0, 1]}],
            "cross_tabs": [],
            "open_questions": [],
        }

        rendered = survey_plan.render_plan_for_user(plan, rows[0])
        stats_md, _ = compute(rows, plan)

        self.assertEqual(
            hashlib.sha256(rendered.encode("utf-8")).hexdigest(),
            "bb9c43cae1d2b9c0a242f82f3ac7c76832e803050872ffbe05c170af6c9c689a",
        )
        self.assertEqual(
            hashlib.sha256(stats_md.encode("utf-8")).hexdigest(),
            "07a1454b4bc7472280958d309f40ca8bb2932ec42c8d1b6c2bef1a470a568508",
        )

    def test_label_profile_is_only_attached_to_open_text_evidence(self):
        rows = [
            ["熟练英雄", "段位", "反馈"],
            ["Layla, Miya", "黄金", "操作顺手"],
            ["Bruno", "白银", "需要优化"],
        ]
        plan = {
            "columns": [
                {
                    "index": 0,
                    "name": "熟练英雄",
                    "role": "open_text",
                    "use_as_profile": True,
                    "profile_scope": "label",
                },
                {
                    "index": 1,
                    "name": "段位",
                    "role": "single_choice",
                    "use_as_profile": True,
                    "profile_scope": "analysis",
                },
                {"index": 2, "name": "反馈", "role": "open_text"},
            ],
            "parts": [{"name": "整体", "column_indexes": [0, 1, 2]}],
        }

        stats_md, open_text = compute(rows, plan)
        overview = stats_md.split("## Part 1", 1)[0]

        self.assertIn("### 段位", overview)
        self.assertNotIn("### 熟练英雄", overview)
        self.assertNotIn("按「熟练英雄」分组", stats_md)
        self.assertEqual(
            open_text[2][0]["profile"],
            {"熟练英雄": "Layla, Miya", "段位": "黄金"},
        )

    def test_multi_choice_profile_counts_each_selected_group_with_overlap_note(self):
        rows = [
            ["常玩位置", "模式", "评分"],
            ["发育路,游走", "排位", "5"],
            ["发育路", "娱乐", "3"],
            ["游走", "排位", "4"],
        ]
        plan = {
            "columns": [
                {
                    "index": 0,
                    "name": "常玩位置",
                    "role": "multi_choice",
                    "use_as_profile": True,
                    "profile_scope": "analysis",
                    "options": ["发育路", "游走"],
                    "delimiter": ",",
                },
                {"index": 1, "name": "模式", "role": "single_choice", "options": ["排位", "娱乐"]},
                {"index": 2, "name": "评分", "role": "scale", "min": 1, "max": 5},
            ],
            "parts": [{"name": "整体", "column_indexes": [0, 1, 2]}],
        }

        stats_md, _ = compute(rows, plan)

        self.assertIn("| 发育路 | 2 | 66.7% |", stats_md)
        self.assertIn("| 游走 | 2 | 66.7% |", stats_md)
        self.assertIn("各分组人数有重叠，合计可能超过样本量", stats_md)
        self.assertIn("| 发育路 | 1* (50.0%) | 1* (50.0%) | 2 |", stats_md)
        self.assertIn("| 游走 | 2* (100.0%) | 0 (0.0%) | 2 |", stats_md)
        self.assertIn("| 发育路 | 2* | 4.00 |", stats_md)
        self.assertIn("| 游走 | 2* | 4.50 |", stats_md)

    def test_filtered_parts_use_aliases_and_keep_open_text_segments(self):
        rows = [
            ["模式", "原因", "满意度"],
            ["Orta Buton Modu", "大小正好", "5"],
            ["Varsayılan Mod", "已经习惯", "3"],
            ["Orta Buton Modu", "不挡视野", "4"],
        ]
        plan = {
            "columns": [
                {
                    "index": 0,
                    "name": "控制模式",
                    "role": "single_choice",
                    "options": ["中等按钮模式", "默认模式"],
                    "value_aliases": {
                        "中等按钮模式": ["Orta Buton Modu"],
                        "默认模式": ["Varsayılan Mod"],
                    },
                },
                {"index": 1, "name": "选择原因", "role": "open_text"},
                {"index": 2, "name": "满意度", "role": "scale", "min": 1, "max": 5},
            ],
            "parts": [
                {"name": "整体选择", "column_indexes": [0]},
                {
                    "name": "中等按钮反馈",
                    "column_indexes": [1, 2],
                    "filter": {"column_index": 0, "allowed_options": ["中等按钮模式"]},
                },
                {
                    "name": "默认模式反馈",
                    "column_indexes": [1, 2],
                    "filter": {"column_index": 0, "allowed_options": ["默认模式"]},
                },
            ],
        }

        stats_md, open_text = compute(rows, plan)

        self.assertIn("## Part 2 中等按钮反馈", stats_md)
        self.assertIn("本 Part 有效人群 2 人", stats_md)
        self.assertIn("## Part 3 默认模式反馈", stats_md)
        self.assertIn("本 Part 有效人群 1 人", stats_md)
        self.assertEqual(open_text[1][0]["segments"]["0"], "中等按钮模式")
        self.assertEqual(open_text[1][1]["segments"]["0"], "默认模式")

    def test_missing_multichoice_delimiter_prefers_normalized_newlines(self):
        rows = [
            ["剧情认知"],
            ["Origin story\nFaction split"],
            ["Origin story"],
        ]
        plan = {
            "columns": [{
                "index": 0,
                "name": "剧情认知",
                "role": "multi_choice",
                "options": ["起源故事", "阵营分裂"],
                "value_aliases": {
                    "起源故事": ["Origin story"],
                    "阵营分裂": ["Faction split"],
                },
            }],
            "parts": [{"name": "剧情认知", "column_indexes": [0]}],
        }

        stats_md, _ = compute(rows, plan)

        self.assertIn("| 起源故事 | 2 | 100.0% |", stats_md)
        self.assertIn("| 阵营分裂 | 1 | 50.0% |", stats_md)
        self.assertNotIn("Origin story", stats_md)

    def test_python_stats_builds_bar_and_matrix_heatmap(self):
        stats_md = """## Part 1 使用情况

### 使用频率

| 选项 | 人数 | 占比 |
|---|---|---|
| 每天 | 6 | 60.0% |
| 偶尔 | 4 | 40.0% |

### 功能评价

| 子项 | 满意 | 一般 | 回答人数 |
|---|---|---|---|
| 易用性 | 8 (80.0%) | 2 (20.0%) | 10 |
| 稳定性 | 5 (50.0%) | 5 (50.0%) | 10 |
"""

        blocks = structured_tables(stats_md)

        self.assertEqual([block["chart"]["type"] for block in blocks], ["bar", "heatmap"])
        self.assertEqual(blocks[0]["chart"]["series"][0]["values"], [60.0, 40.0])
        self.assertEqual(blocks[1]["chart"]["values"], [[80.0, 20.0], [50.0, 50.0]])

    def test_appendix_has_every_table_without_chart_payload(self):
        blocks = [{
            "title": "使用频率",
            "part": "Part 1 使用情况",
            "chart": {
                "type": "bar",
                "labels": ["每天"],
                "series": [{"name": "占比", "values": [60.0]}],
            },
            "table_markdown": "| 选项 | 占比 |\n|---|---|\n| 每天 | 60.0% |",
        }]

        appendix = render_stats_appendix(blocks, "python")
        legacy_chart = (
            '```stats-chart\n'
            '{"title":"使用频率","type":"bar"}\n'
            '```\n\n'
        )
        exported = _prep_export_md(
            "# 报告\n\n" + legacy_chart + appendix,
            mode="quantitative",
        )

        self.assertIn("平台 Python 自动计算", appendix)
        self.assertNotIn("stats-chart", appendix)
        self.assertNotIn("统计图", appendix)
        self.assertIn("| 每天 | 60.0% |", exported)
        self.assertNotIn("stats-chart", exported)
        self.assertNotIn("定性分析结果", exported)

    def test_external_crosstab_builds_bar_and_matrix_heatmap(self):
        parsed = {
            "segments": [{"label": "总体"}, {"label": "男性"}],
            "questions": [
                {
                    "name": "使用频率",
                    "options": [
                        {"label": "每天", "values": {"总体": 0.6, "男性": 0.7}},
                        {"label": "偶尔", "values": {"总体": 0.4, "男性": 0.3}},
                    ],
                },
                {
                    "name": "功能评价-易用性",
                    "matrix_group": "功能评价",
                    "sub_item": "易用性",
                    "options": [
                        {"label": "满意", "values": {"总体": 0.8}},
                        {"label": "一般", "values": {"总体": 0.2}},
                    ],
                },
                {
                    "name": "功能评价-稳定性",
                    "matrix_group": "功能评价",
                    "sub_item": "稳定性",
                    "options": [
                        {"label": "满意", "values": {"总体": 0.5}},
                        {"label": "一般", "values": {"总体": 0.5}},
                    ],
                },
            ],
        }

        blocks = crosstab_parser.structured_tables(parsed)

        self.assertEqual([block["chart"]["type"] for block in blocks], ["bar", "heatmap"])
        self.assertEqual(blocks[1]["chart"]["values"], [[80.0, 20.0], [50.0, 50.0]])

    def test_qualitative_stats_are_inserted_once_inside_each_part_without_charts(self):
        stats_md = """## 画像维度概览

### 好友数量

| 取值 | 频数 | 占比 |
|---|---|---|
| 1~5 | 36 | 60.0% |
| 6~10 | 24 | 40.0% |

## Part 1 聊天意愿

### 聊天意愿评分

- 均值: **3.73**, 中位数: 4, 标准差: 1.07
- 有效数字回答: 60 条

| 取值 | 频数 | 占比 |
|---|---|---|
| 4 | 30 | 50.0% |
| 3 | 18 | 30.0% |
| 2 | 12 | 20.0% |

**按「好友数量」分组（量表均值对比）**

| 画像取值 | 样本量 | 均值 | 中位数 | 标准差 |
|---|---|---|---|---|
| 1~5 | 36 | 3.50 | 4 | 1.10 |
| 6~10 | 24 | 4.10 | 4 | 0.80 |
"""
        report_md = """# 报告

## Part 1 聊天意愿

**本节总结：**

1. **总体积极**：多数玩家愿意聊天。

**使用现状与人群分层**

现有主题分析继续保留。
"""

        blocks = render_qualitative_stats_by_part(stats_md)
        result = inject_qualitative_stats(report_md, stats_md)

        self.assertNotIn("### 辅助统计", blocks["Part 1 聊天意愿"])
        self.assertNotIn("### 辅助统计", result)
        self.assertIn("**好友数量**", result)
        self.assertIn("**聊天意愿评分**", result)
        self.assertIn("| 6~10 | 24 | 4.10 | 4 | 0.80 |", result)
        self.assertNotIn("**基础解读：**", result)
        self.assertNotIn("stats-chart", result)
        self.assertLess(result.index("**好友数量**"), result.index("**使用现状与人群分层**"))


if __name__ == "__main__":
    unittest.main()
