import unittest
from copy import deepcopy
from unittest.mock import patch

import survey_stats
from app.services import survey_service
from app.services.scale_ranges import fill_missing_scale_ranges


class SurveyScaleRangeTests(unittest.TestCase):
    def test_confirm_existing_session_repairs_scale_before_validation_and_statistics(self):
        for submit_plan in (True, False):
            with self.subTest(submit_plan=submit_plan):
                sess = {
                    "rows": [["99"], ["1"], ["3"], ["5"]],
                    "confirmed_columns": [{
                        "name_zh": "满意度", "role": "scale", "column_indexes": [0],
                        "scale_min": None, "scale_max": None,
                    }],
                    "plan": {
                        "columns": [{"index": 0, "role": "scale", "min": None, "max": None}],
                        "parts": [{"name": "满意度", "column_indexes": [0]}],
                    },
                }
                plan = deepcopy(sess["plan"]) if submit_plan else None
                with (
                    patch.object(survey_service, "require_session_access", return_value=sess),
                    patch.object(survey_service, "save_session") as save,
                    patch.object(survey_service, "save_analysis_preset", return_value=None),
                ):
                    result = survey_service.confirm_survey_plan("legacy-scale", None, plan=plan)

                self.assertTrue(result["approved"])
                save.assert_called_once_with("legacy-scale", sess)
                confirmed = sess["confirmed_columns"][0]
                self.assertEqual((confirmed["scale_min"], confirmed["scale_max"]), (1, 5))
                column = sess["plan"]["columns"][0]
                self.assertEqual((column["min"], column["max"]), (1, 5))
                distribution, = survey_stats.build_scale_distribution_catalog(sess["rows"], sess["plan"])
                self.assertEqual(distribution["counts"], {"1": 1, "2": 0, "3": 1, "4": 0, "5": 1})

    def test_save_columns_infers_missing_ranges_across_matrix_and_keeps_explicit_bounds(self):
        sess = {"rows": [
            ["评分", "画面", "音效", "推荐度", "备注"],
            ["2.0", "0", "4", "3", "20"],
            [7, "3", "9.5", "4", "30"],
        ]}
        columns = [
            {"role": "scale", "column_indexes": [0]},
            {"role": "matrix_scale", "column_indexes": [1, 2], "rows": ["画面", "音效"]},
            {"role": "scale", "column_indexes": [3], "scale_min": 0, "scale_max": 10},
            {"role": "open_text", "column_indexes": [4]},
        ]
        with (
            patch.object(survey_service, "get_session", return_value=sess),
            patch.object(survey_service, "save_session") as save,
        ):
            survey_service.set_survey_columns("save-scale", columns)

        save.assert_called_once_with("save-scale", sess)
        single, matrix, explicit, text = sess["confirmed_columns"]
        self.assertEqual((single["scale_min"], single["scale_max"]), (2, 7))
        self.assertIs(type(single["scale_min"]), int)
        self.assertIs(type(single["scale_max"]), int)
        self.assertEqual((matrix["scale_min"], matrix["scale_max"]), (0, 9.5))
        self.assertEqual((explicit["scale_min"], explicit["scale_max"]), (0, 10))
        self.assertEqual(text, {"role": "open_text", "column_indexes": [4]})

    def test_invalid_bounds_sparse_answers_and_one_sided_ranges(self):
        for low, high, answers, expected in (
            (None, None, ["", None, "NaN", "Infinity", "未填写", True], (1, 5)),
            (None, None, ["3", "3"], (1, 5)),
            (None, None, ["8分"], (1, 8)),
            (None, None, [0], (0, 5)),
            (False, float("inf"), ["1-5", "2.5", "6"], (2.5, 6)),
            (5, 1, ["-2", "2"], (-2, 2)),
            (0, None, ["2", "7"], (0, 7)),
            (None, 10, ["2", "7"], (2, 10)),
            (None, 5, ["2", "7"], (2, 7)),
        ):
            with self.subTest(low=low, high=high, answers=answers):
                rows = [["99"], [], *[[value] for value in answers]]
                column = {"role": "scale", "index": 0, "scale_min": low, "scale_max": high}
                fill_missing_scale_ranges(rows, [column])
                self.assertEqual((column["scale_min"], column["scale_max"]), expected)


if __name__ == "__main__":
    unittest.main()
