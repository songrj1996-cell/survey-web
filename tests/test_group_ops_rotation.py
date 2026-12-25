"""Synthetic, in-memory tests for the member rotation schedule and handoff."""
import copy
import unittest
from datetime import datetime, timezone, timedelta

from app.services.group_ops_rotation import run_due, validate_rotation


def person(pid, *, chat=1, joined="2026-01-01", groups=None):
    return {
        "id": pid, "name": "测试成员" + pid, "channel": "dc-" + pid, "ori": "game-" + pid,
        "active": True, "groups": groups or ["g1"], "joined": joined,
        "groupChats": {"g1": chat}, "groupCounts": {"g1": 1}, "history": [],
    }


def sample():
    rule = {
        "start": "2027-01-31", "period": 1, "freq": "month", "grace": 14, "exclude": [], "join": "all",
        "criteria": [{"k": "chat", "n": 5, "op": "lt"}, {"k": "count", "n": 2, "op": "lt"}],
    }
    plan = {"enabled": True, "saved": rule, "next": rule["start"], "runs": []}
    return {
        "players": [person("P1")], "tasks": [], "batches": [], "crewRules": {"g1": plan},
        "crewBatches": [], "crewBaseCounts": {}, "logs": [],
    }


class RotationTests(unittest.TestCase):
    def setUp(self):
        self.state = sample()
        self.plan = self.state["crewRules"]["g1"]
        self.rule = self.plan["saved"]
        self.now = datetime(2027, 1, 31, 9, tzinfo=timezone(timedelta(hours=8)))

    def test_first_save_and_due_at_nine(self):
        empty = {"crewRules": {}, "players": []}
        validate_rotation(empty, self.state)
        self.assertFalse(run_due(self.state, self.now - timedelta(seconds=1)))
        first = copy.deepcopy(self.state)
        self.assertTrue(run_due(self.state, self.now.astimezone(timezone.utc)))
        validate_rotation(first, self.state, now=self.now)
        self.assertFalse(run_due(self.state, self.now))
        self.assertEqual(self.plan["next"], "2027-02-28")
        self.assertEqual(self.plan["runs"][0]["count"], 1)
        self.assertFalse(self.state["players"][0]["active"])
        self.assertEqual(self.state["crewBaseCounts"]["g1"], 1)
        self.assertEqual(self.state["crewBatches"][0]["items"][0]["channel"], "dc-P1")
        self.assertTrue(run_due(self.state, self.now.replace(month=2, day=28)))
        self.assertEqual(self.plan["next"], "2027-03-31")
        self.assertEqual(len(self.state["crewBatches"]), 1)
        self.assertEqual(self.plan["runs"][0]["count"], 0)
        self.assertEqual(len(self.state["logs"]), 2)

    def test_pause_and_outage(self):
        self.plan["enabled"] = False
        self.assertFalse(run_due(self.state, self.now))
        self.plan["enabled"] = True
        self.rule["freq"] = "two"
        self.assertTrue(run_due(self.state, self.now + timedelta(days=32)))
        self.assertEqual(len(self.plan["runs"]), 1)
        self.assertEqual(self.plan["next"], "2027-03-14")

    def test_grace_locked_missing_and_allowlist(self):
        self.state["players"] += [person("P2", joined="2027-01-29"), person("P3"),
                                  person("P4", chat=None), person("P5"), person("P6", joined="")]
        self.state["tasks"] = [{"id": "t1", "groups": ["g1", "g2"]}]
        self.state["batches"] = [{"status": "待发放", "tids": ["t1"], "items": [{"pid": "P3"}]}]
        self.rule.update(join="any", exclude=["P5"])
        before = copy.deepcopy(self.state)
        run_due(self.state, self.now)
        run = self.plan["runs"][0]
        self.assertEqual((run["count"], run["safe"], run["missing"]), (1, 3, 2))
        self.assertTrue(all(p["active"] for p in self.state["players"][1:]))
        self.state["players"][2]["active"] = False
        with self.assertRaisesRegex(ValueError, "待发放"):
            validate_rotation(before, self.state, now=self.now)

    def test_group_identity_handoff_and_snapshot(self):
        p = self.state["players"][0]
        p.update(groups=["g1", "g2", "wa"], crewAccounts={"Discord": "d", "WhatsApp": "w"})
        self.state["crewBatches"].append({
            "id": "MC015", "kind": "补员", "date": "2027-01-01", "gid": "g1", "mode": "手动",
            "items": [{"pid": "P1", "status": "异常", "note": "待查"}],
        })
        old = copy.deepcopy(self.state)
        run_due(self.state, self.now)
        batch, stale = self.state["crewBatches"]
        self.assertEqual(batch["id"], "MC016")
        self.assertEqual(stale["items"][0]["status"], "已失效")
        self.assertEqual(p["groups"], ["g2", "wa"])
        self.assertTrue(p["active"])
        self.assertEqual(p["crewAccounts"]["WhatsApp"], "w")
        self.assertIn("仅移除", batch["items"][0]["action"])
        validate_rotation(old, self.state, now=self.now)
        previous = copy.deepcopy(self.state)
        stale["items"][0]["status"] = "待处理"
        with self.assertRaises(ValueError):
            validate_rotation(previous, self.state)
        stale["items"][0]["status"] = "已失效"
        batch["items"][0]["channel"] = "Other"
        with self.assertRaisesRegex(ValueError, "快照"):
            validate_rotation(previous, self.state)

    def test_history_period_missing_and_new_member_reset(self):
        self.rule["criteria"] = [{"k": "rate", "op": "lt", "n": 60}]
        self.rule["period"] = 2
        self.state["players"] += [person("P2"), person("P3"), person("P4"), person("P5")]
        for p in self.state["players"]:
            p["history"] = [
                {"kind": "task", "groups": ["g1"], "date": "2027-01-11", "valid": False},
                {"kind": "task", "groups": ["g1"], "date": "2027-01-22", "valid": True},
                {"kind": "task", "groups": ["wa"], "date": "2027-01-22", "valid": True},
                {"kind": "task", "groups": ["g1"], "date": "2027-02-01", "valid": True},
            ]
        p1, p2, p3, p4, p5 = self.state["players"]
        p2["history"][0]["valid"] = None
        p3["history"] = []
        p4.update(crewNew={"g1": True}, crewDates={"g1": "2027-01-15"})
        p5.update(joined="", batch="27年1月")
        gap = copy.deepcopy(self.state)
        for p in gap["players"]:
            p["history"] = [h for h in p["history"] if h["date"] != "2027-01-11"]
        run_due(gap, self.now)
        self.assertFalse(gap["crewBatches"])
        run_due(self.state, self.now)
        self.assertFalse(p1["active"])
        self.assertTrue(all(p["active"] for p in [p2, p3, p4, p5]))
        self.assertEqual(self.plan["runs"][0]["missing"], 2)

    def test_no_record_must_be_explicit(self):
        self.state["players"].append(person("P2"))
        self.rule["criteria"] = [{"k": "none", "op": "lt", "n": 0}]
        self.state["players"][1]["history"] = [{"kind": "task", "date": "2027-01-01", "groups": ["g1"]}]
        run_due(self.state, self.now)
        self.assertEqual(self.state["crewBatches"][0]["items"][0]["pid"], "P1")
        self.assertTrue(self.state["players"][1]["active"])

    def test_invalid_rule_or_future_execution_is_blocked(self):
        old = copy.deepcopy(self.state)
        for key, bad in [("grace", True), ("freq", "daily"), ("join", "OR"), ("period", 0), ("criteria", [])]:
            state = copy.deepcopy(old)
            state["crewRules"]["g1"]["saved"][key] = bad
            with self.assertRaises(ValueError):
                validate_rotation(old, state)
        run_due(self.state, self.now)
        with self.assertRaisesRegex(ValueError, "未到执行时间"):
            validate_rotation(old, self.state, now=self.now - timedelta(hours=1))
        validate_rotation(old, self.state, sandbox=True, now=self.now - timedelta(hours=1))


    def test_client_cannot_substitute_another_player_for_a_rule_hit(self):
        self.state["players"].append(person("P2", chat=99))
        old = copy.deepcopy(self.state)
        run_due(self.state, self.now)
        self.state["crewBatches"][0]["items"][0]["pid"] = "P2"
        self.state["players"][0]["active"] = True
        self.state["players"][1]["active"] = False
        with self.assertRaisesRegex(ValueError, "名单与已保存"):
            validate_rotation(old, self.state, now=self.now)
