"""One team workspace. Permissions, audit names and write tokens belong to the login."""
import asyncio
from contextlib import asynccontextmanager, suppress
from hashlib import sha256
import json

from fastapi import HTTPException

from app.core import config
from app.core.feature_permissions import GROUP_FEATURES
from app.core.runtime_logging import runtime_log
from app.core.security import _is_admin
from app.core.time_utils import beijing_now
from app.services.auth import _get_user_permission_levels
from app.services.feature_access import owner_identity, require_permission
from app.services.group_ops_rotation import run_due, validate_rotation
from app.services.group_ops_tasks import validate_tasks
from app.services.group_ops_validation import COLLECTIONS, GROUPS, _check, _index, validate_state
from app.storage import group_workflow as store

SHARED_ID = "team"


def _key(login):
    # Reject writes from a different login or from an old per-user tab.
    return sha256(("team:" + owner_identity(login)["owner_key"]).encode()).hexdigest()


def _authorize(login):
    # The joint workspace includes identifiable accounts, raw feedback and amounts.
    levels = _get_user_permission_levels(login)
    for feature in GROUP_FEATURES:
        require_permission(login, feature, write=True, permissions=levels)
    return owner_identity(login)


def empty_state():
    return {
        "players": [], "tasks": [], "cases": [], "batches": [], "logs": [],
        "rules": [{"gid": gid, "chatMin": None, "monthly": None} for gid in GROUPS],
        "recruits": [], "crewBatches": [], "crewRules": {}, "crewBaseCounts": {},
        "notes": {}, "weekly": {}, "calendarItems": [], "agendaGroups": {}, "agendaDeadlines": {}, "businessLines": [],
        "usePlatformRoster": True,
    }


def _fresh():
    return {"version": 0, "state": empty_state(), "last_change": ""}


def _initial(identifiers):
    """Use a single legacy workspace without rewriting it or combining unrelated player IDs."""
    if not identifiers:
        return _fresh()
    if len(identifiers) != 1:
        raise HTTPException(409, "发现多份旧版群组工作台，请先核对共用哪一份。原记录已保留，未自动合并。")
    previous = store.read("operations", identifiers[0])
    state = {**empty_state(), **previous["state"], "usePlatformRoster": True}
    return {"version": previous["version"], "state": state, "last_change": ""}


def _team():
    with store.locked():
        return store.read("operations", SHARED_ID) or _initial(store.list_record_ids("operations"))


def _summary(doc, actor):
    return {"version": doc["version"], "today": beijing_now().date().isoformat(),
            "workspace": actor}


def read(login, version_only=False):
    identity = _authorize(login)
    actor = _key(login)
    doc = _team()
    result = _summary(doc, actor)
    if not version_only:
        # Old shared workspaces may still contain a disabled platform toggle.
        result.update(state={**empty_state(), **doc["state"], "usePlatformRoster": True}, sharedWorkspace=True,
                      actor=identity["owner_name"],
                      canManageModels=_is_admin(login),
                      sandbox=config.GROUP_OPS_SANDBOX, permissions=_get_user_permission_levels(login))
    return result


def _messages(actor, body):
    now = beijing_now().strftime("%Y-%m-%d %H:%M:%S")
    return [{"actor": actor, "time": now, "msg": message[:1024]}
            for message in (body.messages or ["更新群组记录"])]


def _changes(old, body):
    """Apply only records changed by this UI event. Never treat omission as deletion."""
    result = dict(body.changes)
    if "calendarItems" in result:
        items = result["calendarItems"]
        _check(isinstance(items, list) and all(isinstance(row, dict) for row in items), "日历条目格式不正确")
        result["calendarItems"] = [{"cancelled": False, **row} for row in items]
    _check(set(body.order) <= body.upserts.keys())
    for name, rows in body.upserts.items():
        _check(name in COLLECTIONS and name not in result)
        by_id = _index(old[name])
        by_id.update(_index(rows))
        keys = body.order.get(name, list(by_id))
        _check(len(keys) == len(by_id) and set(keys) == by_id.keys(), "记录顺序不完整")
        result[name] = [by_id[k] for k in keys]
    if "tasks" in result:
        _check(isinstance(result["tasks"], list), "任务列表格式不正确")
        existing = _index(old["tasks"])
        # Only populate missing fields on first save. In particular, never
        # backfill a locked record or change a draft during a soft deletion.
        drafts = []
        for row in result["tasks"]:
            if row["id"] not in existing and row.get("status") == "待发布" and not row.get("archive"):
                part = "活动参与" if row.get("type") == "社群活动" else "任务反馈"
                row = {"title": "", "start": "", "end": "", "groups": [], "audience": [], "notices": {},
                       "responses": [], "parts": [{"name": part, "min": 1, "base": 0, "bonus": 0}], **row}
            drafts.append(row)
        result["tasks"] = drafts
    return result


def update(login, body):
    identity = _authorize(login)
    actor = _key(login)
    if body.workspace != actor:
        raise HTTPException(403, "登录账号已变化，请重新载入工作台")
    if body.changes.get("usePlatformRoster", True) is not True:
        raise HTTPException(409, "仅使用平台名单，请刷新后到「玩家管理」维护成员")
    if not body.changes and not body.messages and not body.upserts:
        raise HTTPException(422, "没有需要保存的内容")
    try:
        encoded = json.dumps(body.model_dump(), ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError):
        raise HTTPException(422, "无法保存无效数据") from None
    if len(encoded) > config.GROUP_OPS_IMPORT_LIMIT:
        raise HTTPException(413, "本次数据超出容量，请分批导入")
    token = sha256(encoded).hexdigest()

    def apply(doc):
        if doc["last_change"] == token:
            return {**_summary(doc, actor), "logs": doc["last_logs"]}
        if doc["version"] != body.version:
            raise HTTPException(409, "共享工作台已由其他同事、页面或自动计划更新，请重新载入并核对")
        old = {**empty_state(), **doc["state"], "usePlatformRoster": True}
        try:
            changes = _changes(old, body)
            state = {**old, **changes}
            validate_state(old, state, changes)
            validate_tasks(old, state)
            validate_rotation(old, state, sandbox=config.GROUP_OPS_SANDBOX)
        except ValueError as exc:
            message = str(exc)
            raise HTTPException(422, message if message and not message.isascii() else "群组数据校验失败，请检查日期和数值") from None
        except (AttributeError, KeyError, IndexError, TypeError, OverflowError):
            raise HTTPException(422, "群组数据不完整，请核对账号、任务和批次") from None
        entries = _messages(identity["owner_name"], body)
        state["logs"] = entries + old["logs"]
        doc.update(state=state, version=doc["version"] + 1, last_change=token,
                   last_logs=entries, updated_at=beijing_now().isoformat())
        return {**_summary(doc, actor), "logs": entries}

    with store.locked():
        identifiers = store.list_record_ids("operations")
        initial = None if SHARED_ID in identifiers else _initial(identifiers)
        return store.mutate("operations", SHARED_ID, apply, default=initial)


def platform_roster(login):
    """Read shared players regardless of any saved legacy roster preference."""
    if config.FEISHU_LOGIN_REQUIRED:
        permissions = _get_user_permission_levels(login)
        if not any(permissions.get(key) for key in GROUP_FEATURES):
            raise HTTPException(403, "没有名单维护或相关业务功能权限")
    state = _team()["state"]
    return {"state": {"players": state["players"]}}


def process_due(when=None):
    when = when or beijing_now()
    # Re-read inside the same inter-process lock as manual updates. A second
    # server worker will see the new next-run date, never a stale candidate.
    with store.locked():
        doc = _team()
        if not any(p.get("enabled") and p.get("next", "") <= when.date().isoformat()
                   for p in doc["state"]["crewRules"].values()):
            return False
        if not run_due(doc["state"], when):
            return False
        doc.update(version=doc["version"] + 1, last_change="", updated_at=when.isoformat())
        store.mutate("operations", SHARED_ID, lambda current: current.update(doc), default=doc)
        return True


async def _schedule():
    while True:
        try:
            await asyncio.to_thread(process_due)
        except Exception:
            runtime_log("成员更替", "error", "无法读取自动计划，将在下轮重试")
        await asyncio.sleep(config.GROUP_OPS_POLL_SECONDS)


@asynccontextmanager
async def operations_lifespan():
    worker = asyncio.create_task(_schedule())
    try:
        yield
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker
