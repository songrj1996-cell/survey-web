"""题型识别的确定性结构校正规则。"""
import unittest
from copy import deepcopy

from app.services.question_detect import (
    _build_column_detect_query,
    _enrich_questions,
    _group_googleform_matrix,
    _heuristic_questions,
    _heuristic_type,
    _reconcile_matrix_ranking_questions,
    _reconcile_question_roles,
    _sanitize_choice_options,
    has_identifier_column_evidence,
)
from app.core.ranking import diagnose_matrix_ranking, parse_rank_value


class QuestionDetectTests(unittest.TestCase):
    def test_identifier_detection_requires_header_and_value_evidence(self):
        cases = [
            ("您在 ADV Server 上的账号 ID 和服务器是什么？", ["12345678 (3021)"] * 5, "id"),
            ("请提供您所组织赛事的 ID", ["T-88291", "T-88292", "T-88293", "T-88294", ""], "id"),
            ("联系方式", ["dev@example.test", "+86 123456789", "@player01"], "id"),
            ("请详细说明您的反馈", ["账号 ID 在登录后突然消失，不能创建比赛，重新登录也没有帮助。"] * 3, "open_text"),
            ("请说明您在 ADV Server 遇到的账号问题及原因", ["登录反馈：" + "始终无法加载服务器列表" * 3], "open_text"),
            ("请评价账号 ID 的显示", ["T-88291"] * 5, "single_choice"),
            ("账号ID_feedback", ["T-88291"] * 5, "single_choice"),
            ("Tournament ID", ["T-88291", "T-88292", "未找到，赛事页面上也没有显示入口"], "single_choice"),
            ("Room ID", ["R-101", "R-102", "R-103", "R-104", "赛事页面打不开，无法看到编号。"], "id"),
        ]
        for header, values, expected in cases:
            with self.subTest(header=header):
                self.assertEqual(_heuristic_type(header, values), expected)
                question = {"role": "open_text", "column_indexes": [0]}
                _reconcile_question_roles([[header], *[[value] for value in values]], [question])
                self.assertEqual(question["role"], "id" if expected == "id" else "open_text")
                if expected == "id":
                    self.assertTrue(question["low_confidence"])

    def test_identifier_details_and_compound_values_are_supported_safely(self):
        account = "您在 ADV Server 上的账号 ID 和服务器是什么？"
        event = "请提供您所组织赛事的 ID。（如果您组织了多场赛事，请提供与您的反馈相关的赛事 ID。）"
        english_event = "Tournament ID (enter the tournament ID related to your feedback)"
        mixed_ids = [
            "98765432 57014", "11223344 / 57001", "102938, 102939",
            "102938、102939", "ID: 12345678 Server: 3021", "12345678（3021）",
            "无", "N/A", "none", None, "",
        ]
        for header in (account, event, english_event):
            with self.subTest(header=header):
                self.assertTrue(has_identifier_column_evidence(header, mixed_ids, minimum_ratio=0.85))
                self.assertEqual(_heuristic_type(header, [v for v in mixed_ids if v is not None]), "id")
        for header in (
            "请详细说明您的反馈",
            "请说明账号相关问题及原因",
            "赛事 ID（也请详细说明您的反馈）",
            "Account ID (also describe any issues)",
        ):
            with self.subTest(header=header):
                self.assertFalse(has_identifier_column_evidence(header, mixed_ids))
        self.assertFalse(has_identifier_column_evidence(account, ["无", "N/A", "none", None]))
        self.assertFalse(has_identifier_column_evidence(account, [
            "lag 1234", "Login crashed in version 1234.", "2026 is worse than 2025", "1" * 61,
        ]))

    def test_enrichment_normalizes_profile_scope_without_rejecting_stale_combinations(self):
        questions = [
            {
                "name_zh": "熟练英雄",
                "role": "open_text",
                "use_as_profile": True,
                "profile_scope": "analysis",
                "column_indexes": [0],
            },
            {
                "name_zh": "用户编号",
                "role": "id",
                "use_as_profile": True,
                "profile_scope": "label",
                "column_indexes": [1],
            },
        ]

        result = _enrich_questions(questions, ["熟练英雄", "用户编号"], [])

        self.assertTrue(result[0]["use_as_profile"])
        self.assertEqual(result[0]["profile_scope"], "label")
        self.assertFalse(result[1]["use_as_profile"])
        self.assertNotIn("profile_scope", result[1])

    def test_profile_partial_aliases_recover_repeated_ranks_without_guessing_translation(self):
        counts = {"Epic": 3, "Mythical Glory": 31, "Mythical Immortal": 35,
                  "I don't play Ranked": 1, "Mythic": 8, "Legend": 4,
                  "Mythical Honor": 12, "Di bawah Epic": 1}
        rows = [["rank"]] + [[value] for value, count in counts.items() for _ in range(count)]
        q = {"role": "single_choice", "use_as_profile": True, "column_indexes": [0],
             "value_aliases": {"史诗以下": ["Di bawah Epic"], "不玩排位": ["I don't play Ranked"]}}
        result = _sanitize_choice_options(rows, [q])[0]
        self.assertEqual(len(result["options"]), 8)
        self.assertEqual(set(result["options_original"]), set(counts))
        self.assertNotIn("unmatched_values", result)
        self.assertIn("Mythical Immortal", result["options"])
        self.assertEqual(_sanitize_choice_options(rows, [deepcopy(result)])[0], result)

    def test_profile_complete_aliases_are_preserved_without_duplicate_raw_options(self):
        rows = [["rank"], ["Epic"], ["Epic"], ["Legend"], ["Legend"]]
        q = {"role": "single_choice", "use_as_profile": True, "column_indexes": [0], "options": ["史诗", "传奇"],
             "value_aliases": {"史诗": ["Epic"], "传奇": ["Legend"]}}
        result = _sanitize_choice_options(rows, [deepcopy(q)])[0]
        self.assertEqual(result["options"], q["options"])
        self.assertEqual(result["value_aliases"], q["value_aliases"])
        self.assertNotIn("unmatched_values", result)

    def test_profile_large_vocabularies_and_long_answers_stay_pending_even_without_options(self):
        cases = [
            [f"value {i}" for i in range(100)],
            [f"value {i}" for i in range(21) for _ in range(3)],
            ["Long free-text answer about different personal situations. " + str(i)
             for i in range(2) for _ in range(5)],
        ]
        for values in cases:
            for declared in ({}, {"options": ["Known"], "value_aliases": {"Known": ["Known"]}}):
                with self.subTest(distinct=len(set(values)), declared=bool(declared)):
                    rows = [["profile"]] + [[v] for v in values]
                    q = {"role": "single_choice", "use_as_profile": True, "column_indexes": [0], **deepcopy(declared)}
                    result = _sanitize_choice_options(rows, [q])[0]
                    self.assertEqual(result["options"], declared.get("options", []))
                    self.assertEqual(sum(v["count"] for v in result["unmatched_values"]), len(values))
                    self.assertTrue(all(v["suggested_handling"] == "review" for v in result["unmatched_values"]))

    def test_profile_rare_values_and_multiple_choice_combinations_are_not_auto_added(self):
        rows = [["profile"], *[["A"]]*5, *[["B"]]*5, ["rare"], ["Other"]]
        result = _sanitize_choice_options(rows, [{"role": "single_choice", "use_as_profile": True, "column_indexes": [0]}])[0]
        self.assertEqual(result["options"], ["A", "B"])
        self.assertEqual({x["value"] for x in result["unmatched_values"]}, {"rare", "Other"})
        rows = [["profile"], *[["A, B"]]*5, *[["B, C"]]*5]
        result = _sanitize_choice_options(rows, [{"role": "single_choice", "use_as_profile": True, "choice_mode": "multiple", "column_indexes": [0]}])[0]
        self.assertEqual(result["options"], [])
        self.assertEqual(len(result["unmatched_values"]), 2)

    def test_profile_recovery_requires_majority_coverage_and_respects_vocabulary_boundary(self):
        values = ["A"]*2 + ["B"]*2 + [f"rare {i}" for i in range(6)]
        result = _sanitize_choice_options([["profile"]]+[[v] for v in values],
                                         [{"role": "single_choice", "use_as_profile": True, "column_indexes": [0]}])[0]
        self.assertEqual(result["options"], [])
        values = [f"category {i}" for i in range(20) for _ in range(2)]
        result = _sanitize_choice_options([["profile"]]+[[v] for v in values],
                                         [{"role": "single_choice", "use_as_profile": True, "column_indexes": [0]}])[0]
        self.assertEqual(len(result["options"]), 20)

    def test_profile_query_requires_complete_categories_but_not_free_text_expansion(self):
        rows = [["rank"], ["Epic"], ["Legend"]]
        query = _build_column_detect_query(rows, _group_googleform_matrix(rows[0]))
        self.assertIn("固定分类须完整列出 options", query)
        self.assertIn("无法可靠翻译时保留原值", query)
        self.assertIn("不要逐条扩成标准选项", query)

    def test_rank_parser_accepts_only_explicit_rank_values(self):
        accepted = [1, 1.0, "1", "1.0", "Peringkat 1", "rank 1", "第1名"]
        self.assertEqual(
            [parse_rank_value(value, max_rank=3) for value in accepted],
            [1] * len(accepted),
        )
        for value in ["concept 1", "第1名（首选）", "Ranked 1", "1st", "1.5", 0, 4]:
            self.assertIsNone(parse_rank_value(value, max_rank=3), value)

    def test_mixed_localized_rank_matrix_is_corrected_after_llm_result(self):
        permutations = (
            [(1, 2, 3)] * 10
            + [(1, 3, 2)] * 27
            + [(2, 1, 3)] * 9
            + [(2, 3, 1)] * 12
            + [(3, 1, 2)] * 13
            + [(3, 2, 1)] * 21
        )
        rows = [["概念排名 [概念1]", "概念排名 [概念2]", "概念排名 [概念3]"]]
        rows.extend([
            [float(rank) if row_index < 33 else f"Peringkat {rank}" for rank in ranks]
            for row_index, ranks in enumerate(permutations)
        ])
        questions = [{
            "name_zh": "概念排名",
            "role": "matrix_scale",
            "column_indexes": [0, 1, 2],
            "rows": ["概念1", "概念2", "概念3"],
            "scale_min": 1,
            "scale_max": 3,
        }]

        corrected = _reconcile_matrix_ranking_questions(rows, questions)
        corrected = _sanitize_choice_options(rows, corrected)[0]

        self.assertEqual(corrected["role"], "matrix_single")
        self.assertEqual(corrected["analysis_semantic"], "ranking")
        self.assertEqual(corrected["ranking_size"], 3)
        self.assertEqual(corrected["rank_direction"], "lower_is_better")
        self.assertEqual(corrected["options"], ["第1名", "第2名", "第3名"])
        self.assertEqual(corrected["value_aliases"]["第1名"], ["1.0", "Peringkat 1"])
        self.assertNotIn("scale_min", corrected)

    def test_matrix_ranking_requires_every_response_to_be_complete_and_valid(self):
        valid = [[1, 2, 3], [2, 3, 1], [3, 1, 2], [1, 3, 2], [2, 1, 3]]
        cases = {
            "ordinary scale": [[1, 1, 2], [2, 2, 3], [3, 3, 2], [1, 2, 2], [2, 3, 3]],
            "duplicate": [*valid[:-1], [1, 1, 3]],
            "missing": [*valid[:-1], [1, "", 3]],
            "out of range": [*valid[:-1], [1, 2, 4]],
            "unrelated digits": [*valid[:-1], ["concept 1", "Rank 2", "Rank 3"]],
        }
        for label, body in cases.items():
            with self.subTest(label=label):
                self.assertFalse(
                    diagnose_matrix_ranking(body, [0, 1, 2])["eligible"]
                )

    def test_multilingual_query_contains_real_values_without_duplicating_schema(self):
        rows = [
            ["Which role do you usually play?", "Seberapa puas Anda?"],
            ["Tank", "1"],
            ["Mage", "5"],
        ]
        query = _build_column_detect_query(rows, _group_googleform_matrix(rows[0]))

        self.assertIn("Which role do you usually play?", query)
        self.assertIn("Seberapa puas Anda?", query)
        self.assertIn("Tank", query)
        self.assertIn("请按 system prompt 约定的 JSON schema 输出", query)
        self.assertNotIn('"role": "single_choice|multi_choice', query)

    def test_long_repeated_lists_are_multi_choice_before_open_text(self):
        values = [
            "广告和刷屏消息过多，聊天内容粗俗或恶意挑衅",
            "广告和刷屏消息过多，消息刷新速度太快",
            "聊天内容粗俗或恶意挑衅，消息刷新速度太快",
            "广告和刷屏消息过多，聊天内容粗俗或恶意挑衅",
            "广告和刷屏消息过多，消息刷新速度太快",
        ]

        self.assertEqual(_heuristic_type("使用问题", values), "multi_choice")

    def test_multi_choice_with_other_text_keeps_repeated_options(self):
        values = [
            "广告/刷屏太多，消息刷新太快",
            "广告/刷屏太多，聊天内容粗俗/恶搞",
            "消息刷新太快，聊天内容粗俗/恶搞",
            "广告/刷屏太多，消息刷新太快",
            "其他：希望可以屏蔽陌生人",
        ]
        rows = [["Q"]] + [[value] for value in values]
        questions = [{"role": "open_text", "column_indexes": [0]}]

        question = _reconcile_question_roles(rows, questions)[0]
        question = _sanitize_choice_options(rows, [question])[0]

        self.assertEqual(question["role"], "multi_choice")
        self.assertTrue(question["low_confidence"])
        self.assertEqual(
            question["options"],
            ["广告/刷屏太多", "消息刷新太快", "聊天内容粗俗/恶搞"],
        )
        self.assertEqual(question["unmatched_values"][0]["value"], "其他：希望可以屏蔽陌生人")

    def test_single_choice_with_rare_other_text_is_reconciled(self):
        values = ["经常使用", "偶尔使用", "经常使用", "偶尔使用", "经常使用", "其他：活动时才用"]
        rows = [["Q"]] + [[value] for value in values]
        questions = [{"role": "open_text", "column_indexes": [0]}]

        question = _reconcile_question_roles(rows, questions)[0]
        question = _sanitize_choice_options(rows, [question])[0]

        self.assertEqual(question["role"], "single_choice")
        self.assertEqual(question["options"], ["经常使用", "偶尔使用"])
        self.assertEqual(question["unmatched_values"][0]["value"], "其他：活动时才用")

    def test_open_text_with_comma_lists_stays_open_text_without_repetition(self):
        values = [
            "我希望改善匹配节奏、优化举报流程并减少加载等待时间",
            "建议增加频道筛选、完善陌生人屏蔽并缩短消息冷却时间",
            "希望修复通知遗漏、增加历史记录并改善弱网情况下的加载表现",
            "建议优化新手引导、调整入口层级并提供更清晰的状态提示",
            "希望增加个性化设置、改善表情管理并降低页面切换时的卡顿",
        ]
        rows = [["Q"]] + [[value] for value in values]
        questions = [{"role": "open_text", "column_indexes": [0]}]

        question = _reconcile_question_roles(rows, questions)[0]

        self.assertEqual(question["role"], "open_text")

    def test_google_matrix_with_one_shared_category_per_cell_is_matrix_single(self):
        rows = [
            ["功能评价 [易用性]", "功能评价 [稳定性]"],
            ["满意", "一般"],
            ["一般", "满意"],
            ["不满意", "一般"],
        ]
        groups = _group_googleform_matrix(rows[0])

        questions = _heuristic_questions(rows, groups)

        self.assertEqual(len(questions), 1)
        self.assertEqual(questions[0]["role"], "matrix_single")
        self.assertEqual(questions[0]["column_indexes"], [0, 1])
        self.assertEqual(questions[0]["rows"], ["易用性", "稳定性"])
        self.assertEqual(questions[0]["options"], ["满意", "一般", "不满意"])


if __name__ == "__main__":
    unittest.main()
