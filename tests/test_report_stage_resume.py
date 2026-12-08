import json
import tempfile
import unittest
from pathlib import Path

from app.services.report_checkpoints import ReportCheckpoints, checkpoint_info


class ReportStageCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.session = {
            "report_mode": "insight",
            "rows": [["体验"], ["建议"]],
            "selected_question_keys": ["0"],
            "plan": {"parts": [{"name": "体验反馈", "column_indexes": [0]}]},
        }
        self.config = {
            "job_id": "first-job", "engine": "full", "generation": "initial",
            "base": None, "instruction": "", "model_hash": "mock-model",
        }

    def make_checkpoint(self):
        saved = ReportCheckpoints(self.session, resume=False, **self.config)
        saved.put("stats", {"stats_md": "合成统计", "open_text": {0: [{"text": "建议"}]}})
        saved.put("themes", {
            "clustered_themes": {0: {"themes": []}, "part_1_col_0": {"themes": []}},
            "open_text_cluster_diagnostics": {"0": {"status": "completed"}},
            "open_text_cluster_metrics": {"scope_count": 2},
        })
        saved.put("synthesis", {
            "viewpoints": [], "viewpoint_stats_md": "", "viewpoint_diagnostics": {"synthesis": {"status": "skipped"}},
        })
        saved.apply(self.session)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "session.json"
            path.write_text(json.dumps(self.session, ensure_ascii=False), encoding="utf-8")
            return json.loads(path.read_text(encoding="utf-8"))

    def test_disk_round_trip_restores_numeric_scope_keys_and_reuse_events(self):
        restored = self.make_checkpoint()
        resumed = ReportCheckpoints(restored, resume=True, **self.config)
        self.assertEqual(resumed.get("stats")["open_text"][0], [{"text": "建议"}])
        self.assertEqual(list(resumed.get("themes")["clustered_themes"]), [0, "part_1_col_0"])
        self.assertEqual(resumed.get("synthesis")["viewpoint_diagnostics"]["synthesis"]["status"], "skipped")
        event = resumed.event("stats", reused=True)
        self.assertTrue(event["reused"])
        self.assertEqual(event["checkpoint_phase"], "synthesis")
        self.assertIn("已复用", event["message"])

    def test_fresh_generation_and_config_changes_invalidate_old_stages(self):
        for resume, changes in [
            (False, {}),
            (True, {"report_mode": "statistics"}),
            (True, {"selected_question_keys": []}),
            (True, {"plan": {"parts": [{"name": "新方案", "column_indexes": [0]}]}}),
        ]:
            with self.subTest(resume=resume, changes=changes):
                restored = {**self.make_checkpoint(), **changes}
                checkpoints = ReportCheckpoints(restored, resume=resume, **self.config)
                for phase in ("stats", "themes", "synthesis"):
                    self.assertIsNone(checkpoints.get(phase))
                checkpoints.apply(restored)
                self.assertNotIn("report_checkpoints", restored)

    def test_incomplete_checkpoint_cannot_skip_dependent_stage(self):
        restored = self.make_checkpoint()
        del restored["report_checkpoints"]["stages"]["themes"]["clustered_themes"]
        resumed = ReportCheckpoints(restored, resume=True, **self.config)
        self.assertIsNotNone(resumed.get("stats"))
        self.assertIsNone(resumed.get("themes"))
        self.assertIsNone(resumed.get("synthesis"))

    def test_adopting_checkpoint_moves_visible_ownership(self):
        restored = self.make_checkpoint()
        adopted = ReportCheckpoints(restored, resume=True, **{**self.config, "job_id": "next-job"})
        self.assertTrue(adopted.needs_update)
        adopted.apply(restored)
        self.assertFalse(checkpoint_info(restored, "first-job")["can_resume"])
        self.assertTrue(checkpoint_info(restored, "next-job")["can_resume"])
