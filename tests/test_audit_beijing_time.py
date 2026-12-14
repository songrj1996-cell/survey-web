from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.core.time_utils import parse_to_beijing
from app.services import admin_audit, audit
from app.storage import audit_store


class AuditBeijingTimeTests(unittest.TestCase):
    def test_persists_an_explicit_beijing_offset_and_reads_it_back(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "audit_logs.json"
            with patch.object(audit_store, "AUDIT_LOG_FILE", str(target)):
                audit._audit_log_from_login(None, None, "survey", "生成报告")
                recorded = audit_store._load_audit_logs()[0]
        self.assertRegex(recorded["ts"], r"T\d{2}:\d{2}:\d{2}\+08:00$")
        minute = parse_to_beijing(recorded["ts"]).strftime("%Y-%m-%dT%H:%M")
        with patch.object(admin_audit, "_load_audit_logs", return_value=[recorded]), patch.object(
            admin_audit, "_admin_user_rows", return_value=[]
        ):
            self.assertEqual(admin_audit.query_audit_logs(start=minute, end=minute)["logs"], [recorded])

    def test_filters_mixed_timestamps_in_the_selected_beijing_minute(self):
        timestamps = {
            "after": "2026-12-15T00:39:00+08:00",
            "fraction": "2026-12-14 16:38:59.999999",
            "new": "2026-12-15T00:38:42+08:00",
            "utc": "2026-12-14T16:38:20+00:00",
            "zulu": "2026-12-14T16:38:15Z",
            "legacy": "2026-12-14T16:38:00",
            "before": "2026-12-14 16:37:59",
            "invalid": "unknown",
        }
        rows = [{"id": key, "ts": stamp} for key, stamp in timestamps.items()]
        with patch.object(admin_audit, "_load_audit_logs", return_value=rows), patch.object(
            admin_audit, "_admin_user_rows", return_value=[]
        ):
            response = admin_audit.query_audit_logs(start="2026-12-15T00:38", end="2026-12-15T00:38")
            self.assertEqual([row["id"] for row in response["logs"]], ["fraction", "new", "utc", "zulu", "legacy"])
            self.assertEqual(response["total"], 5)
            response = admin_audit.query_audit_logs(start="2026-12-14T16:38:15Z", end="2026-12-15T00:38:20+08:00")
            self.assertEqual([row["id"] for row in response["logs"]], ["utc", "zulu"])
            self.assertEqual(admin_audit.query_audit_logs()["logs"], rows)
        self.assertEqual(rows[5]["ts"], "2026-12-14T16:38:00")
