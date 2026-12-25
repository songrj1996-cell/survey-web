"""Platform roster snapshots shared by annotation and reward processing."""
import re
import uuid

from fastapi import HTTPException

from app.services.feature_access import require_permission
from app.services.group_tasks import fingerprint, now
from app.services.group_operations import platform_roster
from app.services.group_ops_validation import GROUPS
from app.storage import group_workflow as store


def _business_access(login):
    for feature in ("annotate", "reward", "roster"):
        try:
            require_permission(login, feature)
            return
        except HTTPException as exc:
            if exc.status_code not in (401, 403):
                raise
    raise HTTPException(403, "没有名单维护或相关业务功能权限")


# Old clients may still have the Feishu settings dialog open. Do not access
# archived credentials, URLs or configuration, even to disable a source.
_RETIRED = "飞书名单来源已停用，请到「玩家管理」维护平台名单"


def list_sources(login):
    require_permission(login, "roster")
    raise HTTPException(410, _RETIRED)


async def inspect_source(request, login):
    require_permission(login, "roster")
    raise HTTPException(410, _RETIRED)


async def save_source(request, login, source_id=None):
    require_permission(login, "roster", write=True)
    raise HTTPException(410, _RETIRED)


async def validate_formula_reference(source_id, login):
    _business_access(login)
    raise HTTPException(410, "飞书名单公式已停用，请从「玩家管理」导出名单，或从奖励批次下载发放清单")


def group_options(login):
    """Business labels only; no roster data is exposed."""
    _business_access(login)
    return [{"id": f"ops-{gid}", "name": label} for gid, label in GROUPS.items()]


def _workspace_snapshot(workspace, *, persist=True):
    """Use the shared platform groups for settlement and annotation identity checks."""
    entries = []
    sources = []
    stamp = now()
    for gid, label in GROUPS.items():
        source_id = f"ops-{gid}"
        group_rows = []
        for person in workspace["state"]["players"]:
            if gid not in person["groups"]:
                continue
            ori = re.sub(r"\s+", "", person.get("ori") or "").replace("（", "(").replace("）", ")")
            account_ok = re.fullmatch(r"[0-9]+\([0-9]+\)", ori)
            pid = person["id"]
            group_rows.append({
                "key": f"{source_id}_{pid}", "player_id": pid, "nickname": person["name"], "ori": ori,
                "group_name": label, "source_id": source_id, "row_number": len(group_rows) + 1,
                "eligible": person["active"], "status": "在群" if person["active"] else "已离群",
                "status_error": "", "identity_error": "" if account_ok else "请在玩家管理核对正式服 uid(zoneid)",
            })
        # Only a roster change invalidates a reward preview. Saving a note does not.
        revision = int(fingerprint(group_rows)[:12], 16)
        sources.append({"id": source_id, "name": label, "revision": revision, "row_count": len(group_rows),
                        "read_at": stamp, "spreadsheet": "平台名单", "sheet_id": gid, "sheet_title": label})
        entries.extend({**row, "source_revision": revision} for row in group_rows)
    if not entries:
        raise HTTPException(409, "平台名单为空，请到「玩家管理」添加或导入成员后重试")
    snapshot = {"id": uuid.uuid4().hex, "provider": "platform", "read_at": stamp, "sources": sources, "entries": entries,
                "fingerprint": fingerprint(entries)}
    if persist:
        store.create("snapshots", snapshot["id"], snapshot)
    return snapshot


def current_revisions(login):
    """Recheck the platform roster while holding the reward commit lock."""
    snapshot = _workspace_snapshot(platform_roster(login), persist=False)
    return {s["id"]: s["revision"] for s in snapshot["sources"]}


async def read_roster_snapshot(login):
    _business_access(login)
    with store.locked():
        return _workspace_snapshot(platform_roster(login))
