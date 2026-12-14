from copy import deepcopy
import unittest

import survey_stats


class PlaintextScaleStatisticsTests(unittest.TestCase):
    def test_parse_scores_with_units_and_descriptions(self):
        cases = {
            "0": 0,
            "5": 5,
            " -1.25 ": -1.25,
            "5分": 5,
            "5.0 分": 5,
            "1-非常不满意": 1,
            "5-非常满意": 5,
            "5 - 非常满意": 5,
            "5—非常满意": 5,
            "5: 非常满意": 5,
            "5：非常满意": 5,
            "4（比较满意）": 4,
            "5(非常满意)": 5,
            "5分（非常满意）": 5,
            "4分(比较满意)": 4,
            "3.5分": 3.5,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(survey_stats._parse_scale_number(raw), expected)

    def test_reject_ranges_dates_and_text_without_aliases(self):
        for raw in (
            "1-5", "1 - 5分", "1~5", "1–5", "1—5", "1-.5", "1（5）", "5:30",
            "2026-12-14", "2026-12月14日", "非常满意", "5分钟", "", "NaN", "Infinity", "1e999",
        ):
            with self.subTest(raw=raw):
                self.assertIsNone(survey_stats._parse_scale_number(raw))

    def test_scale_table_profile_crosstab_and_comparison_use_aliases(self):
        rows = [
            ["地区", "满意度", "满意度"],
            ["甲", "1-非常不满意", "5分"],
            ["甲", "5-非常满意", "比较满意"],
            ["乙", "非常满意", "4（比较满意）"],
            ["乙", "3.5分", "2026-12-14"],
            ["乙", "1-5", "无分值"],
            ["乙", "", ""],
        ]
        original = deepcopy(rows)
        plan = {
            "columns": [
                {"index": 0, "name": "地区", "role": "profile_dim"},
                {"index": 1, "name": "方案1满意度", "role": "scale", "min": 1, "max": 5,
                 "value_aliases": {"5": ["非常满意"]}},
                {"index": 2, "name": "方案2满意度", "role": "scale", "min": 1, "max": 5,
                 "value_aliases": {"4分": ["比较满意", "5分"]}},
            ],
            "parts": [{"name": "评分", "column_indexes": [1, 2]}],
        }

        markdown, _ = survey_stats.compute(rows, plan)
        self.assertIn("有效数字回答: 4 条", markdown)
        self.assertIn("非数字回答（已剔除均值计算）: 1 条", markdown)
        self.assertIn("- 均值: **4.00**, 中位数: 4, 标准差: 0.00", markdown)
        self.assertIn("| 甲 | 2* | 3.00 | 3 | 2.00 |", markdown)
        self.assertIn("| 乙 | 2* | 4.25 | 4.25 | 0.75 |", markdown)
        self.assertIn("| 甲 | 2* | 4.00 | 4 | 0.00 |", markdown)
        self.assertIn("> 另有 2 条非数字回答未参与计算", markdown)
        comparison, = survey_stats.build_comparison_fact_catalog(rows, plan)
        self.assertEqual([member["value"] for member in comparison["members"]], [3.625, 4.0])
        self.assertEqual(rows, original)

    def test_scale_distribution_catalog_full_output_after_part_filter(self):
        rows = [
            ["地区", "满意度", "响应速度", "无有效分值"],
            ["甲", "1-非常不满意", "比较满意", "比较满意"],
            ["甲", "非常满意", "2分", "1-5"],
            ["甲", "2026-12-14", "", ""],
            ["乙", "2分", "5分", "4分"],
        ]
        plan = {
            "columns": [
                {"index": 0, "name": "地区", "role": "single_choice"},
                {"index": 1, "role": "scale", "min": 1, "max": 5,
                 "value_aliases": {"5": ["非常满意"]}},
                {"index": 2, "name": "响应速度评分", "role": "matrix_scale", "min": 1, "max": 5,
                 "matrix_group": "客服体验", "matrix_row": "响应速度",
                 "value_aliases": {"4": ["比较满意"]}},
                {"index": 3, "role": "matrix_scale", "matrix_group": "客服体验"},
            ],
            "parts": [{"name": "甲地区", "column_indexes": [1, 2, 3],
                       "filter": {"column_index": 0, "allowed_options": ["甲"]}}],
        }
        common = {
            "part_index": 1, "part_name": "甲地区", "scale_min": 1, "scale_max": 5,
            "n": 2, "mean": 3.0, "median": 3.0, "outliers": {},
            "top2_pct": 50.0, "boxplot_eligible": False,
        }

        self.assertEqual(survey_stats.build_scale_distribution_catalog(rows, plan), [
            {**common, "col_index": 1, "question_name": "满意度", "short_label": "满意度",
             "role": "scale", "matrix_group": None, "stddev": 2.0, "q1": 2.0, "q3": 4.0, "iqr": 2.0,
             "whisker_low": 1.0, "whisker_high": 5.0, "top1_pct": 50.0,
             "counts": {"1": 1, "2": 0, "3": 0, "4": 0, "5": 1}},
            {**common, "col_index": 2, "question_name": "响应速度评分", "short_label": "响应速度",
             "role": "matrix_scale", "matrix_group": "客服体验", "stddev": 1.0, "q1": 2.5, "q3": 3.5,
             "iqr": 1.0, "whisker_low": 2.0, "whisker_high": 4.0, "top1_pct": 0.0,
             "counts": {"1": 0, "2": 1, "3": 0, "4": 1, "5": 0}},
        ])

    def test_matrix_scale_full_output_with_partial_and_entirely_unparsed_items(self):
        headers = ["响应速度", "解决问题", "空白子项"]
        body = [["非常满意", "1-5", " "], ["3.5分", "非常满意", None], ["2026-12-14", ""]]
        members = [
            {"index": 0, "min": 1, "max": 5, "value_aliases": {"5": ["非常满意"]}},
            {"index": 1},
            {"index": 2},
        ]

        self.assertEqual(survey_stats._render_matrix("客服体验", "matrix_scale", members, headers, body),
                         "\n".join([
                             "### 客服体验",
                             "",
                             "矩阵打分（每个子项一行，量程 1–5）：",
                             "",
                             "| 子项 | 样本量 | 均值 | 中位数 | 标准差 |",
                             "|---|---|---|---|---|",
                             "| 响应速度 | 2* | 4.25 | 4.25 | 0.75 |",
                             "| 解决问题 | 0 | — | — | — |",
                             "| 空白子项 | 0 | — | — | — |",
                             "",
                             "> `*` 该子项有效样本量 < 5，均值不稳定，谨慎解读",
                             "",
                             "> 共 3 条非空回答未能转为分值，未计入矩阵打分统计。",
                             "",
                             "> （矩阵题 × 画像维度的交叉分析本期暂未提供）",
                         ]))


if __name__ == "__main__":
    unittest.main()
