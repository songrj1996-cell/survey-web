"""Synthetic attachment regression cases; no app.main, real data or model calls."""
from copy import deepcopy
import importlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.core.column_roles import normalize_attachment_bindings
from app.services.question_detect import (
    _heuristic_type, _reconcile_question_roles, extract_attachment_urls,
    has_attachment_column_evidence, has_identifier_column_evidence,
    reconcile_attachment_bindings,
)


def question(index, role, name="", **extra):
    return {"column_indexes": [index], "role": role, "name_zh": name or f"题目{index}",
            "use_as_profile": False, **extra}


class AttachmentDetectionTests(unittest.TestCase):
    def test_urls_are_split_trimmed_and_deduplicated_in_order(self):
        self.assertEqual(extract_attachment_urls(
            "https://example.test/a,https://example.test/b\nhttps://example.test/a；"
            "https://example.test/c); https://example.test/d，https://example.test/e。"
        ), [f"https://example.test/{letter}" for letter in "abcde"])
        self.assertEqual(extract_attachment_urls("无 javascript:alert(1) ftp://example.test"), [])

    def test_evidence_requires_substantive_url_cells(self):
        self.assertTrue(has_attachment_column_evidence("上传截图", ["无", "N/A", "-", "未提供", "no attachments", "https://example.test/a"]))
        self.assertTrue(has_attachment_column_evidence("链接", ["https://drive.google.com/file/d/one"]))
        self.assertTrue(has_attachment_column_evidence("材料", ["https://docs.google.com/file/d/one"]))
        self.assertTrue(has_attachment_column_evidence("材料", ["https://i.imgur.com/one.png"]))
        self.assertTrue(has_attachment_column_evidence("材料", ["https://example.feishu.cn/file/one"]))
        self.assertTrue(has_attachment_column_evidence("file_upload", ["https://example.test/one"]))
        for title, values in [
            ("附件", ["", None, "暂无", "none"]),
            ("个人主页", ["https://example.test/profile"]),
            ("账号 ID", ["https://drive.google.com/file/d/one"]),
            ("附件", ["反馈内容很长，这里记录故障和操作步骤 " * 8 + "https://example.test/a"]),
            ("上传附件", ["https://example.test/a", "发生了无法登录的问题"]),
            ("链接", ["https://drive.google.com.evil.test/file/d/one"]),
        ]:
            with self.subTest(title=title, values=values):
                self.assertFalse(has_attachment_column_evidence(title, values))
        self.assertTrue(has_attachment_column_evidence("附件", ["https://example.test/a"] * 4 + ["异常"] ))
        self.assertFalse(has_identifier_column_evidence("附件链接", ["https://drive.google.com/file/d/a"]))

    def test_heuristics_and_llm_roles_are_corrected(self):
        for role in ("ignore", "open_text", "id"):
            with self.subTest(role=role):
                columns = [question(0, "open_text"), question(1, role, use_as_profile=True)]
                _reconcile_question_roles([["反馈", "附件"], ["这里是完整的反馈内容" * 10, "https://example.test/a"]], columns)
                self.assertEqual(columns[1]["role"], "attachment")
                self.assertFalse(columns[1]["use_as_profile"])
                self.assertEqual(columns[1]["attached_to_column_index"], 0)
        self.assertEqual(_heuristic_type("附件", ["https://example.test/a"]), "attachment")
        self.assertEqual(_heuristic_type("附件", ["", "无"]), "ignore")
        columns = [question(0, "open_text")]
        _reconcile_question_roles([["附件"], [""]], columns)
        self.assertEqual(columns[0]["role"], "ignore")

    def test_single_and_multi_part_binding_uses_physical_order(self):
        columns = [question(5, "attachment"), question(3, "open_text"), question(0, "attachment")]
        reconcile_attachment_bindings(columns)
        self.assertEqual(columns[0]["attached_to_column_index"], 3)
        self.assertIsNone(columns[2]["attached_to_column_index"])
        columns = [question(0, "open_text"), question(1, "ignore"), question(2, "attachment"),
                   question(3, "attachment"), question(4, "open_text"), question(5, "attachment"),
                   question(6, "scale"), question(7, "attachment")]
        reconcile_attachment_bindings(columns)
        self.assertEqual([columns[i]["attached_to_column_index"] for i in (2, 3, 5, 7)], [0, 0, 4, None])

    def test_saved_independent_choice_and_invalid_targets_stay_unbound(self):
        for target in (None, True, "0", -1, 99):
            columns = [question(0, "open_text"), question(1, "attachment", attached_to_column_index=target)]
            normalize_attachment_bindings(columns)
            self.assertIsNone(columns[1]["attached_to_column_index"])
        columns = [question(0, "open_text"), question(1, "attachment", attached_to_column_index=0)]
        normalize_attachment_bindings(columns)
        self.assertEqual(columns[1]["attached_to_column_index"], 0)
        columns[0]["role"] = "single_choice"
        normalize_attachment_bindings(columns)
        self.assertIsNone(columns[1]["attached_to_column_index"])
        columns.pop(0)
        normalize_attachment_bindings(columns)
        self.assertIsNone(columns[0]["attached_to_column_index"])


class AttachmentFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = cls.enterClassContext(tempfile.TemporaryDirectory(prefix="attachment-tests-"))
        cls.enterClassContext(patch.dict("os.environ", DATA_DIR=directory))
        with patch("dotenv.load_dotenv"):
            cls.inputs = importlib.import_module("app.services.report_postwrite_inputs")
            cls.modes = importlib.import_module("app.services.report_modes")
            cls.export = importlib.import_module("app.services.export_html")
        cls.plan = importlib.import_module("survey_plan")

    def source(self):
        return {"report_mode": "quick", "rows": [
            ["操控反馈", "操控附件", "视觉反馈", "视觉附件", "独立附件", "组别"],
            ["操作反馈", "https://example.test/a,https://example.test/b", "视觉反馈", "https://example.test/c", "https://example.test/d", "保留"],
            ["另一条反馈", "", "", "", "", "排除"],
            ["", "https://example.test/orphan", "视觉反馈", "", "", "保留"],
        ], "confirmed_columns": [
            question(0, "open_text", "操控反馈"), question(1, "attachment", "操控附件", attached_to_column_index=0),
            question(2, "open_text", "视觉反馈"), question(3, "attachment", "视觉附件", attached_to_column_index=2),
            question(4, "attachment", "独立附件", attached_to_column_index=None),
            question(5, "single_choice", "组别", options=["保留", "排除"]),
        ], "plan": {"parts": [{"name": "体验", "column_indexes": [0, 2, 5]}]}}

    def snapshot(self, source=None):
        return {"report_mode": "quick", "report_md": "# 合成报告\n\nR2、R3、R4",
                "input_snapshot": self.inputs.freeze_inputs(source or self.source())}

    def test_packet_contains_scoped_urls_but_not_evidence_units(self):
        frozen = self.snapshot()["input_snapshot"]
        packet = frozen["postwrite_packet"]
        entry = packet["player_attachments"]["P00002"][0]
        self.assertEqual((entry["column_index"], entry["attached_question_key"], entry["attached_question"]), (1, "0", "操控反馈"))
        self.assertEqual(entry["urls"], ["https://example.test/a", "https://example.test/b"])
        self.assertFalse(any(unit["column_index"] in (1, 3, 4) for unit in packet["source_units"]))
        self.assertIn("player_attachments", self.inputs.qa_context("报告", frozen, quick=True))
        source = self.source()
        source["plan"]["columns"] = self.plan.expand_confirmed_to_columns(source["confirmed_columns"])
        source["plan"]["sample_filter"] = {"column_index": 5, "op": "in", "values": ["排除"], "description": "只保留排除组"}
        filtered = self.inputs.freeze_inputs(source)
        self.assertNotIn("player_attachments", filtered["postwrite_packet"])
        self.assertNotIn("player_attachments", filtered)

    def test_no_attachments_preserves_the_exact_legacy_packet_and_fingerprint(self):
        import survey_stats
        column = question(0, "open_text", "反馈")
        source = {"rows": [["反馈"], ["甲"], ["乙"]], "confirmed_columns": [column],
                  "plan": {"parts": [{"name": "体验", "column_indexes": [0]}]}}
        frozen = self.inputs.freeze_inputs(source)
        merged = self.plan.merge_confirmed_into_plan(deepcopy(source["plan"]), [column])
        merged["branch_rules"] = []
        markdown, _ = survey_stats.compute(source["rows"], merged)
        expected = {"questions": [{"key": "0", "title": "反馈", "type": "open_text", "definition": column, "selected": True}],
                    "source_units": [{"ref": f"q0/r{number}", "player": f"P{number:05d}", "question_key": "0",
                                      "question": {"original": "反馈", "translation": "反馈", "type": "open_text"},
                                      "original": value, "kind": "open_text", "source_row": number, "column_index": 0}
                                     for number, value in ((2, "甲"), (3, "乙"))],
                    "statistics_markdown": markdown, "statistics": survey_stats.structured_tables(markdown),
                    "players": ["P00002", "P00003"], "research_task": {}, "plan": source["plan"], "branches": []}
        self.assertEqual(frozen["postwrite_packet"], expected)
        self.assertEqual(frozen["packet_fingerprint"], self.inputs.fingerprint(expected))

    def test_dossier_mounts_by_question_and_keeps_orphans_and_empty_players(self):
        snapshot = self.snapshot()
        dossier = self.modes.report_player_dossier(snapshot, "R2")
        self.assertEqual([len(answer["attachments"]) for answer in dossier["open_answers"]], [1, 1])
        self.assertEqual(dossier["unattached_attachments"][0]["urls"], ["https://example.test/d"])
        empty = self.modes.report_player_dossier(snapshot, "R3")
        self.assertEqual(empty["unattached_attachments"], [])
        self.assertTrue(all(answer["attachments"] == [] for answer in empty["open_answers"]))
        orphan = self.modes.report_player_dossier(snapshot, "R4")
        self.assertEqual(orphan["unattached_attachments"][0]["urls"], ["https://example.test/orphan"])
        legacy = deepcopy(snapshot)
        legacy["input_snapshot"].pop("player_attachments")
        legacy["input_snapshot"]["postwrite_packet"].pop("player_attachments")
        old = self.modes.report_player_dossier(legacy, "R2")
        self.assertEqual(old["unattached_attachments"], [])
        self.assertTrue(all(answer["attachments"] == [] for answer in old["open_answers"]))

    def test_attachment_urls_never_enter_translation_sources(self):
        source = self.source()
        source["rows"][1][0] = "Controls are unresponsive"
        source["confirmed_columns"][1]["name_zh"] = "Screenshot"
        snapshot = self.snapshot(source)
        dossier = self.modes.report_player_dossier(snapshot, "R2")
        bindings = self.modes.dossier_translation_bindings(dossier)
        sources = self.modes.frozen_dossier_translation_sources(snapshot)
        self.assertNotIn("https://", json.dumps([item for item, _, _ in bindings]))
        self.assertNotIn("https://", json.dumps(sources))
        self.assertTrue(bindings)
        self.assertTrue(sources)

    def test_confirmation_saves_valid_binding_and_preserves_explicit_none(self):
        service = importlib.import_module("app.services.survey_service")
        source = self.source()
        for target in (0, None, 99):
            with self.subTest(target=target):
                columns = deepcopy(source["confirmed_columns"])
                columns[1].update(attached_to_column_index=target, use_as_profile=True)
                session = deepcopy(source)
                with patch.object(service, "get_session", return_value=session), patch.object(service, "save_session") as save:
                    service.set_survey_columns("synthetic-attachments", columns, ["0", "2", "5"])
                self.assertEqual(session["confirmed_columns"][1]["attached_to_column_index"], 0 if target == 0 else None)
                self.assertFalse(session["confirmed_columns"][1]["use_as_profile"])
                save.assert_called_once()

    def test_auxiliary_role_is_excluded_from_branches_preferences_and_themes(self):
        import survey_stats
        from app.services.branch_logic import _branch_candidates
        from app.services.analysis_preferences import build_analysis_preset_fingerprint
        source = self.source()
        _, targets = _branch_candidates(source["confirmed_columns"])
        self.assertTrue(all(item["role"] != "attachment" for item in targets))
        without = deepcopy(source)
        without["confirmed_columns"] = [c for c in without["confirmed_columns"] if c["role"] != "attachment"]
        self.assertEqual(build_analysis_preset_fingerprint(source), build_analysis_preset_fingerprint(without))
        plan = self.plan.merge_confirmed_into_plan(deepcopy(source["plan"]), source["confirmed_columns"])
        pools = survey_stats.collect_open_text(source["rows"], plan)
        self.assertTrue(all(index not in pools for index in (1, 3, 4)))

    def test_column_parser_accepts_attachment_and_frozen_fields_do_not_need_open_answers(self):
        columns = [question(0, "open_text"), question(1, "attachment", attached_to_column_index=0, use_as_profile=True)]
        parsed, error = self.plan.parse_columns_from_llm(json.dumps({"questions": columns}), 2)
        self.assertIsNone(error)
        self.assertEqual(parsed[1]["attached_to_column_index"], 0)
        self.assertFalse(parsed[1]["use_as_profile"])
        source = self.source()
        source["rows"][1][0] = source["rows"][1][2] = source["rows"][1][5] = ""
        frozen = self.inputs.freeze_inputs(source)
        self.modes.freeze_source_player_fields(frozen, source)
        dossier = self.modes.report_player_dossier({"input_snapshot": frozen}, "R2")
        self.assertTrue(dossier["found"])
        self.assertEqual(dossier["open_answers"], [])
        self.assertEqual(len(dossier["unattached_attachments"]), 3)
        players = self.export._dossiers({"report_mode": "quick", "input_snapshot": frozen}, {"R2": "R2"})
        self.assertIn("R2", players)

    def test_plan_preserves_bindings_but_excludes_attachments_from_parts(self):
        source = self.source()
        plan = self.plan.merge_confirmed_into_plan({"parts": [{"name": "全部", "column_indexes": list(range(6))}]}, source["confirmed_columns"])
        self.assertEqual(plan["parts"][0]["column_indexes"], [0, 2, 5])
        self.assertEqual(plan["columns"][1]["attached_to_column_index"], 0)
        self.assertNotIn("1", self.modes.selected_question_keys(source["confirmed_columns"]))
        restored = self.modes.inherit_report_inputs({"rows": source["rows"]}, self.snapshot(source))
        self.assertEqual(restored["confirmed_columns"][1]["attached_to_column_index"], 0)

    def test_html_export_carries_fields_and_filters_unsafe_links(self):
        snapshot = self.snapshot()
        snapshot["input_snapshot"]["player_attachments"]["P00002"][0]["urls"].append("javascript:alert(1)")
        players = self.export._dossiers(snapshot, {"R2": "R2"})
        self.assertEqual(len(players["R2"]["open_answers"][0]["attachments"][0]["urls"]), 2)
        self.assertIn("unattached_attachments", players["R2"])
        body = self.export._Body()
        body.feed('<table><tr><td>https://example.test/a</td><td><a href="https://example.test/b" onclick="alert(1)">附件</a></td><td><a href="javascript:alert(1)">非法</a></td></tr></table>')
        html = body.render({})
        self.assertEqual(html.count('rel="noopener noreferrer"'), 2)
        self.assertNotIn("javascript:", html)
        self.assertNotIn("onclick", html)
        template = Path(self.export.__file__).with_name("export_html_template.html").read_text(encoding="utf-8")
        self.assertIn("attachmentBlock(answer.attachments)", template)
        self.assertIn("attachmentBlock(player.unattached_attachments, true)", template)


if __name__ == "__main__":
    unittest.main()
