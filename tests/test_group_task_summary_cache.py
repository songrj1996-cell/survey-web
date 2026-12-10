"""Task listing regressions using synthetic documents in pytest's temporary directory."""
from copy import deepcopy
import os
from unittest.mock import patch

import pytest

from app.core import config, security
from app.schemas.group_tasks import TaskRules
from app.schemas.requests import GroupManagementPreferencesPatch
from app.services import auth, group_access, group_tasks as tasks, reward_batches as rewards
from app.services.feature_access import owner_identity
from app.storage import group_workflow as store

OWNER = {"email": "owner@example.test", "name": "合成负责人"}
OTHER = {"email": "other@example.test", "name": "另一位负责人"}
ADMIN = {"email": "admin@example.test", "name": "合成管理员"}


@pytest.fixture
def workflow(tmp_path, monkeypatch):
    root = tmp_path / "workflow"
    monkeypatch.setattr(config, "GROUP_WORKFLOW_DATA_DIR", root)
    monkeypatch.setattr(config, "FEISHU_LOGIN_REQUIRED", True)
    monkeypatch.setattr(security, "FEISHU_ADMIN_EMAILS", {ADMIN["email"]})
    monkeypatch.setattr(security, "FEISHU_ALLOWED_EMAILS", set())
    levels = {login["email"]: {"annotate": "use", "reward": "use"} for login in (OWNER, OTHER, ADMIN)}

    def permissions(login):
        return levels[login["email"]]

    monkeypatch.setattr(auth, "_get_user_permission_levels", permissions)
    monkeypatch.setattr(rewards, "_get_user_permission_levels", permissions)
    return root, levels


def save_task(identifier, *, login=OWNER, queued_at=None):
    rules = TaskRules(name=identifier, payout_date="2026-10-14", base_reward=20,
                      excellent_reward=10, ai_detect=False).model_dump(mode="json")
    document = {
        **owner_identity(login), "id": identifier, "created_at": "2026-10-01", "updated_at": "2026-10-01",
        "version": 1, "rules": rules, "confirmed_version": 1, "ai_confirmation_complete": False,
        "headers": ["playerid", "反馈"], "column_types": {}, "mapping": {"id_col": 0, "open_text_cols": [1]},
        "feedback": [{
            "id": "response", "source_row": 2, "cells": ["1001", "合成反馈" * 4000],
            "player_id": "stale", "excluded": True, "corrections": {},
            "quality_complete": True, "quality": {"overall": "优秀反馈", "q_labels": {"col_1": "优秀反馈"}},
        }],
        "roster_snapshot": {"id": "synthetic-snapshot", "entries": [
            {"key": "synthetic-entry", "player_id": "1001", "ori": "10001(2001)",
             "source_id": "group_a", "eligible": True},
        ]}, "duplicate_decisions": {}, "runs": [], "events": [], "uploads": [], "feedback_versions": [],
        "run": None,
    }
    if queued_at:
        document["run"] = {"id": "run-" + identifier, "status": "queued", "queued_at": queued_at,
                           "stage": "ai", "owner_login": {"email": "synthetic@example.test"}}
    return store.create("tasks", identifier, document)


def test_cold_and_warm_lists_match_fresh_checks(workflow):
    saved = save_task("alpha")
    expected = tasks.task_view(saved, OWNER, summary=True)
    detail = tasks.task_view(saved, OWNER)
    assert detail["feedback"][0]["player_id"] == "1001"
    assert expected["workflow"]["max_step"] == 6
    assert expected["summary"] == {"feedback_count": 1, "player_count": 1, "complete_count": 1,
                                   "pending_count": 0, "base": 20, "excellent": 10}
    assert expected["status"] == "confirmed"
    assert expected["reward_ready"] is True
    assert not {"feedback", "feedback_versions", "events", "uploads", "roster_snapshot", "runs",
                "confirmation_issues"}.intersection(expected)

    with patch.object(store, "_read", wraps=store._read) as reads, patch.object(
        tasks, "_refresh_checks", wraps=tasks._refresh_checks,
    ) as checks:
        listed = tasks.list_tasks(OWNER)
        assert listed == [{**expected, "queue_position": None}]
        cold_checks = checks.call_count
        assert cold_checks > 0

        # Response mutations must never reach the shared cache.
        listed[0]["rules"]["name"] = "tampered"
        listed[0]["annotation"]["options"]["quality"] = False
        assert tasks.list_tasks(OWNER) == [{**expected, "queue_position": None}]
        assert rewards.choices(OWNER)["tasks"] == [{**expected, "consumed": None, "selectable": True}]
        assert checks.call_count == cold_checks
        assert [call.args[0].stem for call in reads.call_args_list if call.args[0].parent.name == "tasks"] == ["alpha"]
    assert store.read("tasks", "alpha") == saved


def test_file_updates_deletion_and_data_root_switch(workflow, tmp_path, monkeypatch):
    root, _ = workflow
    alpha = save_task("alpha")
    save_task("beta")
    tasks.list_tasks(OWNER)

    path = root / "tasks" / "alpha.json"
    old_stamp = path.stat().st_mtime_ns
    store.mutate("tasks", "alpha", lambda task: task.update(version=2, updated_at="2026-10-02"))
    with patch.object(store, "_read", wraps=store._read) as reads:
        by_id = {item["id"]: item for item in tasks.list_tasks(OWNER)}
        assert by_id["alpha"]["version"] == 2
        assert by_id["alpha"]["updated_at"] == "2026-10-02"
        assert by_id["beta"]["version"] == 1
        assert [call.args[0] for call in reads.call_args_list if call.args[0].parent.name == "tasks"] == [path.resolve()]

    # A direct external metadata-only edit invalidates the same task without a version bump.
    stamp = path.stat()
    os.utime(path, ns=(stamp.st_atime_ns, max(stamp.st_mtime_ns, old_stamp) + 1_000_000_000))
    with patch.object(tasks, "_refresh_checks", wraps=tasks._refresh_checks) as checks:
        tasks.list_tasks(OWNER)
        assert checks.call_count > 0
    path.unlink()
    assert [item["id"] for item in tasks.list_tasks(OWNER)] == ["beta"]

    monkeypatch.setattr(config, "GROUP_WORKFLOW_DATA_DIR", tmp_path / "second-workflow")
    assert rewards.choices(OWNER)["tasks"] == []
    replacement = deepcopy(alpha)
    replacement["rules"]["name"] = "另一隔离目录的同 ID 任务"
    store.create("tasks", "alpha", replacement)
    assert [item["rules"]["name"] for item in tasks.list_tasks(OWNER)] == [replacement["rules"]["name"]]


def test_scope_permissions_queue_and_ledger_stay_live(workflow):
    root, levels = workflow
    save_task("alpha")
    save_task("mine", queued_at="2026-10-02")
    save_task("theirs", login=OTHER, queued_at="2026-10-01")

    def by_id(items):
        return {item["id"]: item for item in items}

    assert by_id(tasks.list_tasks(OWNER))["mine"]["queue_position"] == 2
    assert set(by_id(tasks.list_tasks(OTHER))) == {"theirs"}
    assert set(by_id(rewards.choices(ADMIN)["tasks"])) == {"alpha", "mine", "theirs"}
    group_access.save_admin_preferences(ADMIN, GroupManagementPreferencesPatch(only_self=True, expected_revision=0))
    assert tasks.list_tasks(ADMIN) == rewards.choices(ADMIN)["tasks"] == []
    levels[OWNER["email"]] = {"annotate": "read", "reward": "read"}
    assert by_id(tasks.list_tasks(OWNER))["alpha"]["can_edit"] is False
    item = by_id(rewards.choices(OWNER)["tasks"])["alpha"]
    assert item["can_edit"] is item["selectable"] is False
    levels[OWNER["email"]] = {"annotate": "use", "reward": "use"}

    store.mutate("tasks", "theirs", lambda task: task["run"].update(schedule_at="2026-10-03"))
    assert by_id(tasks.list_tasks(OWNER))["mine"]["queue_position"] == 1
    with patch.object(tasks, "_refresh_checks", side_effect=AssertionError("unchanged tasks must stay warm")):
        store.create("ledger", "payouts", {"claims": {"task:alpha": "batch"}, "batches": {
            "batch": {**owner_identity(OWNER), "id": "batch", "status": "pending",
                      "task_versions": {"alpha": {"version": 1}}}}})
        item = by_id(rewards.choices(OWNER)["tasks"])["alpha"]
        assert item["consumed"] == "batch"
        assert item["selectable"] is False
        assert "settlement" not in item
        store.mutate("ledger", "payouts", lambda ledger: ledger["batches"]["batch"].update(
            status="paid", paid_at="2026-10-04", paid_by="测试发奖人"))
        paid = by_id(tasks.list_tasks(OWNER))["alpha"]["settlement"]
        assert paid == {"batch_id": "batch", "version": 1, "paid_at": "2026-10-04",
                        "paid_by": "测试发奖人", "changed": False}
        assert by_id(rewards.choices(OWNER)["tasks"])["alpha"]["settlement"] == paid
        store.mutate("ledger", "payouts", lambda ledger: (ledger["claims"].clear(), ledger["batches"].clear()))
        assert by_id(rewards.choices(OWNER)["tasks"])["alpha"]["selectable"] is True
        assert "settlement" not in by_id(tasks.list_tasks(OWNER))["alpha"]
        (root / "ledger" / "payouts.json").write_text("[]", encoding="utf-8")
        assert by_id(tasks.list_tasks(OWNER))["alpha"]["settlement_unavailable"] is True
