from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

from app.core import runtime_logging
from app.core.time_utils import BEIJING_TZ, beijing_now, beijing_now_iso, format_beijing_time, parse_to_beijing


class BeijingTimeTests(unittest.TestCase):
    def test_legacy_and_explicit_offsets_resolve_to_the_same_instant(self):
        expected = datetime(2026, 12, 15, 0, 38, 25, tzinfo=BEIJING_TZ)
        for raw in (
            "2026-12-14T16:38:25",
            "2026-12-14 16:38:25",
            "2026-12-14T16:38:25Z",
            "2026-12-14 16:38:25+00:00",
            "2026-12-15T00:38:25+08:00",
            "2026-12-15T00:38:25+0800",
            datetime(2026, 12, 14, 16, 38, 25),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(parse_to_beijing(raw).isoformat(), expected.isoformat())
                self.assertEqual(format_beijing_time(raw), "2026-12-15 00:38:25")

    def test_now_always_contains_an_offset_and_respects_precision(self):
        now = beijing_now()
        self.assertEqual(now.utcoffset(), timedelta(hours=8))
        self.assertLess(abs((datetime.now(timezone.utc) - now).total_seconds()), 2)
        with patch("app.core.time_utils.beijing_now", return_value=now.replace(microsecond=987654)):
            self.assertTrue(beijing_now_iso().endswith(f":{now.second:02d}+08:00"))
            self.assertTrue(beijing_now_iso("milliseconds").endswith(".987+08:00"))

    def test_invalid_values_have_a_safe_display_fallback(self):
        for raw in ("2026-02-30T00:00:00", "unknown", "", None, 42):
            with self.subTest(raw=raw):
                self.assertIsNone(parse_to_beijing(raw))
                self.assertEqual(format_beijing_time(raw), raw if isinstance(raw, str) else "")

    def test_runtime_log_formats_record_time_and_current_time(self):
        moment = datetime(2026, 12, 14, 16, 38, 25, 123000, tzinfo=timezone.utc)
        expected = "2026-12-15 00:38:25.123+08:00"
        self.assertEqual(runtime_logging._timestamp(moment.timestamp()), expected)
        with patch.object(runtime_logging, "beijing_now", return_value=moment.astimezone(BEIJING_TZ)):
            self.assertEqual(runtime_logging._timestamp(), expected)
