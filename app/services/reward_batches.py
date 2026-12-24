"""Fresh roster settlement, immutable batches and atomic source claims."""
from collections import defaultdict
from copy import deepcopy
import re
import uuid

from fastapi import HTTPException
from app.core.player_identity import PlayerIdentityIndex, player_identity_key
from app.core.time_utils import parse_to_beijing

from app.schemas.reward_roster import RewardAnalyzeRequest
from app.services import group_tasks as tasks
from app.services.feature_access import owner_identity, require_permission
from app.services.group_access import can_read, record_scope, require_record
from app.services.reward_roster import _build_conflicts, _build_result, _parse_account, analyze_reward_session, get_reward_session, delete_import, import_is_ready
from app.services.auth import _get_user_permission_levels
from app.core import config
from app.services.roster_sources import current_revisions, group_options, read_roster_snapshot
from app.services.task_records import aggregate_players
from app.storage import group_workflow as store


SKIP_IDENTITY_CHOICE = "__skip__"


def _ledger():
    return store.read("ledger", "payouts") or {"batches": {}, "claims": {}, "idempotency": {}}


def _batch_date_prefix(created_at):
    timestamp = parse_to_beijing(created_at)
    return timestamp.strftime("%y%m%d") if timestamp else None


def _default_batch_names(batches):
    by_date = defaultdict(list)
    for batch in batches:
        prefix = _batch_date_prefix(batch.get("created_at"))
        if prefix:
            by_date[prefix].append(batch)
    return {
        batch["id"]: f"{prefix}-{index}批"
        for prefix, same_day in by_date.items()
        for index, batch in enumerate(sorted(same_day, key=lambda item: (parse_to_beijing(item["created_at"]), item["id"])), 1)
    }


def _batch_view(batch, login, fallback_name=None):
    result = deepcopy(batch)
    result["name"] = batch.get("name") or fallback_name
    result.setdefault("status", "pending")
    result.setdefault("revision", 1)
    result["can_manage"] = (not config.FEISHU_LOGIN_REQUIRED
                            or _get_user_permission_levels(login).get("reward") == "use")
    return result


def _replay_batch(batch, login, batches):
    require_record(batch, login, write=True)
    if batch.get("status") == "voided":
        raise HTTPException(409, "原批次已作废，请重新选择来源并预览，不能重放原生成请求")
    fallback = _default_batch_names(batches.values()).get(batch["id"]) if not batch.get("name") else None
    return _batch_view(batch, login, fallback)


def _require_fresh_preview(ledger, identifier):
    if any(batch.get("preview_id") == identifier and batch.get("status") == "voided"
           for batch in ledger["batches"].values()):
        raise HTTPException(409, "此预览对应的批次已作废，请重新选择来源并创建新预览")


def choices(login):
    permissions = _get_user_permission_levels(login)
    require_permission(login, "reward", permissions=permissions)
    access = record_scope(login)
    may_write = not config.FEISHU_LOGIN_REQUIRED or permissions.get("reward") == "use"
    ledger = _ledger()
    settlements = tasks._paid_task_settlements(ledger)
    available = tasks.task_list_items(access, can_edit=permissions.get("annotate") == "use", settlements=settlements)
    for item in available:
        item["consumed"] = ledger["claims"].get("task:" + item["id"])
        item["selectable"] = item["reward_ready"] and may_write and not item["consumed"]
    others = []
    for record in store.list_records("other_rewards"):
        if access.can_read(record):
            for reward in record["records"] if record.get("kind") == "other_rewards_bulk" else [record]:
                item = deepcopy(reward)
                if record.get("kind") == "other_rewards_bulk":
                    item["bulk_id"] = record["id"]
                item["consumed"] = ledger["claims"].get("other:" + item["id"])
                item["selectable"] = may_write and not item["consumed"]
                others.append(item)
    imports = []
    for record in store.list_records("imports"):
        if record.get("deleted_at") or not access.can_read(record) or not import_is_ready(record):
            continue
        totals = defaultdict(int)
        for row in (record.get("analysis") or {}).get("eligible_rows", []):
            totals[row["date"]] += row["total_reward"]
        imports.append({
            **{key: record.get(key) for key in ("id", "filename", "owner_name", "analysis_request", "created_at")},
            "estimated_totals": dict(totals), "can_delete": may_write, "selectable": may_write,
        })
    groups = group_options(login)
    default_names = _default_batch_names(ledger["batches"].values())
    return {"tasks": available, "other_rewards": others, "imports": imports, "groups": groups,
            "batches": [{**{key: batch.get(key) for key in ("id", "created_at", "owner_name", "dates", "total_diamonds", "unique_accounts")},
                         "name": batch.get("name") or default_names.get(batch["id"]),
                         "status": batch.get("status", "pending"), "revision": batch.get("revision", 1)}
                        for batch in ledger["batches"].values() if access.can_read(batch)]}


async def create_other_reward(request, login):
    require_permission(login, "reward", write=True)
    if not request.reason.strip() or not request.player_id.strip():
        raise HTTPException(422, "请填写 playerid 和奖励原因")
    snapshot = await read_roster_snapshot(login)
    if request.source_id not in {source["id"] for source in snapshot["sources"]}:
        raise HTTPException(422, "所属群已停用或不存在，请刷新后重新选择平台群组")
    candidates = [row for row in snapshot["entries"] if row["source_id"] == request.source_id and row["player_id"] == request.player_id.strip()]
    chosen = [row for row in candidates if row["key"] == request.candidate_key] if request.candidate_key else candidates
    if len(chosen) != 1 or chosen[0]["identity_error"]:
        raise HTTPException(409, {"message": "其他奖励身份不唯一或账号错误，请修正后录入", "candidates": candidates})
    record = {**request.model_dump(mode="json"), "id": uuid.uuid4().hex, **owner_identity(login),
              "created_at": tasks.now(), "identity": chosen[0], "snapshot_id": snapshot["id"]}
    return store.create("other_rewards", record["id"], record)


async def create_other_rewards_bulk(request, login):
    require_permission(login, "reward", write=True)
    owner = owner_identity(login)
    identifier = "bulk_" + tasks.fingerprint([owner["owner_key"], request.idempotency_key])
    payload = request.model_dump(mode="json", exclude={"idempotency_key"})
    payload["reason"] = payload["reason"].strip()
    if not payload["reason"]:
        raise HTTPException(422, "请填写奖励内容")
    fingerprint = tasks.fingerprint(payload)

    def replay(saved):
        require_record(saved, login, write=True)
        if saved.get("payload_fingerprint") != fingerprint:
            raise HTTPException(409, "本次保存内容已变化，请重新打开录入窗口后提交")
        return {"records": deepcopy(saved["records"]), "count": len(saved["records"]),
                "total_diamonds": sum(row["amount"] for row in saved["records"])}

    saved = store.read("other_rewards", identifier)
    if saved:
        return replay(saved)
    snapshot = await read_roster_snapshot(login)
    if request.source_id not in {source["id"] for source in snapshot["sources"]}:
        raise HTTPException(422, "所属群已停用或不存在，请刷新后重新选择平台群组")
    by_player = PlayerIdentityIndex(
        (row["player_id"], row) for row in snapshot["entries"] if row["source_id"] == request.source_id
    )
    records, issues, seen = [], [], {}
    created_at = tasks.now()
    for line_number, raw in enumerate(request.player_ids_text.splitlines(), 1):
        player_id = player_identity_key(raw)
        if not player_id:
            continue
        candidates = by_player.matches(player_id) if len(player_id) <= 200 else []
        identity = candidates[0] if len(candidates) == 1 else None
        seen_key = player_identity_key(identity["player_id"]) if identity is not None else player_id
        issue = ""
        if seen_key in seen:
            issue = f"playerid 与第 {seen[seen_key]} 行重复"
        elif len(player_id) > 200:
            issue = "playerid 过长，请确认每行只有一个玩家"
        elif identity is None:
            issue = "所选群找不到该 playerid" if not candidates else "所选群存在多个匹配身份，请核对名单"
        elif identity["identity_error"]:
            issue = "名单身份或游戏账号错误，请核对名单"
        seen.setdefault(seen_key, line_number)
        if issue:
            issues.append({"line_number": line_number, "player_id": raw.strip(), "message": issue})
            continue
        records.append({"id": f"{identifier}_{len(records)}", **owner, "payout_date": payload["payout_date"],
                        "source_id": request.source_id, "player_id": identity["player_id"], "amount": request.amount,
                        "reason": payload["reason"], "candidate_key": identity["key"], "identity": identity,
                        "snapshot_id": snapshot["id"], "created_at": created_at})
    if issues:
        raise HTTPException(422, {"message": "本次未保存任何奖励，请修正以下行后整批保存", "issues": issues})
    if not records:
        raise HTTPException(422, "请填写 playerid，每行一个玩家")
    # One atomic document prevents partial batches even if a write is interrupted.
    # Entries keep independent IDs so existing selection and payout claims still apply.
    with store.locked():
        saved = store.read("other_rewards", identifier)
        if saved:
            return replay(saved)
        saved = store.create("other_rewards", identifier, {
            "id": identifier, "kind": "other_rewards_bulk", **owner, "created_at": created_at,
            "payload_fingerprint": fingerprint, "records": records})
    return replay(saved)


def _other_reward_record(identifier, login, cache):
    # Legacy UUID records remain untouched; new entry IDs address a batch document.
    match = re.fullmatch(r"(bulk_[0-9a-f]{64})_([0-9]{1,10})", identifier)
    if match:
        document_id, index = match.groups()
        if document_id not in cache:
            cache[document_id] = require_record(store.read("other_rewards", document_id), login, write=True)
        document = cache[document_id]
        records = document.get("records", [])
        number = int(index)
        if number < len(records) and records[number]["id"] == identifier:
            return records[number]
        raise HTTPException(404, "其他奖励记录不存在")
    record = require_record(store.read("other_rewards", identifier), login, write=True)
    if record.get("kind") == "other_rewards_bulk":
        raise HTTPException(404, "请选择具体玩家的其他奖励记录")
    return record


def _collect_sources(selection, login):
    dates = selection["dates"]
    if len(dates) != len(set(dates)):
        raise HTTPException(422, "发奖日期不能重复")
    rows, versions, claims = [], {}, []
    for task_id, version in selection["task_versions"].items():
        task = tasks.load_task(task_id, login, write=True, feature="reward")
        if task["version"] != version or not tasks.reward_ready(task):
            raise HTTPException(409, "选定任务已更新或标注尚未完整，请重新选择当前完整版本")
        task = tasks.reward_source_task(task)
        if task["rules"]["payout_date"] not in dates:
            raise HTTPException(422, "选定任务的发奖日期不在本次明确选择范围")
        versions[task_id] = {"version": version, "rules": task["rules"], "confirmed_at": task.get("confirmed_at")}
        claims.append("task:" + task_id)
        for index, player in enumerate(aggregate_players(task), 1):
            rows.append({"row_id": f"task-{task_id}-{tasks.fingerprint(player['player_id'])[:16]}",
                         "source_kind": "task", "source_key": "task:" + task_id, "task_id": task_id,
                         "sheet": "", "source_id": "", "row_number": index,
                         "date": task["rules"]["payout_date"], "task": task["rules"]["name"], "player_id": player["player_id"],
                         "previous_identity": player["identity"], "response_ids": player["response_ids"],
                         "reward_excluded": player["reward_excluded"],
                         "normal_reward": player["base"], "excellent_reward": player["excellent"], "other_reward": 0,
                         "total_reward": player["total"], "version": version})
    other_documents = {}
    for identifier in dict.fromkeys(selection["other_reward_ids"]):
        record = _other_reward_record(identifier, login, other_documents)
        if record["payout_date"] not in dates:
            raise HTTPException(422, "其他奖励的日期不在选择范围")
        claims.append("other:" + identifier)
        rows.append({"row_id": "other-" + identifier, "source_kind": "other", "source_key": "other:" + identifier,
                     "reward_event_key": "other:" + identifier,
                     "sheet": record["identity"]["group_name"], "source_id": record["source_id"], "row_number": 1,
                     "date": record["payout_date"], "task": "其他奖励：" + record["reason"], "player_id": record["player_id"],
                     "previous_identity": record["identity"], "normal_reward": 0, "excellent_reward": 0,
                     "other_reward": record["amount"], "total_reward": record["amount"], "other_record": record})
    for identifier in dict.fromkeys(selection["imported_session_ids"]):
        session = require_record(get_reward_session(identifier), login, write=True)
        if not import_is_ready(session):
            raise HTTPException(409, "请先完成导入表格的字段映射和奖励检查；未通过检查的上传不能用于奖励批次")
        # Re-parse all selected dates regardless of stale spreadsheet status/ori.
        available_dates = set(session["analysis_request"]["reward_dates"])
        imported_dates = [day for day in dates if day in available_dates]
        if not imported_dates:
            raise HTTPException(422, "选定导入文件没有本次选择日期的记录")
        imported_request = RewardAnalyzeRequest(**{**session["analysis_request"], "reward_dates": imported_dates})
        analysis = analyze_reward_session(identifier, imported_request, latest_roster=True, preview_only=True)
        if analysis["invalid_rows"]:
            raise HTTPException(409, {"message": "导入文件仍有异常，请修正后重新上传", "issues": analysis["invalid_rows"]})
        content_hash = tasks.fingerprint(session["content"].hex())
        for imported in analysis["eligible_rows"]:
            key = "import:" + tasks.fingerprint([content_hash, imported["sheet"], imported["row_number"]])
            claims.append(key)
            row_id = "import:" + tasks.fingerprint([identifier, imported["sheet"], imported["row_number"]])
            rows.append({**deepcopy(imported), "row_id": row_id, "source_kind": "import", "source_key": key,
                         "source_id": "", "import_id": identifier, "previous_account": imported["account"],
                         "source_filename": session["filename"], "import_sheet": imported["sheet"]})
    if not rows:
        raise HTTPException(422, "请明确选择至少一项有记录的奖励来源")
    ledger = _ledger()
    already = [key for key in claims if key in ledger["claims"]]
    if already:
        raise HTTPException(409, "选定来源已纳入历史批次；后续版本不能重新全额生成，请查看历史批次及版本差异")
    return rows, versions, sorted(set(claims))


def _reconcile(rows, snapshot, identity_choices):
    # Do not turn rewards from retired groups into missing players that could
    # be silently skipped and claimed.
    available = {s["id"] for s in snapshot["sources"]}
    if any(r.get("source_kind") == "other" and r.get("source_id")
           and r["source_id"] not in available for r in rows):
        raise HTTPException(409, "所选其他奖励来自另一份名单，请在玩家管理核对群组和玩家编号，确认未发放后按平台群组重新登记，再选择新记录预览")
    by_player = PlayerIdentityIndex((entry["player_id"], entry) for entry in snapshot["entries"])
    source_ids_by_name = defaultdict(set)
    for source in snapshot["sources"]:
        source_ids_by_name[source["id"].casefold()].add(source["id"])
        if source.get("name"):
            source_ids_by_name[source["name"].strip().casefold()].add(source["id"])
    for entry in snapshot["entries"]:
        source_ids_by_name[entry["group_name"].strip().casefold()].add(entry["source_id"])
    eligible, excluded, issues, changes = [], [], [], []
    for original in rows:
        row = deepcopy(original)
        if row.get("reward_excluded"):
            row["exclusion_reason"] = "任务中已手动排除该玩家奖励"
            excluded.append(row)
            continue
        source_id = row.get("source_id")
        import_group = row.get("group", "") if row.get("source_kind") == "import" else ""
        group_issue = ""
        if import_group:
            group_ids = source_ids_by_name[import_group.strip().casefold()]
            if len(group_ids) == 1:
                source_id = next(iter(group_ids))
            else:
                group_issue = f"导入所属群组“{import_group}”未唯一匹配平台群组，请核对表格群组名称后重新导入"
        candidates = []
        if not group_issue:
            accept_source = (lambda entry: entry["source_id"] == source_id) if source_id else None
            candidates = by_player.matches(row["player_id"], accept=accept_source)
        # Retired memberships cannot compete with an active identity. Unknown states
        # remain candidates so that missing configuration never silently pays a player.
        current_candidates = [entry for entry in candidates if entry.get("eligible") is not False]
        if candidates and not current_candidates:
            row.update(exclusion_reason="最新名单中的匹配身份均不在群内", matching_identities=candidates)
            excluded.append(row)
            continue
        candidates = current_candidates
        selected = identity_choices.get(row["row_id"])
        invalid = next((entry for entry in candidates if entry.get("identity_error") or entry.get("eligible") is None), None)
        candidate_sources = {entry["source_id"] for entry in candidates}
        can_choose = not invalid and len(candidate_sources) == len(candidates) and len(candidates) > 1
        chosen = [entry for entry in candidates if entry["key"] == selected] if selected and can_choose else candidates
        message = group_issue
        if invalid:
            message = invalid.get("identity_error") or invalid.get("status_error") or "群内状态未知"
        elif not candidates:
            message = group_issue or "最新名单中无此身份"
        elif len(chosen) != 1:
            message = "同一玩家在多个群组同时在群，请选择保留身份" if can_choose else "同一群内存在重复身份，请修正名单"
        else:
            identity = chosen[0]
            try:
                uid, zoneid, ori = _parse_account(identity["ori"])
            except ValueError as exc:
                message = str(exc)
                can_choose = False
        if message:
            if not can_choose and selected == SKIP_IDENTITY_CHOICE:
                row["exclusion_reason"] = f"人工确认不发放（{message}）"
                excluded.append(row)
            else:
                issues.append({"row_id": row["row_id"], "player_id": row["player_id"], "task": row["task"],
                               "message": message, "can_choose": can_choose,
                               "candidates": candidates, "selected_key": selected or ""})
            continue
        row.update(identity=identity, account=ori, uid=uid, zoneid=zoneid, sheet=identity["group_name"])
        before = row.get("previous_identity") or {"ori": row.get("previous_account", ""), "status": row.get("previous_status", "")}
        def comparable_status(value):
            if value in ("群内人员", "群内成员", "在群"):
                return "in_group"
            if value in ("已退群", "退群", "不在群内", "已离群"):
                return "out_of_group"
            return value
        changed_fields = []
        if before.get("ori") and before["ori"] != ori:
            changed_fields.append("account")
        if before.get("status") and comparable_status(before["status"]) != comparable_status(identity["status"]):
            changed_fields.append("status")
        if changed_fields:
            changes.append({"row_id": row["row_id"], "player_id": row["player_id"], "before": before, "after": identity,
                            "fields": changed_fields, "task": row["task"], "date": row["date"], "source_kind": row["source_kind"],
                            "filename": row.get("source_filename", ""), "sheet": row.get("import_sheet", original["sheet"]),
                            "row_number": row["row_number"]})
        if not identity["eligible"] or row["total_reward"] == 0:
            row["exclusion_reason"] = "当前不在群内" if not identity["eligible"] else "计算金额为 0"
            excluded.append(row)
        else:
            eligible.append(row)
    return eligible, excluded, issues, changes


def _resolved(preview):
    rows, excluded, issues, changes = _reconcile(preview["source_rows"], preview["roster_snapshot"], preview.get("identity_choices", {}))
    conflicts, conflict_ids = _build_conflicts(rows)
    selections = preview.get("selections", {})
    selected_rows = [row for row in rows if row["row_id"] not in conflict_ids]
    unresolved = []
    for conflict in conflicts:
        identifier = conflict["conflict_id"]
        if identifier not in selections:
            unresolved.append(identifier)
            continue
        valid_rows = {row["row_id"]: row for row in conflict["rows"]}
        chosen = selections[identifier]
        chosen_set = set(chosen)
        if len(chosen) != len(chosen_set) or not chosen_set <= valid_rows.keys():
            raise HTTPException(422, "冲突处理包含无效来源，请重新核对")
        retained = [valid_rows[key] for key in chosen]
        keys = [(row["date"], row.get("reward_event_key") or row["task"]) for row in retained]
        if len(keys) != len(set(keys)):
            raise HTTPException(422, "同一账号的同日同一任务只能保留一笔；合法重复反馈已在任务内汇总")
        excluded.extend({**row, "exclusion_reason": "冲突核对后未选为保留来源"}
                        for row_id, row in valid_rows.items() if row_id not in chosen_set)
        selected_rows.extend(retained)
    source_keys = [row["source_key"] for row in selected_rows if row["source_kind"] == "import"]
    if len(source_keys) != len(set(source_keys)):
        raise HTTPException(422, "相同 Excel 原始记录被重复保留，请只保留一笔来源")
    result = _build_result({"reward_dates": preview["selection"]["dates"], "selected_sheets": sorted({row["sheet"] for row in rows})}, selected_rows)
    return {"eligible_rows": rows, "excluded_rows": excluded, "identity_issues": issues, "roster_changes": changes,
            "conflicts": conflicts, "unresolved_conflicts": unresolved, "selected_rows": selected_rows,
            "result": result, "ready": not issues and not unresolved and bool(selected_rows)}


def preview_view(preview):
    result = deepcopy(preview)
    result.update(_resolved(preview))
    result["roster_snapshot"].pop("entries", None)
    return result


async def create_preview(selection, login):
    require_permission(login, "reward", write=True)
    payload = selection.model_dump(mode="json")
    rows, versions, claims = _collect_sources(payload, login)
    snapshot = await read_roster_snapshot(login)
    preview = {"id": uuid.uuid4().hex, "revision": 1, "created_at": tasks.now(), **owner_identity(login),
               "selection": payload, "source_rows": rows, "task_versions": versions, "source_claims": claims,
               "roster_snapshot": snapshot, "identity_choices": {}, "selections": {}}
    view = preview_view(preview)
    store.create("previews", preview["id"], preview)
    return view


def resolve_preview(identifier, request, login):
    require_permission(login, "reward", write=True)
    require_record(store.read("previews", identifier), login, write=True)
    def update(preview):
        require_record(preview, login, write=True)
        if preview["revision"] != request.expected_revision:
            raise HTTPException(409, "预览已更新，请重新核对")
        if not set(request.identity_choices) <= {row["row_id"] for row in preview["source_rows"]}:
            raise HTTPException(422, "身份选择包含未知来源")
        preview.update(identity_choices=request.identity_choices, selections=request.selections)
        preview["revision"] += 1
        return preview_view(preview)
    return store.mutate("previews", identifier, update)


def get_preview(identifier, login):
    require_permission(login, "reward")
    return preview_view(require_record(store.read("previews", identifier), login))


async def generate_batch(identifier, request, login):
    require_permission(login, "reward", write=True)
    owner = owner_identity(login)
    idempotency = tasks.fingerprint([owner["owner_key"], request.idempotency_key])
    ledger = _ledger()
    previous = ledger["idempotency"].get(idempotency)
    if previous:
        batch = require_record(ledger["batches"][previous], login, write=True)
        if batch["preview_id"] != identifier:
            raise HTTPException(409, "此生成标识已用于另一份预览")
        return _replay_batch(batch, login, ledger["batches"])
    _require_fresh_preview(ledger, identifier)
    preview = require_record(store.read("previews", identifier), login, write=True)
    if preview["revision"] != request.expected_revision:
        raise HTTPException(409, "预览版本已变化，请重新核对")
    # Never replace a valid preview on failure. A new successful read is always required.
    snapshot = await read_roster_snapshot(login)
    if snapshot["fingerprint"] != preview["roster_snapshot"]["fingerprint"]:
        before = _resolved(preview)
        def refresh(current):
            if current["revision"] != request.expected_revision:
                raise HTTPException(409, "预览已被更新，请刷新")
            current["roster_snapshot"] = snapshot
            current["selections"] = {}
            current["identity_choices"] = {}
            current["revision"] += 1
            after = _resolved(current)
            current["generation_difference"] = {"before_total": before["result"]["total_diamonds"], "after_total": after["result"]["total_diamonds"],
                                                "before_accounts": before["result"]["accounts"], "after_accounts": after["result"]["accounts"]}
            return preview_view(current)
        updated = store.mutate("previews", identifier, refresh)
        raise HTTPException(409, {"message": "名单在预览后发生变化，已展示新旧差异；请核对并重新处理必要冲突后生成", "preview": updated})
    def commit(ledger):
        repeated = ledger["idempotency"].get(idempotency)
        if repeated:
            existing = ledger["batches"][repeated]
            if existing["preview_id"] != identifier:
                raise HTTPException(409, "此生成标识已用于另一份预览")
            return _replay_batch(existing, login, ledger["batches"])
        _require_fresh_preview(ledger, identifier)
        current = require_record(store.read("previews", identifier), login, write=True)
        if current["revision"] != request.expected_revision:
            raise HTTPException(409, "预览已更新，请重新核对")
        # Configuration and all selected task versions are rechecked while holding the commit lock.
        revisions = current_revisions(login)
        if revisions != {s["id"]: s["revision"] for s in snapshot["sources"]}:
            raise HTTPException(409, "平台名单刚刚变化，请重新预览")
        for import_id in current["selection"]["imported_session_ids"]:
            imported = store.read("imports", import_id)
            if not imported or imported.get("deleted_at"):
                raise HTTPException(409, "此预览使用的表格导入已删除，请重新选择来源")
        for task_id, version in current["selection"]["task_versions"].items():
            task = tasks.load_task(task_id, login, write=True, feature="reward")
            if task["version"] != version or not tasks.reward_ready(task):
                raise HTTPException(409, "任务设置或标注结果已变化，请重新预览当前版本")
        resolved = _resolved({**current, "roster_snapshot": snapshot})
        if not resolved["ready"]:
            raise HTTPException(409, "仍有身份、群内状态或奖励冲突待处理，或本次没有可发放奖励")
        claim_keys = list(current["source_claims"])
        for row in resolved["selected_rows"]:
            if row["source_kind"] != "other":
                claim_keys.append("business:" + tasks.fingerprint([row["date"], row["task"], row["account"]]))
                claim_keys.append("player_business:" + tasks.fingerprint([row["date"], row["task"], row["player_id"]]))
        if any(key in ledger["claims"] for key in claim_keys):
            raise HTTPException(409, "来源或同日同任务账号奖励已进入历史批次，不能再次计入；请查看批次及版本差异")
        batch_id = uuid.uuid4().hex
        created_at = tasks.now()
        prefix = _batch_date_prefix(created_at)
        sequence = 1 + sum(_batch_date_prefix(item.get("created_at")) == prefix for item in ledger["batches"].values())
        batch = {"id": batch_id, "name": f"{prefix}-{sequence}批", "status": "pending", "revision": 1,
                 "preview_id": identifier, "preview_revision": current["revision"], "created_at": created_at, **owner,
                 "dates": current["selection"]["dates"], "selection": current["selection"], "task_versions": current["task_versions"],
                 "source_rows": current["source_rows"], "roster_snapshot": snapshot, "selections": current["selections"],
                 "identity_choices": current["identity_choices"], "selected_rows": resolved["selected_rows"],
                 "excluded_rows": resolved["excluded_rows"], "claims": sorted(set(claim_keys)), **resolved["result"]}
        ledger["batches"][batch_id] = batch
        ledger["idempotency"][idempotency] = batch_id
        for key in claim_keys:
            ledger["claims"][key] = batch_id
        return batch
    return _batch_view(store.mutate("ledger", "payouts", commit, default={"batches": {}, "claims": {}, "idempotency": {}}), login)


def _change_batch_status(identifier, request, login, target):
    require_permission(login, "reward", write=True)
    if not request.confirmed:
        raise HTTPException(422, "请先确认本次批次操作")
    operator = owner_identity(login)
    def update(ledger):
        batch = require_record(ledger["batches"].get(identifier), login, write=True)
        status = batch.get("status", "pending")
        if status == target:
            return batch  # Retrying a successful action must not create another event/backup.
        if status != "pending":
            raise HTTPException(409, "批次已发放或已作废，不能执行此操作，请刷新批次")
        if batch.get("revision", 1) != request.expected_revision:
            raise HTTPException(409, "批次状态已变化，请刷新后重新核对")
        if target == "voided":
            for key in batch["claims"]:
                if ledger["claims"].get(key) == identifier:
                    del ledger["claims"][key]
        at = tasks.now()
        batch.update(status=target, revision=batch.get("revision", 1) + 1)
        field = "paid" if target == "paid" else "voided"
        batch.update({field + "_at": at, field + "_by": operator["owner_name"]})
        batch.setdefault("events", []).append({"action": target, "at": at,
                                               "operator_name": operator["owner_name"], "operator_key": operator["owner_key"]})
        return batch
    try:
        batches = _ledger()["batches"]
        require_record(batches.get(identifier), login, write=True)
        result = store.mutate_with_backup("ledger", "payouts", update)
    except OSError:
        raise HTTPException(503, "批次备份或保存失败，未确认操作成功，请刷新核对后重试") from None
    fallback = _default_batch_names(batches.values()).get(identifier) if not result.get("name") else None
    return _batch_view(result, login, fallback)


def void_batch(identifier, request, login):
    return _change_batch_status(identifier, request, login, "voided")


def confirm_paid(identifier, request, login):
    return _change_batch_status(identifier, request, login, "paid")


def rename_batch(identifier, request, login):
    require_permission(login, "reward", write=True)
    name = request.name.strip()
    if not name:
        raise HTTPException(422, "批次名称不能为空")
    if len(name) > 100:
        raise HTTPException(422, "批次名称不能超过 100 个字符")
    operator = owner_identity(login)

    def update(ledger):
        batch = require_record(ledger["batches"].get(identifier), login, write=True)
        if batch.get("status") == "voided":
            raise HTTPException(409, "已作废批次不能修改名称")
        revision = batch.get("revision", 1)
        if revision != request.expected_revision:
            raise HTTPException(409, "批次状态已变化，请刷新后重新核对")
        at = tasks.now()
        batch.update(name=name, revision=revision + 1, renamed_at=at, renamed_by=operator["owner_name"])
        batch.setdefault("events", []).append({"action": "rename", "at": at,
                                               "operator_name": operator["owner_name"], "operator_key": operator["owner_key"]})
        return batch

    try:
        require_record(_ledger()["batches"].get(identifier), login, write=True)
        result = store.mutate_with_backup("ledger", "payouts", update)
    except OSError:
        raise HTTPException(503, "批次名称备份或保存失败，请刷新核对后重试") from None
    return _batch_view(result, login)


def get_batch(identifier, login):
    require_permission(login, "reward")
    batches = _ledger()["batches"]
    saved = require_record(batches.get(identifier), login)
    fallback = _default_batch_names(batches.values()).get(identifier) if not saved.get("name") else None
    batch = _batch_view(saved, login, fallback)
    differences = []
    for task_id, frozen in batch["task_versions"].items():
        current = store.read("tasks", task_id)
        if not current or current.get("deleted_at") or not can_read(current, login) or current["version"] == frozen["version"]:
            continue
        players = aggregate_players(current)
        old_rows = [row for row in batch["source_rows"] if row.get("task_id") == task_id]
        old_total = sum(row["total_reward"] for row in old_rows)
        complete = all(player["complete"] for player in players) and bool(players)
        new_total = sum(player["total"] for player in players) if complete else None
        differences.append({"task_name": frozen["rules"]["name"], "old_version": frozen["version"],
                            "current_version": current["version"], "old_total": old_total, "current_total": new_total,
                            "old_player_count": len(old_rows), "current_player_count": len(players),
                            "rule_changes": {key: {"before": value, "after": current["rules"].get(key)}
                                             for key, value in frozen["rules"].items() if value != current["rules"].get(key)}})
    # Derived comparison is returned for inspection; never written into the immutable batch.
    batch["current_source_differences"] = differences
    return batch


def download_batch(identifier, login):
    batch = get_batch(identifier, login)
    if batch["status"] == "voided":
        raise HTTPException(409, "此批次已作废，不能下载发奖 TXT；请使用重新生成的有效批次")
    return batch["txt_preview"].encode("utf-8"), f"奖励发放-{batch['dates'][0]}-{identifier[:8]}.txt"
