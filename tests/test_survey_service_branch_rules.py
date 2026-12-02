import unittest
from copy import deepcopy
from unittest.mock import patch

from app.services.branch_logic import infer_branch_rules
from app.services.survey_service import _ensure_branch_rules, set_survey_columns


class SurveyServiceBranchRuleTests(unittest.TestCase):
    def setUp(self):
        self.columns = [
            {"column_indexes": [0], "role": "single_choice", "name": "是否使用", "options": ["是", "否"]},
            {"column_indexes": [1], "role": "open_text", "name": "使用体验"},
            {"column_indexes": [2], "role": "open_text", "name": "Discord 用户名"},
        ]
        self.rows = [["是否使用", "使用体验", "Discord 用户名"]]
        self.rows += [["是", "顺畅", "用户名"] for _ in range(3)]
        self.rows += [["否", "", ""] for _ in range(3)]

    def test_confirm_columns_infers_only_selected_questions(self):
        sess = {"rows": self.rows}
        with (
            patch("app.services.survey_service.get_session", return_value=sess),
            patch("app.services.survey_service.save_session") as save,
        ):
            set_survey_columns("synthetic-selection", deepcopy(self.columns), ["0", "1"])

        save.assert_called_once_with("synthetic-selection", sess)
        self.assertEqual(sess["confirmed_columns"], self.columns)
        self.assertEqual(len(sess["branch_rules"]), 1)
        self.assertEqual([target["indexes"] for target in sess["branch_rules"][0]["targets"]], [[1]])

    def test_selected_partial_question_is_saved_without_becoming_a_branch(self):
        columns = deepcopy(self.columns)
        columns[2]["partial_source_label"] = "甲问卷"
        sess = {"rows": self.rows}
        with (
            patch("app.services.survey_service.get_session", return_value=sess),
            patch("app.services.survey_service.save_session"),
        ):
            set_survey_columns("synthetic-partial", columns, ["0", "1", "2"])

        self.assertEqual(sess["selected_question_keys"], ["0", "1", "2"])
        self.assertEqual(sess["confirmed_columns"][2]["partial_source_label"], "甲问卷")
        self.assertEqual([target["indexes"] for target in sess["branch_rules"][0]["targets"]], [[1]])

    def test_legacy_cache_discards_unselected_and_partial_branch_columns(self):
        old_rules = infer_branch_rules(self.rows, self.columns)
        for selected, partial_parent, expected_targets in (
            (["0", "1"], False, [[1]]),
            (["1", "2"], False, []),
            (["0", "1", "2"], False, [[1]]),
            (["0", "1", "2"], True, []),
        ):
            with self.subTest(selected=selected, partial_parent=partial_parent):
                sess = {
                    "rows": self.rows,
                    "confirmed_columns": deepcopy(self.columns),
                    "selected_question_keys": selected,
                    "branch_rules": deepcopy(old_rules),
                    "plan": {"branch_rules": deepcopy(old_rules)},
                }
                sess["confirmed_columns"][2]["partial_source_label"] = "甲问卷"
                if partial_parent:
                    sess["confirmed_columns"][0]["partial_source_label"] = "甲问卷"

                rules = _ensure_branch_rules(sess)

                self.assertEqual(
                    [target["indexes"] for rule in rules for target in rule["targets"]],
                    expected_targets,
                )
                self.assertEqual(sess["branch_rules"], rules)
                self.assertEqual(sess["plan"]["branch_rules"], rules)

    def test_legacy_session_without_cached_rules_respects_selection(self):
        sess = {
            "rows": self.rows,
            "confirmed_columns": self.columns,
            "selected_question_keys": ["1", "2"],
            "plan": {},
        }

        self.assertEqual(_ensure_branch_rules(sess), [])
        self.assertEqual(sess["plan"]["branch_rules"], [])


if __name__ == "__main__":
    unittest.main()
