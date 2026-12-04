from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PartialRerunFrontendContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        cls.js = (ROOT / "static" / "js" / "features" / "report.js").read_text(
            encoding="utf-8"
        )
        cls.jobs = (ROOT / "static" / "js" / "features" / "report-jobs.js").read_text(
            encoding="utf-8"
        )

    def test_modal_exposes_question_part_instruction_and_background_archive(self):
        for token in (
            'id="btn-report-partial-rerun"',
            'id="report-partial-rerun-type"',
            '<option value="question">重做此题</option>',
            '<option value="part">重做此 Part</option>',
            'id="report-partial-rerun-target"',
            'id="report-partial-rerun-instruction"',
            "局部重做在后台运行",
            "基础版本会保留",
        ):
            self.assertIn(token, self.html)

    def test_frontend_starts_selected_scope_and_attaches_to_the_returned_job(self):
        self.assertIn("window.ReportJobs.startPartial", self.js)
        self.assertIn("base_version: baseVersion", self.js)
        self.assertIn("target_type: type", self.js)
        self.assertIn("target_key: key", self.js)
        self.assertIn("window.ReportJobs.watch(job.job_id)", self.js)
        self.assertIn("start('/partial-rerun', body)", self.jobs)
        self.assertIn("openHistoryEntry(job.result_history_id, job.result_version", self.jobs)

    def test_version_picker_displays_base_scope_and_changed_sections(self):
        self.assertIn("function reportVersionRevisionText(item)", self.js)
        self.assertIn("details.base_version", self.js)
        self.assertIn("details.target_label", self.js)
        self.assertIn("details.changed_sections", self.js)
        self.assertIn("重做 ${details.target_label}", self.js)


if __name__ == "__main__":
    unittest.main()
