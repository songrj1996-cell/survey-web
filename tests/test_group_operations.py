"""Run via scripts/verify_group_workflow.py so both cwd and configuration are isolated."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app.core import config
from app.core.time_utils import BEIJING_TZ
from app.schemas.group_operations import OperationsUpdate
from app.schemas.group_tasks import TaskRules
from app.schemas.reward_batches import BatchGenerate, OtherRewardCreate, RewardSelection
from app.services import group_operations as ops, group_tasks, reward_batches, roster_sources
from app.storage import group_workflow as store


OWNER = {"email": "test-ops@example.test", "name": "测试运营"}
OTHER = {"email": "test-other@example.test", "name": "其他账号"}
PNG = ("data:image/png;base64,"
       "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
WEBP = "data:image/webp;base64,UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA"


def person():
    return dict(id="P1", name="测试成员", channel="DC-1", ori="812345(3000)", active=True,
                groups=["g1", "g2"], joined="2023-11-01", groupChats={"g1": 0, "g2": 10},
                history=[], changes=[])


def request(changes, version=0, **extra):
    return OperationsUpdate(version=version, workspace=ops.read(OWNER, True)["workspace"],
                            change_id="isolated_change", changes=changes, **extra)


def calendar_item():
    return dict(id="EVT_sample", title="国庆假期", kind="special", start="2026-10-01",
                end="2026-10-07", groups=["g1", "wa"], note="假期安排")


class Operations(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(config, "GROUP_WORKFLOW_DATA_DIR", Path(folder.name)))
        self.enterContext(patch.object(config, "FEISHU_LOGIN_REQUIRED", False))

    def test_models_navigation_follows_admin_status_not_group_permissions(self):
        with patch.object(ops, "_is_admin", side_effect=lambda login: login == OWNER):
            self.assertTrue(ops.read(OWNER)["canManageModels"])
            self.assertFalse(ops.read(OTHER)["canManageModels"])
            self.assertNotIn("canManageModels", ops.read(OWNER, version_only=True))

    def test_actor_conflict_and_replay(self):
        first = request({"players": [person()]}, messages=["录入成员"])
        self.assertEqual(ops.update(OWNER, first), ops.update(OWNER, first))
        self.assertEqual(ops.read(OTHER)["state"]["players"], [person()])
        with self.assertRaises(HTTPException) as exc:
            ops.update(OTHER, first)
        self.assertEqual(exc.exception.status_code, 403)
        with self.assertRaises(HTTPException) as exc:
            ops.update(OWNER, request({"usePlatformRoster": True}))
        self.assertEqual(exc.exception.status_code, 409)
        doc = ops.read(OWNER)
        self.assertEqual(doc["version"], 1)
        self.assertEqual(len(doc["state"]["logs"]), 1)
        self.assertEqual(doc["state"]["logs"][0]["actor"], "测试运营")

    def test_require_all_grants(self):
        with patch.object(config, "FEISHU_LOGIN_REQUIRED", True), patch.object(
                ops, "_get_user_permission_levels", return_value={"roster": "use", "reward": "read", "annotate": "use"}):
            for read in (False, True):
                with self.assertRaises(HTTPException) as exc:
                    ops.read(OWNER, read)
                self.assertEqual(exc.exception.status_code, 403)

    def test_shared_workspace_peer_updates_notes_without_losing_records(self):
        store.create("sources", "old_list", {"id": "old_list", "name": "备用群", "revision": 1, "enabled": True})
        screenshot = dict(id="C1", gid="g1", pid="P1", reason="聊天记录", reasonImages=[PNG], status="待处理")
        ops.update(OWNER, request({"players": [person()], "cases": [screenshot],
                                   "calendarItems": [calendar_item()]}, messages=["登记违规"]))
        peer = ops.read(OTHER)
        self.assertTrue(peer["sharedWorkspace"])
        self.assertNotEqual(peer["workspace"], ops.read(OWNER)["workspace"])
        self.assertEqual(peer["state"], ops.read(OWNER)["state"])
        self.assertTrue(peer["state"]["usePlatformRoster"])
        stale = request({"notes": {}}, 1)
        notes = {"2026-04-12": {"g1": {"private": "交接备注"}}}
        change = OperationsUpdate(workspace=peer["workspace"], version=1, change_id="another_operator",
                                  changes={"notes": notes}, messages=["更新交接备注"])
        self.assertEqual(ops.update(OTHER, change), ops.update(OTHER, change))
        with self.assertRaises(HTTPException) as exc:
            ops.update(OWNER, stale)
        self.assertEqual(exc.exception.status_code, 409)
        state = ops.read(OWNER)["state"]
        self.assertEqual(state["notes"], notes)
        self.assertEqual(state["cases"], [screenshot])
        self.assertEqual(state["calendarItems"], peer["state"]["calendarItems"])
        self.assertEqual([row["actor"] for row in state["logs"]], [OTHER["name"], OWNER["name"]])
        self.assertTrue(state["usePlatformRoster"])
        self.assertEqual({g["id"] for g in roster_sources.group_options(OWNER)},
                         {"ops-g1", "ops-g2", "ops-wa", "ops-hero"})
        self.assertEqual(store.list_record_ids("operations"), [ops.SHARED_ID])

    def test_business_only_permission_cannot_open_or_write_shared_workspace(self):
        ops.update(OWNER, request({"players": [person()]}))
        peer = ops.read(OTHER)
        with patch.object(config, "FEISHU_LOGIN_REQUIRED", True), patch.object(
                ops, "_get_user_permission_levels", return_value={"reward": "use"}):
            with self.assertRaises(HTTPException) as exc:
                ops.read(OTHER)
            self.assertEqual(exc.exception.status_code, 403)
            with self.assertRaises(HTTPException) as exc:
                ops.update(OTHER, OperationsUpdate(workspace=peer["workspace"], version=1,
                                                  change_id="no_permissions", changes={"notes": {}}))
            self.assertEqual(exc.exception.status_code, 403)
            self.assertEqual(ops.platform_roster(OTHER)["state"]["players"], [person()])
        self.assertEqual(ops.read(OWNER)["version"], 1)

    def test_single_legacy_workspace_is_preserved_and_not_modified(self):
        previous = {**ops._fresh(), **ops.owner_identity(OWNER), "version": 3}
        previous["state"].update(players=[person()], usePlatformRoster=False)
        store.create("operations", "old_user", previous)
        self.assertEqual(ops.read(OTHER)["state"]["players"], [person()])
        self.assertTrue(ops.read(OTHER)["state"]["usePlatformRoster"])
        self.assertEqual(store.list_record_ids("operations"), ["old_user"])
        ops.update(OWNER, request({"businessLines": [{"name": "测试", "enabled": True}]}, 3))
        self.assertEqual(ops.read(OTHER)["version"], 4)
        self.assertEqual(store.read("operations", "old_user"), previous)

    def test_conflicting_old_workspaces_are_not_silently_combined(self):
        for owner in ("old_a", "old_b"):
            store.create("operations", owner, ops._fresh())
        with self.assertRaises(HTTPException) as exc:
            ops.read(OTHER)
        self.assertEqual(exc.exception.status_code, 409)
        self.assertIsNone(store.read("operations", ops.SHARED_ID))

    def test_legacy_source_cannot_be_enabled_or_reassign_history(self):
        ops.update(OWNER, request({"players": [person()]}))
        change = request({"usePlatformRoster": False}, 1)
        with self.assertRaises(HTTPException) as exc:
            ops.update(OWNER, change)
        self.assertEqual(exc.exception.status_code, 409)
        store.create("sources", "old_list", {"id": "old_list", "name": "备用群", "revision": 1, "enabled": True})
        old = TaskRules(group_source_ids=["old_list"])
        with self.assertRaises(HTTPException):
            group_tasks.create_task(old, OTHER)
        previous = group_tasks._rules_metadata(TaskRules(group_source_ids=["ops-g1"]), login=OTHER)
        record = asyncio.run(reward_batches.create_other_reward(OtherRewardCreate(
            payout_date="2026-04-12", source_id="ops-g1", player_id="P1", amount=20, reason="测试"), OTHER))
        selection = RewardSelection(dates=["2026-04-12"], other_reward_ids=[record["id"]])
        preview = asyncio.run(reward_batches.create_preview(selection, OTHER))
        with self.assertRaises(HTTPException) as exc:
            ops.update(OWNER, change)
        self.assertEqual(exc.exception.status_code, 409)
        self.assertIn("玩家管理", exc.exception.detail)
        self.assertEqual(ops.read(OTHER)["version"], 1)
        self.assertEqual(group_tasks._rules_metadata(TaskRules(group_source_ids=["ops-g1"]), previous, login=OTHER),
                         previous)
        changed = {"id": "other_source", "sources": [{"id": "old_list", "revision": 1}], "entries": [],
                   "fingerprint": "changed"}
        with patch.object(reward_batches, "read_roster_snapshot", return_value=changed):
            with self.assertRaises(HTTPException) as exc:
                asyncio.run(reward_batches.generate_batch(preview["id"], BatchGenerate(
                    expected_revision=preview["revision"], idempotency_key="shared_roster_changed"), OTHER))
            self.assertEqual(exc.exception.status_code, 409)
            self.assertIn("另一份名单", exc.exception.detail)
            self.assertEqual(store.read("previews", preview["id"])["revision"], preview["revision"])
            with self.assertRaises(HTTPException) as exc:
                asyncio.run(reward_batches.create_preview(selection, OTHER))
            self.assertEqual(exc.exception.status_code, 409)
        self.assertEqual(store.list_record_ids("ledger"), [])

    def test_atomic_delta_and_conflicting_accounts(self):
        first = request({}, upserts={"players": [person()]}, order={"players": ["P1"]})
        ops.update(OWNER, first)
        for field in ({"id": "P2", "channel": "ＤＣ-1", "ori": "299(3000)"},
                      {"id": "P2", "channel": "other", "ori": "812345（3000）"},
                      {"id": "P'unsafe"}, {"id": "__proto__"}, {"joined": "2025-02-30"}):
            with self.assertRaises(HTTPException) as exc:
                ops.update(OWNER, request({}, 1, upserts={"players": [{**person(), **field}]}))
            self.assertEqual(exc.exception.status_code, 422)
        with self.assertRaises(HTTPException):
            ops.update(OWNER, request({}, 1, upserts={"players": []}, order={"players": []}))
        with self.assertRaises(HTTPException):
            ops.update(OWNER, request({"logs": []}, 1))
        self.assertEqual(ops.read(OWNER)["state"]["players"], [person()])

    def test_case_screenshots_survive_resolution_and_leave_text_only_cases_unchanged(self):
        legacy = dict(id="C1", gid="g1", pid="P1", reason="文字记录", status="待处理")
        entry = dict(legacy, id="C2", reason="聊天记录", reasonImages=[PNG, WEBP])
        resolved = dict(entry, status="已警告", desc="已联系", descImages=[WEBP, PNG])
        # These two one-pixel fixtures total 68 + 42 decoded bytes in each stage.
        with patch("app.services.group_ops_validation._CASE_IMAGE_BYTES", 110):
            ops.update(OWNER, request({"players": [person()], "cases": [legacy, entry]}))
            ops.update(OWNER, request({}, 1, upserts={"cases": [resolved]}))
        self.assertEqual(ops.read(OWNER)["state"]["cases"], [legacy, resolved])
        self.assertEqual(ops.read(OTHER)["state"]["cases"], [legacy, resolved])

    def test_invalid_case_screenshots_do_not_overwrite_registration(self):
        entry = dict(id="C1", gid="g1", pid="P1", reason="聊天记录", reasonImages=[WEBP], status="待处理")
        ops.update(OWNER, request({"players": [person()], "cases": [entry]}))
        with patch("app.services.group_ops_validation._CASE_IMAGE_BYTES", 110):
            for images in (None, PNG, [None], ["https://example.test/a.png"], ["data:image/svg+xml;base64,PHN2Zy8+"],
                           [PNG + "!"], [PNG.replace("png", "webp")], [WEBP[:-4]], [PNG, PNG], [WEBP] * 7):
                with self.subTest(images=images), self.assertRaises(HTTPException) as exc:
                    resolved = dict(entry, status="已处理", descImages=images)
                    ops.update(OWNER, request({}, 1, upserts={"cases": [resolved]}))
                self.assertEqual(exc.exception.status_code, 422)
        self.assertEqual(ops.read(OWNER)["state"]["cases"], [entry])

    def test_calendar_items_in_legacy_workspace_leave_imports_and_task_state_untouched(self):
        self.assertEqual(ops.empty_state()["calendarItems"], [])
        ops.update(OWNER, request({"players": [person()]}))

        def legacy(doc):
            doc["state"].pop("calendarItems")
            doc["state"]["agenda"] = [{"id": "CAL_demo", "title": "导入记录"}]

        store.mutate("operations", ops.SHARED_ID, legacy)
        before = ops.read(OWNER)["state"]
        self.assertEqual(before["calendarItems"], [])
        entry = calendar_item()
        ops.update(OWNER, request({"calendarItems": [entry]}, 1))
        saved = ops.read(OWNER)["state"]
        self.assertEqual(saved["calendarItems"], [{**entry, "cancelled": False}])
        self.assertEqual(ops.read(OTHER)["state"]["calendarItems"], saved["calendarItems"])
        for section in before.keys() - {"calendarItems", "logs"}:
            self.assertEqual(saved[section], before[section], section)
        updated = {**entry, "title": "版本发布", "end": entry["start"], "groups": ["hero"], "cancelled": False}
        ops.update(OWNER, request({"calendarItems": [updated]}, 2))
        ops.update(OWNER, request({"notes": {}}, 3))
        self.assertEqual(ops.read(OWNER)["state"]["calendarItems"], [updated])

    def test_calendar_rejects_invalid_entries_and_writes_to_imported_agenda(self):
        row = calendar_item()
        for changes in ({"id": "CAL_1"}, {"id": "EVT_"}, {"id": "EVT_'bad"}, {"kind": "holiday"},
                        {"title": " "}, {"title": "字" * 201}, {"note": None}, {"note": "x" * 4001},
                        {"start": "2026-09-31"}, {"end": None}, {"start": "2026-10-08"},
                        {"groups": None}, {"groups": ["g1", "g1"]}, {"groups": ["none"]},
                        {"cancelled": 1}, {"audience": ["P1"]}, {"urgent": True}, {"urgent": 1},
                        {"surveyLinks": {"g1": "https://example.test"}}, {"requesterId": "P1"},
                        {"line": 1}, {"owner": {}}, {"localizations": {"id": {"text": "", "link": "//bad"}}},
                        {"kind": "task", "surveyLinks": {"g2": "https://example.test"}},
                        {"kind": "task", "surveyLinks": {"g1": "javascript:alert(1)"}}):
            with self.subTest(fields=list(changes)):
                with self.assertRaises(HTTPException) as exc:
                    ops.update(OWNER, request({"calendarItems": [{**row, **changes}]}))
                self.assertEqual(exc.exception.status_code, 422)
        for changes in ({"calendarItems": [row, row]}, {"calendarItems": {}}, {"agenda": []}):
            with self.assertRaises(HTTPException) as exc:
                ops.update(OWNER, request(changes))
            self.assertEqual(exc.exception.status_code, 422)
        self.assertEqual(ops.read(OWNER)["version"], 0)

    def test_calendar_supports_unplanned_items_copy_and_legacy_urgent(self):
        items = [
            {**calendar_item(), "id": f"EVT_{i}", "kind": kind, "groups": [],
             "start": "2026-10-01" if i == 1 else "", "end": "2026-10-07" if i == 2 else ""}
            for i, kind in enumerate(("urgent", "ops", "activity", "special", "other"))
        ]
        items.append({**calendar_item(), "kind": "task", "urgent": True, "requesterId": "ou_test",
                      "owner": "测试人", "line": "新手", "surveyLinks": {"wa": "https://example.test/id"},
                      "localizations": {"id": {"text": "Survei", "link": ""}}})
        ops.update(OWNER, request({"calendarItems": items}))
        self.assertEqual(ops.read(OWNER)["state"]["calendarItems"], [{**row, "cancelled": False} for row in items])

    def test_business_lines_are_shared_unique_and_optional_in_old_workspaces(self):
        self.assertEqual(ops.empty_state()["businessLines"], [])
        ops.update(OWNER, request({"players": [person()]}))
        def legacy(doc):
            doc["state"].pop("businessLines")

        store.mutate("operations", ops.SHARED_ID, legacy)
        self.assertEqual(ops.read(OWNER)["state"]["businessLines"], [])
        lines = [dict(name="UE", enabled=True), dict(name="英雄", enabled=False)]
        for value in (None, {}, ["UE"], [dict(name="", enabled=False)], [dict(name="x"*61, enabled=True)],
                      [dict(name="UE", enabled=1)], [dict(name="UE", enabled=True, extra=True)],
                      lines + [dict(name=" Ｕｅ ", enabled=False)]):
            with self.assertRaises(HTTPException) as exc:
                ops.update(OWNER, request({"businessLines": value}, 1))
            self.assertEqual(exc.exception.status_code, 422)
        ops.update(OWNER, request({"businessLines": lines}, 1))
        self.assertEqual(ops.read(OWNER)["state"]["businessLines"], lines)
        self.assertEqual(ops.read(OTHER)["state"]["businessLines"], lines)

    def test_mentions_publication_and_reminders_only_change_team_records(self):
        # Exercise the non-sandbox path with a real-shaped contact ID and no delivery services.
        self.enterContext(patch.object(config, "GROUP_OPS_SANDBOX", False))
        blocked = [self.enterContext(patch(target)) for target in (
            "app.integrations.feishu_client.send_message_to_user",
            "app.integrations.feishu_client.send_navigation_notification",
            "app.storage.feishu_navigation.register_document",
            "app.integrations.group_ops_lark.subprocess.run",
            "httpx.AsyncClient.send",
            "httpx.Client.send",
        )]
        day = "2026-12-17"
        draft = dict(id="T1", type="问卷调研", title="合成任务", owner="测试需求人",
                     requesterId="ou_fixture", note="@测试需求人", status="待发布", start=day, end=day,
                     groups=["g1"], audience=["P1"], notices={"g1": "合成公告"})
        ops.update(OWNER, request({"players": [person()], "tasks": [draft]}, messages=["保存 @测试需求人"]))
        published = ops.read(OWNER)["state"]["tasks"][0]
        published.update(status="进行中", publishedOn=day, groupSnapshot={"P1": ["g1"]})
        ops.update(OWNER, request({}, 1, upserts={"tasks": [published]}, messages=["登记发布"]))
        reminder = dict(pids=["P1"], text="@测试需求人 合成提醒", date=day, by=OWNER["name"])
        updated = {**published, "reminders": [reminder]}
        record = request({"notes": {day: {"g1": {"private": "@测试需求人"}}}}, 2,
                         upserts={"tasks": [updated]}, messages=["登记提醒"])
        self.assertEqual(ops.update(OWNER, record), ops.update(OWNER, record))
        shared = ops.read(OTHER)["state"]
        self.assertEqual(shared["tasks"], [updated])
        self.assertEqual(shared["notes"][day]["g1"]["private"], "@测试需求人")
        self.assertEqual(len(shared["logs"]), 3)
        for channel in blocked:
            channel.assert_not_called()

    def test_minimal_draft_defaults_and_deleted_lock_with_upserts(self):
        draft = dict(id="T1", status="待发布", type="社群活动")
        ops.update(OWNER, request({}, upserts={"tasks": [draft]}))
        saved = ops.read(OWNER)["state"]["tasks"][0]
        self.assertEqual(saved["title"], "")
        self.assertEqual(saved["groups"], [])
        self.assertEqual(saved["parts"], [dict(name="活动参与", base=0, bonus=0, min=1)])
        edited = {**saved, "title": "未命名任务", "start": "2026-10-02", "owner": ""}
        ops.update(OWNER, request({"tasks": [edited]}, 1))
        ops.update(OWNER, request({}, 2, upserts={"tasks": [{**edited, "deleted": True}]}))
        with self.assertRaises(HTTPException) as exc:
            ops.update(OWNER, request({}, 3, upserts={"tasks": [edited]}))
        self.assertEqual(exc.exception.status_code, 422)
        self.assertEqual(ops.read(OWNER)["state"]["tasks"], [{**edited, "deleted": True}])

    def test_imported_groups_are_reversible_and_shared_across_operators(self):
        self.assertEqual(ops.empty_state()["agendaGroups"], {})
        ops.update(OWNER, request({"players": [person()], "calendarItems": [calendar_item()]}))

        def legacy(doc):
            doc["state"].pop("agendaGroups")
            doc["state"]["agenda"] = [
                {"id": "CAL_first", "groups": ["g1"], "checked": True, "title": "招募邮件"},
                {"id": "CAL_second", "groups": [], "checked": False, "title": "招募邮件"},
            ]

        store.mutate("operations", ops.SHARED_ID, legacy)
        before = ops.read(OWNER)["state"]
        self.assertEqual(before["agendaGroups"], {})
        groups = {"CAL_first": ["g2"], "CAL_second": ["g1", "g2"]}
        ops.update(OWNER, request({"agendaGroups": groups}, 1, messages=["调整排期群组"]))
        saved = ops.read(OWNER)["state"]
        self.assertEqual(saved["agendaGroups"], groups)
        self.assertEqual(saved["logs"][0]["msg"], "调整排期群组")
        self.assertEqual(saved["logs"][1:], before["logs"])
        for section in before.keys() - {"agendaGroups", "logs"}:
            self.assertEqual(saved[section], before[section], section)
        self.assertEqual(ops.read(OTHER)["state"]["agendaGroups"], groups)
        with self.assertRaises(HTTPException) as exc:
            ops.update(OWNER, request({"agendaGroups": {}}, 1))
        self.assertEqual(exc.exception.status_code, 409)
        for version, remaining in enumerate(({"CAL_second": ["g1", "g2"]}, {}), 2):
            ops.update(OWNER, request({"agendaGroups": remaining}, version))
            state = ops.read(OWNER)["state"]
            self.assertEqual(state["agendaGroups"], remaining)
            self.assertEqual(state["agenda"], before["agenda"])

    def test_imported_groups_reject_invalid_changes_atomically(self):
        ops.update(OWNER, request({"players": [person()]}))
        agenda = [{"id": "CAL_demo", "groups": ["g1"]}, {"id": "EVT_other", "groups": ["g2"]}]
        store.mutate("operations", ops.SHARED_ID, lambda doc: doc["state"].update(agenda=agenda))
        before = ops.read(OWNER)
        invalid = [[], None, {"CAL_missing": ["g2"]}, {"EVT_other": ["g1"]}, {"__proto__": ["g2"]}]
        for gids in ([], ["g2", "g2"], ["unknown"], "g1", {"groups": ["g2"]}):
            invalid.append({"CAL_demo": gids})
        for value in invalid:
            with self.subTest(value=value):
                with self.assertRaises(HTTPException) as exc:
                    ops.update(OWNER, request({"agendaGroups": value}, 1))
                self.assertEqual(exc.exception.status_code, 422)
        for extra in ({"agenda": []}, {"agenda": [{"id": "CAL_demo", "groups": ["g2"]}]}):
            with self.assertRaises(HTTPException) as exc:
                ops.update(OWNER, request({"agendaGroups": {"CAL_demo": ["g2"]}, **extra}, 1))
            self.assertEqual(exc.exception.status_code, 422)
        self.assertEqual(ops.read(OWNER), before)

    def test_imported_deadlines_preserve_the_source_and_can_be_restored(self):
        ops.update(OWNER, request({"players": [person()]}))
        source = {"id": "CAL_first", "groups": ["g1"], "checked": True, "type": "任务规划",
                  "start": "2026-12-23", "end": "2026-12-23", "created": "2026-12-16 12:00:00"}

        def legacy(doc):
            doc["state"].pop("agendaDeadlines")
            doc["state"].update(agenda=[source], agendaGroups={"CAL_first": ["g2"]})

        store.mutate("operations", ops.SHARED_ID, legacy)
        before = ops.read(OWNER)["state"]
        self.assertEqual(before["agendaDeadlines"], {})
        for version, dates in enumerate(({"CAL_first": "2026-12-16"}, {"CAL_first": "2027-01-02"}, {}), 1):
            ops.update(OWNER, request({"agendaDeadlines": dates}, version))
            state = ops.read(OWNER)["state"]
            self.assertEqual(state["agendaDeadlines"], dates)
            self.assertEqual(state["agenda"], [source])
            self.assertEqual(state["agendaGroups"], before["agendaGroups"])
            self.assertEqual(ops.read(OTHER)["state"]["agendaDeadlines"], dates)

    def test_imported_deadlines_use_the_original_effective_start(self):
        ops.update(OWNER, request({"players": [person()]}))
        base = dict(start="2026-12-23", end="2026-12-23", created="2026-12-16 00:00:00")
        agenda = [
            dict(base, id="CAL_created"), dict(base, id="CAL_start", start="2026-12-17"),
            dict(base, id="CAL_explicit", start="2026-12-17", fromAt="2026-12-18 10:00:00"),
            dict(base, id="CAL_invalid", fromAt="2026-02-30"), dict(base, id="CAL_reversed", fromAt="2026-12-29"),
            dict(base, id="EVT_other"),
        ]
        store.mutate("operations", ops.SHARED_ID, lambda doc: doc["state"].update(agenda=agenda))
        before = ops.read(OWNER)
        for dates in (None, [], {"CAL_missing": "2026-12-24"}, {"EVT_other": "2026-12-24"},
                      {"CAL_created": "2026-12-32"}, {"CAL_created": ""}, {"CAL_created": None},
                      {"CAL_created": "2026-12-15"}, {"CAL_start": "2026-12-16"},
                      {"CAL_explicit": "2026-12-17"}, {"CAL_invalid": "2026-12-22"},
                      {"CAL_reversed": "2026-12-22"}):
            with self.subTest(dates=dates), self.assertRaises(HTTPException) as exc:
                ops.update(OWNER, request({"agendaDeadlines": dates}, 1))
            self.assertEqual(exc.exception.status_code, 422)
        self.assertEqual(ops.read(OWNER), before)

    def test_calendar_cancellation_preserves_history(self):
        row = calendar_item()
        ops.update(OWNER, request({"calendarItems": [row]}))
        with self.assertRaises(HTTPException):
            ops.update(OWNER, request({"calendarItems": []}, 1))
        cancelled = {**row, "cancelled": True}
        ops.update(OWNER, request({"calendarItems": [cancelled]}, 1))
        for items in ([], [row], [{**cancelled, "note": "已修改"}]):
            with self.assertRaises(HTTPException) as exc:
                ops.update(OWNER, request({"calendarItems": items}, 2))
            self.assertEqual(exc.exception.status_code, 422)
        items = [cancelled, {**row, "id": "EVT_2", "kind": "task", "cancelled": False}]
        ops.update(OWNER, request({"calendarItems": items}, 2))
        state = ops.read(OWNER)["state"]
        self.assertEqual(state["calendarItems"], items)
        self.assertEqual(state["tasks"], [])

    def test_overlapping_schedulers_do_not_repeat_or_destroy_group_history(self):
        start = "2026-02-01"
        rule = dict(start=start, freq="month", period=1, grace=14, join="all", exclude=[],
                    criteria=[dict(k="chat", op="lt", n=1)])
        plan = dict(enabled=True, saved=rule, next=start, runs=[])
        ops.update(OWNER, request({"players": [person()], "crewRules": {"g1": plan}}))
        ops.process_due(datetime(2026, 2, 1, 8, 59, tzinfo=BEIJING_TZ))
        self.assertEqual(ops.read(OWNER, True)["version"], 1)
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(ops.process_due, [datetime(2026, 2, 1, 9, tzinfo=BEIJING_TZ)] * 3))
        saved = ops.read(OWNER)
        self.assertEqual(saved["version"], 2)
        self.assertEqual(saved["state"]["players"][0]["groups"], ["g2"])
        self.assertEqual(len(saved["state"]["crewBatches"]), 1)
        self.assertEqual(saved["state"]["crewRules"]["g1"]["next"], "2026-03-01")
        with self.assertRaises(HTTPException):
            ops.update(OWNER, request({"players": [person()]}, 1))

    def test_workspace_legacy_roster_preview_and_lock(self):
        ops.update(OWNER, request({"players": [person()], "usePlatformRoster": True}))
        options = roster_sources.group_options(OWNER)
        self.assertEqual(len(options), 4)
        self.assertEqual(reward_batches.choices(OWNER)["groups"], options)
        self.assertEqual(roster_sources.group_options(OTHER), options)
        meta = group_tasks._rules_metadata(TaskRules(group_source_ids=["ops-g1"]), login=OWNER)
        self.assertEqual(meta["group_name"], "UE Discord 1.0")
        self.assertEqual(group_tasks._rules_metadata(TaskRules(group_source_ids=["ops-g1"]), login=OTHER), meta)
        with patch("app.integrations.feishu_sheets.read_sheet", side_effect=AssertionError("unexpected external read")):
            record = asyncio.run(reward_batches.create_other_reward(OtherRewardCreate(
                payout_date="2026-04-12", source_id="ops-g1", player_id="P1", amount=20, reason="参与测试"), OWNER))
            preview = asyncio.run(reward_batches.create_preview(
                RewardSelection(dates=["2026-04-12"], other_reward_ids=[record["id"]]), OWNER))
            self.assertTrue(preview["ready"])
            revisions = roster_sources.current_revisions(OWNER)
            ops.update(OWNER, request({"notes": {"2026-04-12": {"g1": {"topic": "仅记录"}}}}, 1))
            self.assertEqual(roster_sources.current_revisions(OWNER), revisions)
            batch = asyncio.run(reward_batches.generate_batch(preview["id"], BatchGenerate(
                expected_revision=preview["revision"], idempotency_key="operations_acceptance"), OWNER))
            self.assertEqual(batch["txt_preview"], "3000\t812345\t301-20\r\n")
            updated = deepcopy(person())
            updated["ori"] = "912345(3010)"
            ops.update(OWNER, request({}, 2, upserts={"players": [updated]}))
            self.assertNotEqual(revisions, roster_sources.current_revisions(OWNER))

    def test_changed_platform_account_invalidates_open_reward_preview(self):
        ops.update(OWNER, request({"players": [person()], "usePlatformRoster": True}))
        with patch("app.integrations.feishu_sheets.read_sheet", side_effect=AssertionError("unexpected external read")):
            record = asyncio.run(reward_batches.create_other_reward(OtherRewardCreate(
                payout_date="2026-04-12", source_id="ops-g1", player_id="P1", amount=20, reason="参与测试"), OWNER))
            preview = asyncio.run(reward_batches.create_preview(
                RewardSelection(dates=["2026-04-12"], other_reward_ids=[record["id"]]), OWNER))
            self.assertTrue(preview["ready"])
            updated = {**person(), "ori": "912345(3010)"}
            ops.update(OWNER, request({}, 1, upserts={"players": [updated]}))
            with self.assertRaises(HTTPException) as exc:
                asyncio.run(reward_batches.generate_batch(preview["id"], BatchGenerate(
                    expected_revision=preview["revision"], idempotency_key="operations_stale_account"), OWNER))
            self.assertEqual(exc.exception.status_code, 409)
            self.assertIn("名单", str(exc.exception.detail))

    def test_empty_platform_does_not_fall_back_to_configured_feishu(self):
        store.create("sources", "old_list", {"id": "old_list", "name": "旧名单", "sheet_id": "sheet_a",
                                             "revision": 1, "enabled": True})
        with patch("app.integrations.feishu_sheets.read_sheet", side_effect=AssertionError("unexpected Feishu read")):
            self.assertEqual({g["id"] for g in roster_sources.group_options(OTHER)},
                             {"ops-g1", "ops-g2", "ops-wa", "ops-hero"})
            with self.assertRaises(HTTPException) as exc:
                asyncio.run(roster_sources.read_roster_snapshot(OTHER))
        self.assertEqual(exc.exception.status_code, 409)
        self.assertIn("玩家管理", exc.exception.detail)
        self.assertNotIn("群组设置", exc.exception.detail)
        self.assertEqual(store.list_record_ids("snapshots"), [])
        self.assertEqual(store.list_record_ids("operations"), [])

    def test_legacy_shared_workspace_ignores_stored_source_and_preserves_it(self):
        old = ops._fresh()
        old["state"].update(players=[person()], usePlatformRoster=False)
        store.create("operations", ops.SHARED_ID, old)
        archived = {"id": "old_list", "name": "旧名单", "revision": 2, "enabled": True}
        store.create("sources", archived["id"], archived)

        def guard(fn):
            def check(collection, *args, **kwargs):
                self.assertNotEqual(collection, "sources")
                return fn(collection, *args, **kwargs)
            return check

        with patch.object(store, "list_records", guard(store.list_records)), \
             patch.object(store, "read", guard(store.read)), \
             patch("app.integrations.feishu_sheets.read_sheet", side_effect=AssertionError("unexpected external read")):
            self.assertTrue(ops.read(OTHER)["state"]["usePlatformRoster"])
            self.assertNotIn("old_list", {s["id"] for s in roster_sources.group_options(OWNER)})
            snapshot = asyncio.run(roster_sources.read_roster_snapshot(OWNER))
            self.assertCountEqual([(row["source_id"], row["player_id"]) for row in snapshot["entries"]],
                                  [("ops-g1", "P1"), ("ops-g2", "P1")])
            self.assertEqual({s["id"]: s["revision"] for s in snapshot["sources"]},
                             roster_sources.current_revisions(OTHER))
            self.assertEqual(store.list_record_ids("snapshots"), [snapshot["id"]])
            self.assertEqual(store.read("operations", ops.SHARED_ID), old)
            ops.update(OWNER, request({"notes": {"2026-04-12": {"g1": {"topic": "交接记录"}}}}))
            self.assertTrue(store.read("operations", ops.SHARED_ID)["state"]["usePlatformRoster"])
        self.assertEqual(store.read("sources", archived["id"]), archived)

    def test_retired_other_reward_group_blocks_settlement_without_deleting_history(self):
        ops.update(OWNER, request({"players": [person()]}))
        record = asyncio.run(reward_batches.create_other_reward(OtherRewardCreate(
            payout_date="2026-04-12", source_id="ops-g1", player_id="P1", amount=20, reason="历史登记"), OWNER))
        store.mutate("other_rewards", record["id"], lambda item: item.update(source_id="old_list"))
        before = store.read("other_rewards", record["id"])
        selection = RewardSelection(dates=["2026-04-12"], other_reward_ids=[record["id"]])
        with self.assertRaises(HTTPException) as exc:
            asyncio.run(reward_batches.create_preview(selection, OWNER))
        self.assertEqual(exc.exception.status_code, 409)
        self.assertIn("重新登记", exc.exception.detail)
        self.assertEqual(store.read("other_rewards", record["id"]), before)
        self.assertEqual(store.list_record_ids("ledger"), [])
