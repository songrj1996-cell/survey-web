"""Shared group workspace and legacy workflows, using ordinary whitelist members."""
import asyncio
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from test_group_operations import OTHER, PNG, WEBP, calendar_item, person
from test_group_tasks import LOGIN, WorkflowCase
from app.core import config, security
from app.routers import group_operations as routes
from app.schemas.group_tasks import TaskSettingsUpdate
from app.schemas.reward_batches import BatchGenerate, RewardSelection
from app.services import auth, group_tasks as tasks, reward_batches as rewards


class GroupTeamAccessTests(WorkflowCase):
    def setUp(self):
        super().setUp()
        self.members = [dict(login, enabled=True, perms=["groups"], perms_v=4) for login in (LOGIN, OTHER)]
        for module in (config, auth):
            self.enterContext(patch.object(module, "FEISHU_LOGIN_REQUIRED", True))
        self.enterContext(patch.object(security, "FEISHU_ADMIN_EMAILS", set()))
        self.enterContext(patch.object(security, "FEISHU_ALLOWED_EMAILS", set()))
        self.enterContext(patch.object(auth, "_load_whitelist", return_value=self.members))
        self.login = self.enterContext(patch.object(routes, "_current_login", AsyncMock(return_value=LOGIN)))
        app = FastAPI()
        app.include_router(routes.router)
        self.client = self.enterContext(TestClient(app))
        self.url = "/api/group-operations"

    def workspace(self, user):
        self.login.return_value = user
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_single_grant_shares_schedule_case_resolution_notes_and_source(self):
        doc = self.workspace(LOGIN)
        self.assertFalse(doc["canManageModels"])
        for key in ("annotate", "reward", "roster"):
            self.assertEqual(doc["permissions"][key], "use")
        entry = dict(id="C1", pid="P1", gid="g1", reason="聊天记录", reasonImages=[PNG], status="待处理")
        result = self.client.put(self.url, json={
            "workspace": doc["workspace"], "version": doc["version"], "change_id": "record_case",
            "changes": {"players": [person()], "cases": [entry], "calendarItems": [calendar_item()]},
            "messages": ["登记违规"],
        })
        self.assertEqual(result.status_code, 200, result.text)
        peer = self.workspace(OTHER)
        self.assertEqual(peer["state"]["cases"], [entry])
        self.assertEqual(peer["state"]["calendarItems"][0]["title"], calendar_item()["title"])
        resolved = dict(entry, status="已警告", desc="已联系", descImages=[WEBP])
        notes = {"2026-04-12": {"g1": {"private": "已处理，明日跟进"}}}
        result = self.client.put(self.url, json={
            "workspace": peer["workspace"], "version": peer["version"], "change_id": "resolve_case",
            "upserts": {"cases": [resolved]}, "changes": {"notes": notes, "usePlatformRoster": True},
            "messages": ["处理违规并交接"],
        })
        self.assertEqual(result.status_code, 200, result.text)
        state = self.workspace(LOGIN)["state"]
        self.assertEqual(state["cases"], [resolved])
        self.assertEqual(state["notes"], notes)
        self.assertTrue(state["usePlatformRoster"])
        self.assertEqual([log["actor"] for log in state["logs"]], [OTHER["name"], LOGIN["name"]])

    def test_only_validated_imports_are_team_sources(self):
        from app.services.reward_roster import require_import
        draft = {"owner_key": self.make_task()["owner_key"]}
        self.assertIs(require_import(draft, LOGIN), draft)
        with self.assertRaises(HTTPException) as denied:
            require_import(draft, OTHER, write=True)
        self.assertEqual(denied.exception.status_code, 404)
        draft.update(analysis_request={"sheet": 1}, analysis={"eligible_rows": 2})
        self.assertIs(require_import(draft, OTHER, write=True), draft)

    def test_peer_can_edit_another_members_task_and_prepare_rewards(self):
        task = self.make_task()
        changed = tasks.update_settings(task["id"], TaskSettingsUpdate(
            expected_version=task["version"], name="同事修订", payout_date="2026-10-14",
            base_reward=100, excellent_reward=100), OTHER)
        self.assertEqual(changed["owner_key"], task["owner_key"])
        self.assertEqual(changed["events"][-1]["actor_name"], OTHER["name"])
        self.assertEqual(tasks.load_task(task["id"], LOGIN)["rules"]["name"], "同事修订")
        self.assertTrue(rewards.choices(OTHER)["tasks"][0]["selectable"])
        doc = self.workspace(LOGIN)
        member = dict(person(), id="1234567890123456789", ori="818043063(6389)", groups=["g1"], groupChats={"g1": 0})
        result = self.client.put(self.url, json={
            "workspace": doc["workspace"], "version": doc["version"], "change_id": "add_member",
            "changes": {"players": [member]},
        })
        self.assertEqual(result.status_code, 200, result.text)
        selection = RewardSelection(dates=["2026-10-14"], task_versions={task["id"]: changed["version"]})
        preview = asyncio.run(rewards.create_preview(selection, OTHER))
        self.assertEqual(preview["selected_rows"][0]["identity"]["source_id"], "ops-g1")
        batch = asyncio.run(rewards.generate_batch(preview["id"], BatchGenerate(
            expected_revision=preview["revision"], idempotency_key="team-settlement-check-001"), OTHER))
        self.assertEqual(rewards.get_batch(batch["id"], LOGIN)["id"], batch["id"])
        self.assertFalse(rewards.choices(LOGIN)["tasks"][0]["selectable"])

    def test_revoked_disabled_and_partial_access_cannot_reuse_workspace_or_read_peer_records(self):
        task = self.make_task()
        peer = self.workspace(OTHER)
        self.assertEqual(tasks.load_task(task["id"], OTHER)["id"], task["id"])
        for enabled, perms in ((True, []), (False, ["groups"]), (True, ["reward", "annotate"])):
            with self.subTest(enabled=enabled, perms=perms):
                self.members[1].update(enabled=enabled, perms=perms)
                self.assertEqual(self.client.get(self.url).status_code, 403)
                self.assertEqual(self.client.get(self.url + "?version_only=true").status_code, 403)
                response = self.client.put(self.url, json={
                    "workspace": peer["workspace"], "version": peer["version"],
                    "change_id": "unauthorized_save", "changes": {"notes": {}},
                })
                self.assertEqual(response.status_code, 403)
                for write in (False, True):
                    with self.assertRaises(HTTPException) as denied:
                        tasks.load_task(task["id"], OTHER, write=write)
                    self.assertIn(denied.exception.status_code, (403, 404))
                try:
                    choices = rewards.choices(OTHER)
                except HTTPException as denied:
                    self.assertEqual(denied.status_code, 403)
                else:
                    self.assertEqual(choices["tasks"], [])
        self.assertEqual(self.workspace(LOGIN)["version"], peer["version"])
