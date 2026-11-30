"""Synthetic exercise of the conditional, targeted retirement procedure."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.services.report_modes import is_retired_quick_report
from app.storage import history as storage


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                             default=str).encode("utf-8")).hexdigest()


def retire(source, backup, expected_source, targets):
    source_bytes = source.read_bytes()
    if sha256(source_bytes).hexdigest() != expected_source or backup.read_bytes() != source_bytes:
        raise ValueError("源文件或已恢复的备份不一致")
    observations = json.loads(backup.read_bytes())
    expected_remaining = [item for item in observations if item["id"] not in targets]
    observed_targets = {item["id"]: digest(item) for item in observations if item["id"] in targets
                        and all(is_retired_quick_report(v) for v in item.get("report_versions") or [item])}
    if observed_targets != targets:
        raise ValueError("删除目标与批准范围不一致")

    def remove(history):
        if sha256(source.read_bytes()).hexdigest() != expected_source or history != observations:
            raise ValueError("源文件已变化")
        history[:] = expected_remaining
    storage.mutate_history(remove)
    if storage._load_history() != expected_remaining:
        raise ValueError("写入后对账失败")


class RetireLegacyQuickDataTest(unittest.TestCase):
    def test_atomic_write_keeps_other_cards_and_rejects_mismatch(self):
        legacy = {"id": "old", "report_mode": "quick", "report_md": "# old", "report_style": "quick"}
        current = {"id": "new", "report_mode": "quick", "report_md": "# new",
                   "input_snapshot": {"report_engine": "postwrite-v1"}}
        insight = {"id": "insight", "report_mode": "insight", "report_md": "# insight"}
        mixed = {**deepcopy(legacy), "id": "mixed", "report_versions": [legacy, current]}
        rows = [insight, legacy, mixed, current]
        with tempfile.TemporaryDirectory() as directory:
            source, backup = Path(directory) / "history.json", Path(directory) / "restored.json"
            original = json.dumps(rows).encode("utf-8")
            expected = sha256(original).hexdigest()
            source.write_bytes(original)
            backup.write_bytes(original)
            with patch.object(storage, "HISTORY_FILE", str(source)):
                for candidate in (mixed, current):
                    with self.assertRaises(ValueError):
                        retire(source, backup, expected, {candidate["id"]: digest(candidate)})
                    self.assertEqual(source.read_bytes(), original)
                source.write_bytes(original + b" ")
                with self.assertRaises(ValueError):
                    retire(source, backup, expected, {"old": digest(legacy)})
                source.write_bytes(original)
                backup.write_bytes(b"[]")
                with self.assertRaises(ValueError):
                    retire(source, backup, expected, {"old": digest(legacy)})
                backup.write_bytes(original)
                retire(source, backup, expected, {"old": digest(legacy)})
                self.assertEqual(storage._load_history(), [insight, mixed, current])
                self.assertEqual(backup.read_bytes(), original)
