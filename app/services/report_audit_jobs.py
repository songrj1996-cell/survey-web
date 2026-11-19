"""Durable versioned coordinator. Browsers observe; task snapshots own execution."""
import asyncio
from contextlib import asynccontextmanager, suppress
from copy import deepcopy
from datetime import datetime
import json
import time
import uuid

from fastapi import HTTPException
from app.core import config
from app.core.llm_context import bind_llm_api_key, bind_llm_attempt_observer
from app.core.runtime_logging import runtime_log, bind_runtime_operator, reset_runtime_operator
from app.schemas.report_audit import TARGET_PROTOCOL, TARGET_PROTOCOL_V13, TARGET_PROTOCOLS
from app.integrations.llm_client import collect_chat_completion
from app.services.feature_access import require_permission, require_record
from app.services.llm_credentials import require_background_llm_api_key
from app.services.llm_usage import sync_report_audit_usage
from app.services.report_postwrite_inputs import (fingerprint, validate_frozen, check_comparisons,
    frozen_target_protocol, target_rule_descriptor, target_protocol_options)
from app.services.report_postwrite_audit import parse_json
from app.services.report_audit_registration import (
    fragments, registration_payload, validate_registration, supplement_request, apply_supplement,
    REGISTRATION_FORMAT, SUPPLEMENT_FORMAT, REGISTRATION_CONTRACT, can_split_meaning,
    preserve_disclosed_scope, registration_sources, STATISTICS_METADATA_REF, decode_registration_sources, decode_registration_context,
    decode_registration_reuse, registration_context_requests,
    uses_item_acceptance, registration_manifest, registration_position, validate_registration_items, classification_rule, mention_fields,
)
from app.services.report_audit_packing import (
    route_for, validate_route_compatibility, request_messages, measure, admit_item, pack_tasks, validate_snapshot, CapacityBlocked,
    stage_contract, respondent_range_text, bounded_scope_material, linked_quantity_registration,
    registration_request, registration_request_payload, C_MATERIAL_DELIVERY_POLICY, call_seconds_for,
)
from app.services.report_audit_results import bind_results, aggregate_scope, range_rule, range_acceptance_gate
from app.services.report_audit_usage import now, record_event, summary, elapsed_between
from app.storage.report_audit_jobs import JobStore

_SLOTS_ID = "0" * 32
_LIVE = {}
_EXECUTIONS = {}
_PERSONAL_USAGE_SYNC = {}
ACTIVE = {"queued", "running", "waiting_retry", "registration_pending"}
TERMINAL_TASKS = {"completed", "unverifiable"}
_NOT_DISPATCHED = object()


class AuditDispatchPaused(Exception):
    """No HTTP attempt was admitted; not an execution failure or timeout."""


def _audit_paused():
    from app.services.report_audit_control import pause_state
    return pause_state()["paused"]


class StorageFailure(OSError):
    pass


class IncompleteAuditResponse(RuntimeError):
    """A JSON body cannot prove that the model transport completed normally."""


def _transport_completion(job, logical_id, route):
    rows = [row for row in job["ledger"] if row.get("logical_id") == logical_id]
    expected = {"messages": "end_turn", "chat": "stop", "responses": "completed"}.get(route.get("protocol"))
    if (not expected or len(rows) != 1 or rows[0].get("status") != "completed"
            or rows[0].get("protocol") != route["protocol"] or rows[0].get("finish_reason") != expected):
        return None
    row = rows[0]
    return {"verified": True, "protocol": row["protocol"], "finish_reason": row["finish_reason"],
            "attempt_id": row["attempt_id"], "usage_complete": bool(row.get("usage_complete"))}


def _reject_cached_transport(identifier, token, call, *, store):
    def reject(job):
        saved = next(row for row in job["calls"] if row["logical_id"] == call["logical_id"])
        saved.update(state="failed", transport_status="incomplete", error_category="response_incomplete")
        if "response" in saved:
            saved["unaccepted_response"] = saved.pop("response")
        reason = "已保存响应缺少正常结束证明，原稿保留且未用于登记或核验；未重发模型请求，请处理服务故障后继续"
        _fail_parent(job, call["collection"], call["parent_ids"], reason, retryable=False)
        _event(job, reason, stage=call["phase"], status="warning")
    _mutate(store, identifier, reject, token=token)


class FrozenRegistrationConflict(ValueError):
    """A C candidate differs from fields already fixed at first handoff."""
    def __init__(self, item_id, fields, reason):
        super().__init__(reason)
        self.item_id = item_id
        self.fields = list(fields)


def _require_binding(job, login, *, write=False):
    from app.services.report_history import require_target_audit_binding
    return require_target_audit_binding(job, login, write=write)


def _preflight_reason(status):
    if status in {401, 403}:
        return "当前账号已无核验操作权限，请检查授权后继续"
    if status == 404:
        return "核验所属报告或版本已不存在或无权访问，已停止新增请求"
    if status == 409:
        return "核验与当前保存版本不匹配，原固定记录已保留"
    if status == 428:
        return "当前模型凭证不可用，请检查个人模型配置后继续"
    return "核验请求的前置条件尚未满足，请查看运行记录"


def _timestamp():
    return time.time()


def _execution(store, identifier):
    current = _EXECUTIONS.get((str(store.root.resolve()), identifier))
    return current if current and not current["task"].done() else None


def _sync_personal_usage(store, identifier, *, job=None):
    """Retry local accounting independently; never turn this into model retry."""
    try:
        job = job if job is not None else store.read(identifier)
        if not job or job.get("personal_usage_tracking") != "job-ledger-v1":
            return
        key = (str(store.root.resolve()), identifier)
        cached = _PERSONAL_USAGE_SYNC.get(key, {})
        if cached.get("revision", -1) >= job["revision"] or time.monotonic() < cached.get("retry_at", 0):
            return
        sync_report_audit_usage(job)
    except Exception as exc:
        if job is None:
            return  # The owning job/store failure is handled by the normal coordinator.
        key = (str(store.root.resolve()), identifier)
        cached = _PERSONAL_USAGE_SYNC.get(key, {})
        current = time.monotonic()
        log_at = cached.get("log_at", 0)
        if current >= log_at:
            operator = bind_runtime_operator(job.get("owner_name") or "后台任务")
            try:
                runtime_log("用量记录", "error", "后台核验个人用量尚未同步；任务账本保留，将只重试本地记账，不重新调用模型",
                            run_id=identifier, error_type=type(exc).__name__)
            finally:
                reset_runtime_operator(operator)
            log_at = current + 60
        _PERSONAL_USAGE_SYNC[key] = {"revision": cached.get("revision", -1), "retry_at": current + 30, "log_at": log_at}
    else:
        _PERSONAL_USAGE_SYNC[key] = {"revision": job["revision"]}


def _resume_must_wait(store, job):
    return bool(_execution(store, job["id"]) or (
        job.get("lease", {}).get("expires_at", 0) > _timestamp()
        and any(call["state"] == "dispatching" for call in job["calls"])))


def _protocol_options(job):
    # Legacy helper contexts may omit the formerly global v1.2 value. Stored
    # records still require an explicit supported protocol in _guard below.
    return target_protocol_options(job.get("protocol", TARGET_PROTOCOL), job.get("protocol_contract"))


def _guard(job):
    options = _protocol_options(job)
    if job.get("protocol") not in TARGET_PROTOCOLS or fingerprint(job["body"]) != job["body_hash"]:
        raise ValueError("固定正文或目标协议不匹配")
    validate_frozen(job["frozen"])
    if job["frozen"].get("writer_target_protocol", TARGET_PROTOCOL) != job["protocol"]:
        raise ValueError("固定来源不能跨协议挂载")
    # The complete source/table validation above is already sufficient. Do not
    # hash and deep-copy the large packet again on every checkpoint mutation.
    if options and target_rule_descriptor(job["frozen"].get("target_protocol_contract")) != job["protocol_contract"]:
        raise ValueError("目标任务与冻结协议契约不匹配")
    if range_rule(job.get("protocol_contract")):
        features = job.get("audit_features")
        if not isinstance(features, dict) or set(features) != {"range_enabled"} or type(features["range_enabled"]) is not bool:
            raise ValueError("范围功能冻结记录缺失或无效")
    audit_revision = None
    if job.get("locator", {}).get("audit_revision_id"):
        from app.services.report_audit_revisions import revision_for_job
        audit_revision = revision_for_job(job)
        if (audit_revision["owner_key"] != job["owner_key"] or audit_revision["source_job_id"] == job["id"]
                or audit_revision["history_id"] != job["locator"]["history_id"] or audit_revision["version"] != job["locator"]["version"]):
            raise ValueError("修订任务身份与原版本不一致")
        if job.get("audit_revision_initialized") and audit_revision["registration_mode"] == "supplement_fields":
            from app.services.report_audit_revisions import revision_registration_rows, validate_revision_item
            for parent in job["registrations"].values():
                if parent.get("revision_templates") != revision_registration_rows(audit_revision, parent["owner_ids"]):
                    raise ValueError("修订只补字段的原条目模板已变化")
            for item in job["items"].values():
                candidate = deepcopy(item)
                candidate["source_records"] = [row for row in item.get("source_records", []) if row.get("provenance") != "a_posthoc_supplement"]
                validate_revision_item(audit_revision, candidate)
                for change in audit_revision["changes"]:
                    if change["source_item_id"] != item.get("revision_source_item_id"):
                        continue
                    matches = [row for row in job.get("audit_revision_changes", [])
                               if row["source_item_id"] == change["source_item_id"] and row["field"] == change["field"]]
                    if len(matches) != 1 or matches[0]["new_value"] != item.get(change["field"]):
                        raise ValueError("已接受的补字段登记缺对应实际差异记录")
    if uses_item_acceptance(job.get("protocol_contract")):
        manifest = job.get("registration_manifest")
        if not isinstance(manifest, dict) or fingerprint(manifest) != job.get("registration_manifest_hash") or manifest["body_hash"] != job["body_hash"]:
            raise ValueError("固定正文块清单缺失或已变化")
        blocks = {b["id"]: b for b in manifest["blocks"]}
        for key, entry in job.get("registration_item_budgets", {}).items():
            position = registration_position(job["body"], blocks[entry["block_id"]], entry["start"], entry["end"], entry["registration_type"])
            if key != position["key"] or any(entry.get(k) != v for k, v in position.items()):
                raise ValueError("纠正键与固定正文位置不一致")
            if entry["total_attempts"] != len(set(entry["attempt_ids"])) or len(entry["attempt_ids"]) != len(set(entry["attempt_ids"])):
                raise ValueError("逐条纠正计次与派发台账不一致")
        for parent in job["registrations"].values():
            for index, revision in enumerate(parent.get("revisions", []), 1):
                proof = parent.get("accepted_deliveries", {}).get(str(index), {})
                if proof.get("accepted_registration_hash") != fingerprint(revision):
                    raise ValueError("已接收逐条登记的交付证明已变化")
        for item in job["items"].values():
            identity_owners = item.get("registration_identity_owner_ids")
            if not isinstance(identity_owners, list) or item["id"] != fingerprint({"body": job["body_hash"], "owner_ids": identity_owners, "local_id": item["item_id"]})[:24]:
                raise ValueError("已接收条目的内部身份起点不一致")
    for task in job["tasks"].values():
        validate_snapshot(task)
        if range_rule(job.get("protocol_contract")):
            enabled = job["audit_features"]["range_enabled"]
            if (task["snapshot"].get("range_enabled") is not enabled
                    or (not enabled and task["snapshot"]["stage"] == "scope")):
                raise ValueError("子任务与冻结范围开关不一致")
        if audit_revision and task["snapshot"].get("audit_revision_id") != audit_revision["id"]:
            raise ValueError("修订子任务未绑定独立修订身份")
        if task["snapshot"].get("protocol") != job["protocol"] or task["snapshot"].get("protocol_contract") != job.get("protocol_contract"):
            raise ValueError("固定子任务不能跨协议挂载")
    for item in job["items"].values():
        saved_scope = item.get("scope_result")
        if saved_scope and saved_scope.get("task_snapshot_hashes"):
            scope = [job["tasks"][key] for key in item.get("frozen_task_ids", []) if job["tasks"][key]["snapshot"]["stage"] == "scope"]
            if (saved_scope["task_snapshot_hashes"] != {task["id"]: task["snapshot_hash"] for task in scope}
                    or any(task["snapshot"].get("stage_contract_hash") != saved_scope.get("stage_contract_hash") for task in scope)):
                raise ValueError("范围汇总与固定分片或规则不一致")
        for local in item.get("local_results", []):
            result = local.get("result") or {}
            if "input_snapshot" in result and fingerprint(result["input_snapshot"]) != result.get("input_hash"):
                raise ValueError("Python前置计算的固定输入不一致")


def _mutate(store, identifier, callback, *, token=None, expected_revision=None, allow_capability_bootstrap=False):
    def guarded(job):
        _guard(job)
        if token is not None:
            lease = job.get("lease", {})
            if lease.get("token") != token:
                raise ValueError("执行租约已失效，拒绝迟到结果")
            if lease.get("expires_at", 0) <= _timestamp():
                execution = _execution(store, identifier)
                if not execution or execution["token"] != token:
                    raise ValueError("执行租约已失效，拒绝迟到结果")
                # In this process the owner is still draining actual requests.
                # claim/resume cannot replace it; a different stored token is
                # always fenced. Recover the same lease after a storage outage.
                lease["expires_at"] = _timestamp() + config.REPORT_AUDIT_LEASE_SECONDS
        before = {key: (task["snapshot_hash"], deepcopy(task["snapshot"])) for key, task in job["tasks"].items()}
        item_fields = ("original", "locations", "target", "importance", "source_records", "required_source_refs", "verification_notes", "comparison_targets", "platform_bounded_scope_material")
        if job.get("locator", {}).get("audit_revision_id"):
            item_fields += ("revision_source_item_id",)
        if uses_item_acceptance(job.get("protocol_contract")):
            item_fields += ("registration_identity_owner_ids",)
        if classification_rule(job.get("protocol_contract")):
            item_fields += ("numeric_mentions", "quantifier_mentions", "classification_only", "classification_sentence", "category_label", "population_id")
        if classification_rule(job.get("protocol_contract"), "identity_registration"):
            item_fields += ("identity_mentions", "identity_mismatches", "source_identity_issues")
        if classification_rule(job.get("protocol_contract"), "ranking_registration"):
            item_fields += ("ranking_mentions",)
        frozen_items = {key: {field: deepcopy(item.get(field)) for field in item_fields + (() if item.get("pending_scope") else ("quantity",))}
                        for key, item in job["items"].items() if item.get("frozen_at")}
        completed_scope = {key: deepcopy(item["scope_result"]) for key, item in job["items"].items()
                           if item.get("scope_result", {}).get("complete")}
        prior_deliveries = {key: {field: deepcopy(item.get(field, [])) for field in ("local_results", "frozen_task_ids")}
                            for key, item in job["items"].items() if item.get("frozen_at")}
        pending_scopes = {key for key, item in job["items"].items() if item.get("frozen_at") and item.get("pending_scope")}
        fixed_keys = ("protocol", "body", "body_hash", "frozen", "prompts", "locator", "routes")
        if "protocol_contract" in job:
            fixed_keys += ("protocol_contract",)
        if "audit_features" in job:
            fixed_keys += ("audit_features",)
        if "stage_contracts" in job:
            fixed_keys += ("stage_contracts",)
        if "comparison_validation" in job:
            fixed_keys += ("comparison_validation",)
        if "registration_manifest" in job:
            fixed_keys += ("registration_manifest", "registration_manifest_hash")
        if job.get("audit_revision_initialized"):
            fixed_keys += ("audit_revision_initialized",)
        if allow_capability_bootstrap and not job["calls"] and not job["tasks"]:
            fixed_keys = tuple(key for key in fixed_keys if key != "routes")
        immutable = {key: deepcopy(job[key]) for key in fixed_keys}
        lifetime_attempts = {key: list(row["attempt_ids"]) for key, row in job.get("registration_item_budgets", {}).items()}
        prior_revision_changes = deepcopy(job.get("audit_revision_changes", []))
        accepted_prefixes = {key: (deepcopy(parent["revisions"]), deepcopy(parent.get("accepted_deliveries", {})))
                             for key, parent in job["registrations"].items()} if uses_item_acceptance(job.get("protocol_contract")) else {}
        delivery_policies = {key: ("material_delivery_policy" in parent, parent.get("material_delivery_policy"))
                             for key, parent in job["registrations"].items()}
        result = callback(job)
        if job.get("audit_revision_changes", [])[:len(prior_revision_changes)] != prior_revision_changes:
            raise ValueError("修订已保存的实际字段差异不得替换或删除")
        if any(job.get("registration_item_budgets", {}).get(key, {}).get("attempt_ids", [])[:len(attempts)] != attempts
               for key, attempts in lifetime_attempts.items()):
            raise ValueError("固定位置的终身纠正计次不得清零或删除")
        for key, (revisions, proofs) in accepted_prefixes.items():
            parent = job["registrations"].get(key, {})
            if parent.get("revisions", [])[:len(revisions)] != revisions or any(parent.get("accepted_deliveries", {}).get(k) != v for k, v in proofs.items()):
                raise ValueError("已接收登记及其逐条交付证明不得替换或删除")
        if any(key not in job["registrations"] or ("material_delivery_policy" in job["registrations"][key],
                job["registrations"][key].get("material_delivery_policy")) != policy
                for key, policy in delivery_policies.items()):
            raise ValueError("既有C父项材料交付规则不得修改，旧请求保持原样")
        if any(job[key] != value for key, value in immutable.items()):
            raise ValueError("固定正文、来源、规则、路由或归属不得修改")
        if any(key not in job["tasks"] or (job["tasks"][key]["snapshot_hash"], job["tasks"][key]["snapshot"]) != value
               for key, value in before.items()):
            raise ValueError("已冻结任务不得补改或删除")
        for key, snapshot in frozen_items.items():
            if key not in job["items"] or any(job["items"][key].get(field) != value for field, value in snapshot.items()):
                raise ValueError("已准入条目的原句、来源和Python结果不得补改")
            for field, previous in prior_deliveries[key].items():
                if job["items"][key].get(field, [])[:len(previous)] != previous:
                    raise ValueError("已交付子检查和Python结果不得替换或删除")
                if key not in pending_scopes and job["items"][key].get(field, []) != previous:
                    raise ValueError("已经齐备的固定条目不得追加替代检查")
            if key not in pending_scopes and job["items"][key].get("pending_scope"):
                raise ValueError("已固定条目不得重新打开材料登记")
        if any(job["items"].get(key, {}).get("scope_result") != result for key, result in completed_scope.items()):
            raise ValueError("已完成的固定范围汇总不得换规则重算")
        _guard(job)
        job["updated_at"] = now()
        return result
    return store.mutate(identifier, guarded, expected_revision=expected_revision)


def create_job(version, *, history_id, login, prompts, writer_state, store=None):
    store = store or JobStore()
    require_permission(login, "survey", write=True)
    body, frozen = version["report_md"], version["input_snapshot"]
    if not body.strip() or writer_state.get("draft") != body:
        raise ValueError("只有完整保存的固定正文才能登记")
    packet = validate_frozen(frozen)
    protocol = frozen_target_protocol(frozen)
    descriptor = target_rule_descriptor(frozen["target_protocol_contract"]) if protocol == TARGET_PROTOCOL_V13 else None
    options = target_protocol_options(protocol, descriptor)
    declared = (version.get("report_audit") or {}).get("protocol")
    if declared is not None and declared != protocol:
        raise ValueError("保存正文的协议与冻结输入不一致，不能自动升级")
    locator = {"history_id": history_id, "version": version["version"]}
    audit_revision = None
    if version.get("audit_revision_id"):
        from app.storage.report_audit_revisions import AuditRevisionStore
        audit_revision = AuditRevisionStore().read(version["audit_revision_id"])
        if (not audit_revision or audit_revision["history_id"] != history_id or audit_revision["version"] != version["version"]
                or audit_revision["source_body_hash"] != fingerprint(body) or audit_revision["target_frozen"] != frozen):
            raise ValueError("修订创建申请与固定版本不一致")
        locator["audit_revision_id"] = audit_revision["id"]
    audit_features = None
    if range_rule(descriptor):
        audit_features = deepcopy(audit_revision["target_features"]) if audit_revision else {
            "range_enabled": config.REPORT_AUDIT_RANGE_ENABLED}
        if type(audit_features.get("range_enabled")) is not bool:
            raise ValueError("范围开关必须为布尔值")
    if audit_revision:
        from app.services.report_audit_prompts import target_audit_prompts
        prompts = target_audit_prompts(descriptor, supplement_prompt=prompts["supplement"])
    # Reuse only within this creation. No persistent cache and no guard bypass.
    body_manifest = registration_manifest(body, protocol_contract=descriptor) if uses_item_acceptance(descriptor) else None
    identifier = fingerprint({"locator": locator, "body": fingerprint(body), "protocol": protocol})[:32]
    routes, capability_error = {}, ""
    for phase in ("registration", "supplement", "meaning", "scope"):
        try:
            routes[phase] = route_for(phase)
        except CapacityBlocked as exc:
            capability_error = str(exc)
    batches, current = [], []
    if not capability_error and audit_revision is None:
        blocks = fragments(body)
        limit = routes["registration"]["max_owner_fragments"]
        candidates = [[block["id"] for block in blocks[start:start + limit]] for start in range(0, len(blocks), limit)]
        # The usual complete parent fits as a whole. Avoid rebuilding the full
        # source pool once per paragraph merely to discover that same fact.
        try:
            for owner_ids in candidates:
                request = registration_request(body, owner_ids, packet, prompts["registration"], routes["registration"],
                                               delivery_policy=C_MATERIAL_DELIVERY_POLICY,
                                               **({"body_manifest": body_manifest} if uses_item_acceptance(descriptor) else {}), **options)
                measure(request["messages"], routes["registration"])
        except CapacityBlocked:
            pass  # Keep the original greedy capacity split for an oversized parent.
        else:
            batches = candidates
        for block in (() if batches else blocks):
            if len(current) >= routes["registration"]["max_owner_fragments"]:
                batches.append(current)
                current = []
            candidate = current + [block["id"]]
            try:
                request = registration_request(body, candidate, packet, prompts["registration"], routes["registration"],
                                               delivery_policy=C_MATERIAL_DELIVERY_POLICY,
                                               **({"body_manifest": body_manifest} if uses_item_acceptance(descriptor) else {}), **options)
                measure(request["messages"], routes["registration"])
                current = candidate
            except CapacityBlocked:
                if current:
                    batches.append(current)
                current = [block["id"]]
        if current:
            batches.append(current)
    elif audit_revision is not None:
        batches = [deepcopy(parent["owner_ids"]) for parent in audit_revision["source_job_snapshot"]["registrations"].values()]
    else:
        batches = [[block["id"]] for block in fragments(body)]
    registrations = {}
    for owner_ids in batches:
        key = fingerprint(owner_ids)[:24]
        registrations[key] = {"id": key, "owner_ids": owner_ids, "state": "queued", "cycle_attempts": 0,
                              "attempts": 0, "requested": {}, "previous": None, "revisions": [], "next_run_at": 0,
                              "material_delivery_policy": C_MATERIAL_DELIVERY_POLICY}
    ledger = []
    for call in writer_state.get("calls", []):
        for event in call.get("events", []):
            if event.get("call_id"):
                record_event(ledger, "writer", [identifier], event, logical_id=identifier + ":writer")
    from app.core.security import _owner_from_login
    owner = _owner_from_login(login)
    if not owner.get("owner_key") and not config.FEISHU_LOGIN_REQUIRED:
        owner = {"owner_key": "local:anonymous", "owner_name": "本地操作者"}
    if audit_revision and owner.get("owner_key") != audit_revision["owner_key"]:
        raise ValueError("修订不能更改原任务所有者或凭证身份")
    job = {"protocol": protocol, "record_type": "job", **owner, "locator": locator,
           "owner_login": {key: (login or {}).get(key, "") for key in ("open_id", "email", "name")},
           "body": body, "body_hash": fingerprint(body), "frozen": deepcopy(frozen), "prompts": deepcopy(prompts),
           "routes": routes, "state": "blocked" if capability_error else "revision_prepared" if audit_revision else "queued", "reason": capability_error,
           "created_at": now(), "body_readable_at": now(), "updated_at": now(), "cycle": 1,
           "registrations": registrations, "coverage": {}, "items": {}, "supplements": {}, "tasks": {},
           "ledger": ledger, "calls": [], "events": [], "lease": {}, "resume_keys": [], "stop_requested": False,
           "attempt_budgets": {}}
    if options:
        job["protocol_contract"] = descriptor
    if audit_features is not None:
        job["audit_features"] = audit_features
    if uses_item_acceptance(descriptor):
        manifest = body_manifest
        job.update(registration_manifest=manifest, registration_manifest_hash=fingerprint(manifest), registration_item_budgets={})
    job["stage_contracts"] = {phase: stage_contract(phase, **options) for phase in ("registration", "supplement", "meaning", "scope")}
    job["comparison_validation"] = check_comparisons(frozen, body)
    record, _ = store.create(identifier, job)
    return record


def claim_job(identifier, *, store=None, at=None):
    store, at = store or JobStore(), _timestamp() if at is None else at
    if _execution(store, identifier):
        return None
    token = uuid.uuid4().hex
    def claim(job):
        lease = job.get("lease") or {}
        if job["state"] not in ACTIVE or (lease.get("expires_at", 0) > at):
            return None
        if "comparison_validation" not in job:
            job["comparison_validation"] = check_comparisons(job["frozen"], job["body"])
        if lease.get("token"):
            for row in job["ledger"]:
                if row["status"] == "started":
                    row.update(status="unknown", usage_complete=False, reason="服务中断，结果或用量尚未确认")
            for collection in ("registrations", "supplements", "tasks"):
                for target in job[collection].values():
                    if target["state"] == "running" or (
                            target["state"] == "interrupted" and target.get("recoverable_interruption")):
                        target["state"] = "queued" if target["cycle_attempts"] < config.REPORT_AUDIT_MAX_ATTEMPTS else "interrupted"
                        target.pop("recoverable_interruption", None)
        job["lease"] = {"token": token, "epoch": lease.get("epoch", 0) + 1,
                        "expires_at": at + config.REPORT_AUDIT_LEASE_SECONDS}
        job["state"] = "running"
        if (job.get("owner_login") or {}).get("open_id") or (job.get("owner_login") or {}).get("email"):
            job["personal_usage_tracking"] = "job-ledger-v1"
        return token
    return _mutate(store, identifier, claim)[1]


def _event(job, message, *, stage, status="progress", **fields):
    row = {"at": now(), "stage": stage, "status": status, "message": message, **fields}
    job["events"].append(row)
    operator = bind_runtime_operator(job.get("owner_name") or "后台任务")
    try:
        runtime_log("报告核验", status if status in {"warning", "error", "success"} else "progress", message,
                    run_id=job["id"], stage=stage, **fields)
    finally:
        reset_runtime_operator(operator)


def _fail_parent(job, collection, parent_ids, reason, *, retryable, wait=0):
    for key in parent_ids:
        parent = job[collection][key]
        if parent["state"] in TERMINAL_TASKS:
            continue
        if collection == "registrations" and uses_item_acceptance(job.get("protocol_contract")):
            pending = _registration_targets(job, parent)
            can_retry = any(row["total_attempts"] < 3 for row in pending)
            parent.update(state="waiting_retry" if retryable and can_retry else "interrupted",
                          next_run_at=_timestamp() + wait, reason=reason)
            continue
        if retryable and parent["cycle_attempts"] < config.REPORT_AUDIT_MAX_ATTEMPTS:
            parent.update(state="waiting_retry", next_run_at=_timestamp() + wait)
        else:
            parent["state"] = "interrupted"
        parent["reason"] = reason


async def _platform_slot(store, job_id, token, *, call_seconds=None):
    slot_seconds = config.REPORT_AUDIT_CALL_SECONDS if call_seconds is None else call_seconds
    ticket = uuid.uuid4().hex
    store.create(_SLOTS_ID, {"record_type": "slots", "slots": {}, "waiting": [], "account_blocks": {}})
    def reserve(record):
        at = _timestamp()
        record["slots"] = {key: value for key, value in record["slots"].items() if value["expires_at"] > at}
        record["waiting"] = [row for row in record["waiting"] if row["expires_at"] > at]
        waiting = next((row for row in record["waiting"] if row["ticket"] == ticket), None)
        if waiting is None:
            record["waiting"].append({"ticket": ticket, "job_id": job_id, "expires_at": at + slot_seconds + config.REPORT_AUDIT_LEASE_SECONDS})
        else:
            # A live waiter keeps its FIFO position behind a longer C call.
            # A crashed waiter stops polling and still expires naturally.
            waiting["expires_at"] = at + slot_seconds + config.REPORT_AUDIT_LEASE_SECONDS
        if record["waiting"][0]["ticket"] == ticket and len(record["slots"]) < config.REPORT_AUDIT_GLOBAL_CONCURRENCY:
            record["waiting"].pop(0)
            record["slots"][ticket] = {"job_id": job_id, "token": token,
                "expires_at": at + slot_seconds + config.REPORT_AUDIT_LEASE_SECONDS}
            return True
        return False

    try:
        while True:
            if _audit_paused():
                raise AuditDispatchPaused()
            current = store.read(job_id)
            execution = _execution(store, job_id)
            if (current.get("stop_requested") or current.get("lease", {}).get("token") != token
                    or (execution and execution["halted"])):
                raise asyncio.CancelledError()
            if store.mutate(_SLOTS_ID, reserve)[1]:
                return ticket
            await asyncio.sleep(0.25)
    except BaseException:
        store.mutate(_SLOTS_ID, lambda record: record.update(waiting=[row for row in record["waiting"] if row["ticket"] != ticket]))
        raise


def _registration_targets(job, parent):
    owned = set(parent["owner_ids"])
    return [deepcopy(row) for row in job.get("registration_item_budgets", {}).values()
            if row["block_id"] in owned and row["state"] == "pending"]


def _reserve_registration_items(job, parent, logical_id):
    """Reserve before HTTP dispatch. Lifetime counts never depend on cycle."""
    budgets = job["registration_item_budgets"]
    if not parent.get("item_first_dispatch"):
        for position in job["registration_manifest"]["positions"]:
            if position["block_id"] in parent["owner_ids"] and not position.get("automatic"):
                budgets.setdefault(position["key"], {**deepcopy(position), "state": "pending", "total_attempts": 0, "attempt_ids": [], "reason": "尚未登记"})
    targets = _registration_targets(job, parent)
    eligible = [row for row in targets if row["total_attempts"] < 3]
    if not eligible:
        parent.update(state="interrupted", reason="这些固定位置的三次总额度已用尽，换编号、批次或重启不恢复")
        return None
    keys = [row["key"] for row in eligible]
    for key in keys:
        budgets[key]["total_attempts"] += 1
        budgets[key]["attempt_ids"].append(logical_id)
    parent["item_first_dispatch"] = True
    return keys


def _finish_registration_items(job, parent, registered, call):
    """Reconcile persisted gaps after independently storing valid siblings."""
    budgets = job["registration_item_budgets"]
    blocks = {b["id"]: b for b in job["registration_manifest"]["blocks"]}
    owned = set(parent["owner_ids"])
    errors = deepcopy(registered["item_errors"])
    known_items = list(job["items"].values())
    # A wholly absent C row still has an anchor saved before the first HTTP.
    for position in job["registration_manifest"]["positions"]:
        if position["block_id"] not in owned or position["registration_type"] not in {kind for _, kind in mention_fields(job.get("protocol_contract"))}:
            continue
        if classification_rule(job.get("protocol_contract")):
            covered = position.get("automatic") or any(r.get("position_key") == position["key"] for item in known_items
                for field, _ in mention_fields(job.get("protocol_contract")) for r in item.get(field, []))
        else:
            covered = any(loc["start"] <= position["start"] and loc["end"] >= position["end"] for item in known_items for loc in item["locations"])
        if not covered:
            errors.append({**position, "reason": "固定正文数字片段完全漏登记，未声明分类齐全"})
    for item in registered["items"]:
        saved = job["items"][item["id"]]
        if (any(gap["kind"] in {"registration_missing", "scope_unclear"} for gap in saved.get("gaps", []))
                or saved.get("pending_scope") or saved.get("state") == "registration_blocked"):
            for loc in saved["locations"]:
                for bid in loc["fragment_ids"]:
                    block = blocks[bid]
                    position = registration_position(job["body"], block, max(block["start"], loc["start"]), min(block["end"], loc["end"]), "item")
                    errors.append({**position, "reason": saved.get("reason") or "登记仍缺必要材料或背景"})
    attempted = [budgets[k] for k in call.get("registration_item_keys", [])]
    if classification_rule(job.get("protocol_contract")):
        for item in registered["items"]:
            for field, _ in mention_fields(job.get("protocol_contract")):
                for record in item.get(field, []):
                    if record.get("automatic") or record["position_key"] in budgets:
                        continue
                    span = record["span"]
                    block = next(b for b in blocks.values() if b["start"] <= span["start"] < span["end"] <= b["end"])
                    position = registration_position(job["body"], block, span["start"], span["end"], record["registration_type"])
                    attempts = {call["logical_id"]} | {a for prior in attempted if prior["block_id"] == block["id"]
                        and prior["start"] < span["end"] and prior["end"] > span["start"] for a in prior["attempt_ids"]}
                    budgets[position["key"]] = {**position, "state": "resolved", "reason": "", "total_attempts": len(attempts), "attempt_ids": sorted(attempts)}
    for error in errors:
        key = error["key"]
        if key not in budgets:
            attempts = {call["logical_id"]}
            for prior in attempted:
                if prior["block_id"] == error["block_id"] and prior["start"] < error["end"] and prior["end"] > error["start"]:
                    attempts.update(prior["attempt_ids"])
            position = registration_position(job["body"], blocks[error["block_id"]], error["start"], error["end"], error["registration_type"])
            budgets[key] = {**position, "total_attempts": len(attempts), "attempt_ids": sorted(attempts)}
        budgets[key].update(state="pending", reason=error["reason"])
    error_keys = {row["key"] for row in errors}
    for key, entry in budgets.items():
        if entry["block_id"] not in owned or key in error_keys:
            continue
        if entry["registration_type"] == "coverage":
            resolved = entry["block_id"] in job["coverage"]
        elif classification_rule(job.get("protocol_contract")) and entry["registration_type"] in {kind for _, kind in mention_fields(job.get("protocol_contract"))}:
            resolved = any(r.get("position_key") == key for item in known_items for field, _ in mention_fields(job.get("protocol_contract")) for r in item.get(field, []))
        else:
            resolved = any(loc["start"] <= entry["start"] and loc["end"] >= entry["end"]
                           for item in registered["items"] for loc in item["locations"])
        if resolved:
            entry.update(state="resolved", reason="")
    pending = _registration_targets(job, parent)
    parent["previous"] = {"items": deepcopy(registered["rejected_items"]),
                          "platform_feedback": errors, "readonly_rejections": deepcopy(registered["readonly_rejections"])}
    signature = fingerprint({"gaps": [{k: v for k, v in row.items() if k not in {"attempt_ids", "total_attempts"}} for row in pending],
                             "requested": parent["requested"]})
    unchanged = parent.get("item_gap_signature") == signature
    parent["item_gap_signature"] = signature
    if pending:
        _fail_parent(job, "registrations", [parent["id"]], "仅失败位置尚需纠正；合格条目已保存", retryable=not unchanged)
    else:
        parent.update(state="completed", reason="")
    call["registration_item_errors"] = errors
    call["readonly_rejections"] = deepcopy(registered["readonly_rejections"])


def _open_item_correction(job, item, reason):
    """A disclosure opens only its C item, retaining the original C attempt."""
    parent = job["registrations"][item["registration_batch_id"]]
    proof = _item_delivery_evidence(job, item)
    blocks = {b["id"]: b for b in job["registration_manifest"]["blocks"]}
    for loc in item["locations"]:
        for block_id in loc["fragment_ids"]:
            block = blocks[block_id]
            position = registration_position(job["body"], block, max(block["start"], loc["start"]), min(block["end"], loc["end"]), "item")
            entry = job["registration_item_budgets"].setdefault(position["key"], {
                **position, "total_attempts": 1, "attempt_ids": [proof["logical_id"]]})
            entry.update(state="pending", reason=reason)


def _b_response_value(answer):
    """Keep a complete malformed B return for durable rejection, not a transport retry."""
    try:
        return parse_json(answer)
    except (ValueError, TypeError):
        return answer


async def _invoke(identifier, token, collection, parent_ids, phase, request, route, *, store, collect, get_key, pre_dispatch=None):
    if _audit_paused():
        return None
    measure(request, route)
    validate_route_compatibility(phase, route, request)
    call_seconds = call_seconds_for(phase, route)
    current = store.read(identifier)
    if pre_dispatch and not _mutate(store, identifier, pre_dispatch, token=token)[1]:
        return None
    if (current.get("stage_contracts") or {}).get(phase) != stage_contract(phase, **_protocol_options(current)):
        raise CapacityBlocked("当前阶段规则与固定核验协议不兼容，保留原记录；未新增模型请求")
    cached = next((call for call in reversed(current["calls"]) if call["state"] == "received"
                   and call.get("collection") == collection and call["parent_ids"] == list(parent_ids)
                   and call["request_hash"] == fingerprint(request)), None)
    if cached:
        if not _transport_completion(current, cached["logical_id"], cached["route"]):
            _reject_cached_transport(identifier, token, cached, store=store)
            return None
        return _b_response_value(cached["response"]) if collection == "tasks" else parse_json(cached["response"])
    try:
        require_permission(current["owner_login"], "survey", write=True)
        _require_binding(current, current["owner_login"], write=True)
        key = get_key(current["owner_login"])
    except HTTPException as exc:
        reason = _preflight_reason(exc.status_code)
        def no_credential(job):
            if job["state"] == "cancelled":
                return
            job.update(state="blocked", reason=reason, stop_requested=True)
            _event(job, reason, stage=phase, status="warning", http_status=exc.status_code)
        _mutate(store, identifier, no_credential, token=token)
        return None
    account = fingerprint(key)
    store.create(_SLOTS_ID, {"record_type": "slots", "slots": {}, "waiting": [], "account_blocks": {}})
    block = (store.read(_SLOTS_ID).get("account_blocks") or {}).get(account)
    if block:
        def account_blocked(job):
            if job["state"] == "cancelled":
                return
            job.update(state="blocked", reason=block["reason"], stop_requested=True)
            _event(job, "同一模型凭证已有明确故障，暂停新增请求；正文与有效结果保留", stage=phase,
                   status="warning", http_status=block.get("http_status"))
        _mutate(store, identifier, account_blocked, token=token)
        return None
    queued_at = time.monotonic()
    try:
        ticket = await _platform_slot(store, identifier, token, call_seconds=call_seconds)
    except AuditDispatchPaused:
        return None
    queue_seconds = round(time.monotonic() - queued_at, 3)
    logical_id = uuid.uuid4().hex
    events, persistence_fault = [], []
    async def observer(event):
        events.append(deepcopy(event))
        try:
            def save(job):
                record_event(job["ledger"], phase, parent_ids, event, logical_id=logical_id)
            saved, _ = _mutate(store, identifier, save, token=token)
        except Exception as exc:
            persistence_fault.append(type(exc).__name__)
        else:
            _sync_personal_usage(store, identifier, job=saved)
    try:
        # Permission/credential changes or a shared-account failure may occur
        # while this request waits for a platform slot. Recheck at dispatch.
        try:
            if pre_dispatch and not _mutate(store, identifier, pre_dispatch, token=token)[1]:
                return None
            latest = store.read(identifier)
            require_permission(latest["owner_login"], "survey", write=True)
            _require_binding(latest, latest["owner_login"], write=True)
            key = get_key(latest["owner_login"])
        except HTTPException as exc:
            def revoked(job):
                if job["state"] == "cancelled":
                    return
                job.update(state="blocked", stop_requested=True, reason=_preflight_reason(exc.status_code))
                _event(job, job["reason"], stage=phase, status="warning", http_status=exc.status_code)
            _mutate(store, identifier, revoked, token=token)
            return None
        account = fingerprint(key)
        block = (store.read(_SLOTS_ID).get("account_blocks") or {}).get(account)
        if block:
            def newly_blocked(job):
                if job["state"] == "cancelled":
                    return
                job.update(state="blocked", stop_requested=True, reason=block["reason"])
                _event(job, "排队期间同一模型凭证出现明确故障，未发起新请求", stage=phase,
                       status="warning", http_status=block.get("http_status"))
            _mutate(store, identifier, newly_blocked, token=token)
            return None
        def prepare(job):
            execution = _execution(store, identifier)
            if job["stop_requested"] or (execution and execution["halted"]):
                return False
            if pre_dispatch and not pre_dispatch(job):
                return False
            budget_keys = {}
            item_budget_keys = []
            exhausted = []
            for parent_id in parent_ids:
                target = job[collection][parent_id]
                if target["state"] in TERMINAL_TASKS:
                    raise ValueError("已完成目标不得重复调用")
                if collection == "registrations" and uses_item_acceptance(job.get("protocol_contract")):
                    reserved = _reserve_registration_items(job, target, logical_id)
                    if reserved is None:
                        return False
                    item_budget_keys.extend(reserved)
                    continue
                budget_key = phase + ":" + target.get("stage_parent_id", target["id"])
                budget_keys[parent_id] = budget_key
                budget = job.setdefault("attempt_budgets", {}).setdefault(budget_key, {"cycle": job["cycle"], "cycle_attempts": 0, "total_attempts": 0})
                if budget["cycle"] != job["cycle"]:
                    budget.update(cycle=job["cycle"], cycle_attempts=0)
                if budget["cycle_attempts"] >= config.REPORT_AUDIT_MAX_ATTEMPTS:
                    exhausted.append(parent_id)
            if exhausted:
                for parent_id in exhausted:
                    job[collection][parent_id].update(state="interrupted", reason="同一父目标本阶段尝试已用尽，换编号不会重置次数")
                return False
            for parent_id in parent_ids:
                target = job[collection][parent_id]
                target.pop("recoverable_interruption", None)
                target.update(state="running", attempts=target["attempts"] + 1,
                              cycle_attempts=target["cycle_attempts"] + 1)
            for budget_key in set(budget_keys.values()):
                budget = job["attempt_budgets"][budget_key]
                budget["cycle_attempts"] += 1
                budget["total_attempts"] += 1
            call = {"logical_id": logical_id, "phase": phase, "collection": collection, "parent_ids": list(parent_ids),
                    "request": request, "request_hash": fingerprint(request), "route": route,
                    "state": "dispatching", "started_at": now(), "queue_wait_seconds": queue_seconds}
            if item_budget_keys:
                call["registration_item_keys"] = item_budget_keys
            message = {"registration": "登记员正在整理固定正文中的待核验内容", "supplement": "正在单独请求写作员补充核心来源说明",
                       "meaning": "正在按固定材料核对原意和引用", "scope": "正在核对固定群体的提及范围"}[phase]
            if phase == "registration" and "call_seconds" in route:
                call["call_seconds"] = call_seconds
                message += f"；本批最多等待{call_seconds}秒，完整结束后再保存登记"
            job["calls"].append(call)
            _event(job, message, stage=phase)
            return True
        started = time.monotonic()
        try:
            async def admitted_collect():
                from app.services.report_audit_control import dispatch_if_allowed
                validate_route_compatibility(phase, route, request)
                # This is inside the actual dispatch coroutine, after its
                # platform slot. No await separates admission and collector.
                if not dispatch_if_allowed(lambda: _mutate(store, identifier, prepare, token=token)[1]):
                    return _NOT_DISPATCHED
                with bind_llm_api_key(key), bind_llm_attempt_observer(None):
                    return await collect(request, models=[route["model"]], max_tokens=route["output_tokens"],
                        reasoning_effort=route.get("reasoning") or None, max_http_attempts=1, on_attempt_event=observer)
            delivered = await asyncio.wait_for(admitted_collect(), timeout=call_seconds)
            if delivered is _NOT_DISPATCHED:
                return None
            answer, actual_model = delivered
            if persistence_fault:
                raise StorageFailure("模型返回期间用量记录保存失败，停止新增调用")
            if any(event.get("finish_reason") in {"length", "max_tokens", "max_output_tokens", "incomplete"} for event in events):
                raise ValueError("响应未完整，不能从半截内容确认结论")
            if actual_model != route["model"] or any(event.get("protocol") != route["protocol"] for event in events if event.get("protocol")):
                raise CapacityBlocked("实际执行路由与已冻结能力不一致")
            if route.get("response_model") and any(event.get("response_model") != route["response_model"] for event in events if event.get("response_model")):
                raise CapacityBlocked("服务实际模型与已校准路由不一致")
            completion = _transport_completion(store.read(identifier), logical_id, route)
            if not completion:
                def preserve_unaccepted(job):
                    call = next(row for row in job["calls"] if row["logical_id"] == logical_id)
                    call.update(unaccepted_response=answer, transport_status="incomplete",
                                elapsed_seconds=round(time.monotonic() - started, 3))
                try:
                    _mutate(store, identifier, preserve_unaccepted, token=token)
                except OSError as exc:
                    raise StorageFailure("未完整响应尚未可靠保存，停止新增调用") from exc
                raise IncompleteAuditResponse("模型返回缺少正常结束证明，内容未接受；正文与有效结果已保留，最终用量缺失仍记未知")
            # B syntax failures must be saved before validation, like field
            # failures. C/A retain their existing parsing and retry paths.
            parsed = parse_json(answer) if collection != "tasks" else None
            def persist(job):
                call = next(row for row in job["calls"] if row["logical_id"] == logical_id)
                call.update(state="received", response=answer, transport_completion=completion,
                            elapsed_seconds=round(time.monotonic() - started, 3), ended_at=now())
            try:
                _mutate(store, identifier, persist, token=token)
            except OSError as exc:
                raise StorageFailure("模型结果尚未可靠保存，停止新增调用") from exc
            return _b_response_value(answer) if collection == "tasks" else parsed
        except Exception as exc:
            terminal = next((event for event in reversed(events) if event.get("status") in {"failed", "completed"}), {})
            category, status = terminal.get("error_category"), terminal.get("http_status")
            C_deadline = phase == "registration" and isinstance(exc, TimeoutError) and time.monotonic() - started >= call_seconds
            if C_deadline:
                category = "call_timeout"
            if isinstance(exc, IncompleteAuditResponse):
                category = "response_incomplete"
            code = terminal.get("upstream_error_code")
            quota = code in {"insufficient_quota", "quota_exceeded", "billing_hard_limit_reached"}
            authentication = category == "authentication_error" or status in {401, 403}
            unclear_429 = status == 429 and not quota and terminal.get("retry_after_seconds") is None and code not in {"rate_limit_exceeded", "rate_limit_error"}
            refused = category == "refusal" or terminal.get("finish_reason") == "refusal"
            permanent = authentication or quota or unclear_429
            retryable = not permanent and not refused and not isinstance(exc, (StorageFailure, CapacityBlocked))
            wait = terminal.get("retry_after_seconds") if status == 429 else None
            if wait is None:
                wait = config.REPORT_AUDIT_RETRY_SECONDS
            reason = ("模型服务报告额度不足，请处理额度后继续" if quota else
                      "模型服务或其上游拒绝访问（HTTP 403），具体原因尚未确认；已停止新增请求，请核查服务访问权限后继续" if status == 403 else
                      "模型服务拒绝认证或访问，请检查当前模型凭证后继续" if authentication else
                      "模型服务返回429，尚不能确认是临时限流还是额度问题；请检查服务后继续" if unclear_429 else
                      "存储尚未可靠保存，已停止新增模型请求" if isinstance(exc, StorageFailure) else
                      "模型服务以refusal结束并拒绝输出，本项未形成有效完整结果，已停止自动重试；具体触发原因尚未确认，已保留正文、有效结果和已知用量" if refused else
                      f"登记请求超过本批{call_seconds}秒等待上限，尚未收到完整结束；正文与已完成结果保留" if C_deadline else
                      str(exc) if isinstance(exc, (ValueError, CapacityBlocked, IncompleteAuditResponse)) else "模型服务暂未返回完整有效结果，具体原因尚未确认")
            if permanent:
                store.mutate(_SLOTS_ID, lambda record: record.setdefault("account_blocks", {}).update({account: {
                    "reason": reason, "http_status": status, "at": now()}}))
            def fail(job):
                call = next((row for row in job["calls"] if row["logical_id"] == logical_id), None)
                if call:
                    call.update(state="failed", ended_at=now(), error_category=category, http_status=status)
                # A missing terminal ledger write is unknown, not an active
                # request after this local invocation has already stopped.
                for row in job["ledger"]:
                    if row.get("logical_id") == logical_id and row["status"] == "started":
                        row.update(status="unknown", usage_complete=False,
                                   reason="本次调用已停止，结束或最终用量记录尚未可靠保存")
                _fail_parent(job, collection, parent_ids, reason, retryable=retryable, wait=wait)
                if collection == "tasks" and isinstance(exc, ValueError) and len(parent_ids) > 1:
                    for parent_id in parent_ids:
                        job[collection][parent_id]["retry_batch_limit"] = max(1, len(parent_ids) // 2)
                if (permanent or isinstance(exc, StorageFailure)) and job["state"] != "cancelled":
                    job.update(state="blocked", reason=reason, stop_requested=True)
                _event(job, reason, stage=phase, status="warning", http_status=status)
            _mutate(store, identifier, fail, token=token)
            return None
    finally:
        store.mutate(_SLOTS_ID, lambda record: record["slots"].pop(ticket, None))


def _consume(job, collection, parent_ids):
    for call in job["calls"]:
        if call["state"] == "received" and call.get("collection") == collection and call["parent_ids"] == list(parent_ids):
            call["state"] = "applied"


def _quantity_prerequisites(job, item, *, include_quantity=False):
    """Only same-body C associations with proven historical C delivery."""
    if not include_quantity and (item.get("quantity") or item.get("kind") == "quantity"):
        return []
    prerequisites = []
    for candidate in job["items"].values():
        if (candidate.get("id") == item["id"] or not candidate.get("frozen_at")
                or candidate.get("body_hash") != job["body_hash"]
                or not linked_quantity_registration(item, candidate, job["body"])):
            continue
        local = [row["result"] for row in candidate.get("local_results", [])
                 if row.get("kind") == "quantity" and row.get("result", {}).get("complete")
                 and row["result"].get("exact") and not row["result"].get("issues")]
        if not local:
            continue
        try:
            payload = _accepted_item_delivery(job, candidate)
        except ValueError:
            continue
        parent = job["registrations"][candidate["registration_batch_id"]]
        delivery = _item_delivery_evidence(job, candidate)
        if not delivery:
            continue
        provenance = {"body_hash": payload["body_hash"], "question_definitions_hash": fingerprint(payload["questions"]),
                      "request_hash": delivery["request_hash"], "logical_id": delivery["logical_id"]}
        prerequisites.extend({"registration": candidate, "result": result, "provenance": provenance} for result in local)
    return prerequisites


def _complete_registered_objective_quantities(job):
    """Use C's explicit same-scope link; never modify a frozen B task."""
    from app.services.report_audit_packing import complete_objective_quantity_material
    packet, resolved = validate_frozen(job["frozen"]), {}
    for identifier, item in list(job["items"].items()):
        if item.get("frozen_at") or item.get("kind") != "quantity" or not item.get("gaps"):
            continue
        parent = job["registrations"].get(item.get("registration_batch_id"))
        if not parent or parent["state"] not in {"queued", "waiting_retry", "interrupted"}:
            continue
        try:
            completed = complete_objective_quantity_material(item, job["body"], packet,
                _quantity_prerequisites(job, item, include_quantity=True), **_protocol_options(job))
        except (ValueError, KeyError, TypeError):
            continue
        if completed is None:
            continue
        _admit(job, completed)
        if completed.get("state") != "completed" or not completed.get("frozen_at"):
            continue
        job["items"][identifier] = completed
        proof = completed["platform_quantity_material_completion"]
        resolved.setdefault(item["registration_batch_id"], []).append(proof)
        _event(job, "已按明确的相同数量口径复用前文完整原答，首次本地核对当前数字声明；旧完成项未重跑，未新增C/A/B请求",
               stage="registration", item_id=completed["item_id"])
    for parent_id, proofs in resolved.items():
        parent = job["registrations"][parent_id]
        owned = [item for item in job["items"].values() if item.get("registration_batch_id") == parent_id]
        requests = (parent.get("previous") or {}).get("context_requests") or {}
        source_refs = {ref for proof in proofs for ref in proof["source_refs"]}
        question_keys = {key for proof in proofs for key in proof["question_keys"]}
        if (owned and all(item.get("frozen_at") and not item.get("pending_scope") for item in owned)
                and not requests.get("fragment_ids")
                and set(requests.get("source_refs") or []) <= source_refs
                and set(requests.get("question_keys") or []) <= question_keys):
            parent.update(state="completed", reason="数量材料已由已登记同口径完整原答补齐，当前声明已本地核对")
            parent["platform_quantity_request_fulfillment"] = {
                "proofs": proofs, "raw_C_context_requests_preserved": deepcopy(requests), "model_HTTP": 0}
    if resolved:
        _refresh_supplement_gates(job)
    return bool(resolved)


def _declared_local_supports(job, item):
    """Read incoming necessary links from this accepted C batch only.

    C's outgoing references to prior batches are associations, not permission
    to supplement their frozen tasks. The accepted revision is available before
    its children are installed in job.items, so iteration order cannot drop a
    declared support that appears after its main claim.
    """
    parent = job["registrations"].get(item.get("registration_batch_id")) or {}
    revisions = parent.get("revisions") or []
    if not revisions:
        return ()
    rows = revisions[-1].get("items") or []
    incoming, by_local = {}, {}
    for row in rows:
        by_local.setdefault(row["item_id"], []).append(row)
        for target in row.get("supports_core_ids", []):
            incoming.setdefault(target, []).append(row["item_id"])
    if not incoming.get(item["item_id"]):
        return ()
    states, selected = {}, []
    stack = [(item["item_id"], False)]
    while stack:
        local, finished = stack.pop()
        if finished:
            states[local] = "done"
            continue
        if states.get(local) == "active":
            raise ValueError("本条明确必要支撑存在循环，不能猜测交付材料")
        if states.get(local) == "done":
            continue
        matches = by_local.get(local, [])
        if len(matches) != 1 or matches[0].get("body_hash") != item["body_hash"]:
            raise ValueError("本条必要支撑在同一已接受登记中身份缺失或不唯一")
        row = matches[0]
        if local == item["item_id"] and row.get("id") != item["id"]:
            raise ValueError("本条必要支撑与已接受登记身份不一致")
        states[local] = "active"
        if local != item["item_id"]:
            selected.append(deepcopy(row))
        stack.append((local, True))
        stack.extend((child, False) for child in incoming.get(local, []))
    return selected


def _revision_tasks(job, item, tasks):
    if not job.get("locator", {}).get("audit_revision_id"):
        return tasks
    from app.services.report_audit_revisions import revision_for_job, validate_revised_task
    record = revision_for_job(job)
    for task in tasks:
        checked = task
        # v1.3.6 packing supplies two platform-derived quantity fields. Verify
        # them exactly before validating the unchanged original C quantity.
        if range_rule(job.get("protocol_contract")) and task["snapshot"].get("quantity") is not None:
            from app.services.report_postwrite_audit import count_method
            original = record["source_items"][item["revision_source_item_id"]].get("quantity")
            expected = deepcopy(original)
            if expected is not None:
                expected["id"] = item["id"]
                if expected.get("basis") != "statistics_metadata":
                    expected["count_method"] = count_method(expected)
            if task["snapshot"]["quantity"] != expected:
                raise ValueError("修订子任务改变原数量或平台派生字段")
            checked = deepcopy(task)
            checked["snapshot"]["quantity"] = deepcopy(original)
        validate_revised_task(record, item, checked)
        snapshot = task["snapshot"]
        snapshot.pop("task_id", None)
        snapshot["audit_revision_id"] = record["id"]
        task["id"] = fingerprint(snapshot)[:32]
        snapshot["task_id"] = task["id"]
        task["snapshot_hash"] = fingerprint(snapshot)
    return tasks


def _admit(job, item, *, scope_only=False):
    if item.get("frozen_at") and not (scope_only and item.get("pending_scope")):
        return
    packet, policy = validate_frozen(job["frozen"]), job["prompts"]["verifier"]
    frozen_routes = (job["routes"] if job.get("routes", {}).get("meaning", {}).get("capacity_source") == "catalog" else None)
    try:
        supports = _declared_local_supports(job, item) if not scope_only else ()
        tasks, local = admit_item(item, job["body"], packet, policy, stage_filter="quantity" if scope_only else "all",
                                  frozen_routes=frozen_routes,
                                  quantity_prerequisites=_quantity_prerequisites(job, item) if not scope_only else (),
                                  registration_prerequisites=supports,
                                  classification_prerequisites=list(job["items"].values()) if classification_rule(job.get("protocol_contract")) else (),
                                  **_protocol_options(job), **({"audit_features": job["audit_features"]} if range_rule(job.get("protocol_contract")) else {}))
        tasks = _revision_tasks(job, item, tasks)
        item["local_results"] = item.get("local_results", []) + local if scope_only else local
        item["frozen_task_ids"] = item.get("frozen_task_ids", []) + [task["id"] for task in tasks] if scope_only else [task["id"] for task in tasks]
        item["pending_scope"] = False
        item.pop("pending_scope_reason", None)
        item["state"] = "queued" if item["frozen_task_ids"] else "completed"
        item["frozen_at"] = now()
        for task in tasks:
            job["tasks"][task["id"]] = task
        if any(task["snapshot"].get("precomputed_quantities") for task in tasks):
            _event(job, "已复用关联正文中完成的本地数量检查并固定完整原答；当前观点仍交核验员独立判断，未重跑已完成计算",
                   stage="registration")
    except (ValueError, CapacityBlocked) as exc:
        item.update(state="capacity_blocked" if isinstance(exc, CapacityBlocked) else "registration_blocked", reason=str(exc))
        if scope_only:
            item["pending_scope_reason"] = str(exc)
        if not scope_only and can_split_meaning(item):
            try:
                tasks, local = admit_item(item, job["body"], packet, policy, stage_filter="meaning",
                                         frozen_routes=frozen_routes,
                                         registration_prerequisites=_declared_local_supports(job, item),
                                         classification_prerequisites=list(job["items"].values()) if classification_rule(job.get("protocol_contract")) else (),
                                         **_protocol_options(job), **({"audit_features": job["audit_features"]} if range_rule(job.get("protocol_contract")) else {}))
                tasks = _revision_tasks(job, item, tasks)
            except (ValueError, CapacityBlocked):
                return
            if tasks:
                item.update(local_results=local, frozen_task_ids=[task["id"] for task in tasks],
                            frozen_at=now(), pending_scope=True, pending_scope_reason=str(exc))
                for task in tasks:
                    job["tasks"][task["id"]] = task


def _admit_bounded_scope_material(job, item):
    """First handoff from durable C evidence, without inventing original count scope."""
    if (item.get("frozen_at") or item.get("kind") != "quantity"
            or (item.get("quantity") or {}).get("question_keys") != []):
        return False
    try:
        payload = _accepted_item_delivery(job, item)
    except ValueError:
        return False
    working = bounded_scope_material(item, job["body"], validate_frozen(job["frozen"]),
        delivered_refs=[unit["ref"] for unit in decode_registration_sources(payload)],
        delivered_fragment_ids=[block["id"] for block in payload["readonly_report_fragments"]])
    if working is None:
        return False
    _admit(job, working)
    if not working.get("frozen_at") or working.get("pending_scope"):
        return False
    for field in ("frozen_at", "frozen_task_ids", "local_results", "state", "platform_bounded_scope_material"):
        item[field] = deepcopy(working[field])
    item["reason"] = ("原计题未披露；已按C指定完整材料核原意，范围核验未启用；未补写作者计题或历史用据"
                      if range_rule(job.get("protocol_contract")) and not job["audit_features"]["range_enabled"] else
                      "原计题未披露；已按C指定的完整题目材料交B作粗范围核验，未补写作者计题或历史用据")
    _event(job, item["reason"], stage="registration")
    return True


def registration_validation_feedback(value, report, owner_ids, packet, *, delivered_refs, previous=None, reason,
                                     frozen_items=None, reuse_template=None, target_protocol=TARGET_PROTOCOL, protocol_contract=None):
    """Return C-only rejected-candidate feedback; never accept or alter a job."""
    try:
        validate_registration(value, report, owner_ids, packet, delivered_refs=delivered_refs,
                              frozen_items=frozen_items, previous_registration=previous, reuse_template=reuse_template,
                              **target_protocol_options(target_protocol, protocol_contract))
    except CapacityBlocked:
        raise
    except ValueError as exc:
        if str(exc) != reason:
            raise ValueError("C原拒收原因与当前严格校验不一致，不能补记反馈") from exc
    else:
        raise ValueError("合格C候选不能登记为未接受反馈")
    if previous is not None and not isinstance(previous, dict):
        raise ValueError("已有C登记不是对象，不能覆盖补记反馈")
    result = deepcopy(previous) if previous is not None else {}
    feedback = result.setdefault("platform_feedback", [])
    if not isinstance(feedback, list):
        raise ValueError("已有C平台反馈不是数组，不能覆盖补记反馈")
    rejected = {"stage": "registration_validation", "accepted": False, "reason": reason,
        "registration_batch_id": fingerprint(owner_ids)[:24], "owner_fragment_ids": list(owner_ids),
        "body_hash": fingerprint(report), "candidate_hash": fingerprint(value), "candidate": deepcopy(value),
        "notice": "完整候选未被接受，仅供C修正登记；不是已登记结果，不得删除真实核心依赖以迎合校验"}
    if rejected not in feedback:
        feedback.append(rejected)
    return result


def _frozen_registration_conflict(old, item, *, protocol_contract=None):
    if not old or not old.get("frozen_at"):
        return None
    protected = ("original", "target", "kind", "original_citations", "report_internal_links", "required_source_refs")
    if classification_rule(protocol_contract):
        protected += ("numeric_mentions", "quantifier_mentions", "category_label", "population_id")
    if classification_rule(protocol_contract, "identity_registration"):
        protected += ("identity_mentions", "identity_mismatches", "source_identity_issues")
    if classification_rule(protocol_contract, "ranking_registration"):
        protected += ("ranking_mentions",)
    fields = [field for field in protected
              if old.get(field) != item.get(field)]
    if old.get("verification_notes", []) != item.get("verification_notes", []):
        fields.append("verification_notes")
    if old.get("comparison_targets", []) != item.get("comparison_targets", []):
        fields.append("comparison_targets")
    reason = "C不得借其他条目纠正修改已经冻结的原句、目标或引用"
    if not old.get("pending_scope") and old.get("quantity") != item.get("quantity"):
        if not fields:
            reason = "C不得修改已经冻结的数量口径"
        fields.append("quantity")
    return FrozenRegistrationConflict(item["item_id"], fields, reason) if fields else None


def registration_frozen_feedback(value, report, owner_ids, packet, *, registered_items, registration_batch_id,
                                 delivered_refs, previous=None, conflict, target_protocol=TARGET_PROTOCOL, protocol_contract=None):
    """Prove the same save rejection and return an explicitly unaccepted C draft."""
    if not isinstance(conflict, FrozenRegistrationConflict) or registration_batch_id != fingerprint(owner_ids)[:24]:
        raise ValueError("冻结拒收反馈缺少同父项的明确冲突，不能猜测补记")
    registered = validate_registration(value, report, owner_ids, packet, delivered_refs=delivered_refs,
                                       frozen_items=registered_items, **target_protocol_options(target_protocol, protocol_contract))
    if (not isinstance(registered_items, list) or any(not isinstance(row, dict) or not row.get("id") for row in registered_items)
            or len({row["id"] for row in registered_items}) != len(registered_items)):
        raise ValueError("已有冻结登记身份缺失或不唯一，不能猜测补记")
    by_id = {row["id"]: row for row in registered_items}
    actual = None
    for item in registered["items"]:
        old = by_id.get(item["id"])
        if old and old.get("frozen_at"):
            if (old.get("registration_batch_id") != registration_batch_id or old.get("item_id") != item["item_id"]
                    or old.get("body_hash") != fingerprint(report)):
                raise ValueError("已有冻结登记与本父项、条目或正文身份不一致，不能猜测补记")
            actual = _frozen_registration_conflict(old, item, protocol_contract=protocol_contract)
            if actual:
                break
    if (not actual or actual.item_id != conflict.item_id or actual.fields != conflict.fields
            or str(actual) != str(conflict)):
        raise ValueError("C原冻结拒收与当前同父项固定字段不一致，不能补记反馈")
    if previous is not None and not isinstance(previous, dict):
        raise ValueError("已有C登记不是对象，不能覆盖补记反馈")
    result = deepcopy(previous) if previous is not None else {}
    feedback = result.setdefault("platform_feedback", [])
    if not isinstance(feedback, list):
        raise ValueError("已有C平台反馈不是数组，不能覆盖补记反馈")
    rejected = {"stage": "registration_frozen_conflict", "accepted": False, "item_id": actual.item_id,
        "fields": deepcopy(actual.fields), "reason": str(actual), "registration_batch_id": registration_batch_id,
        "owner_fragment_ids": list(owner_ids), "body_hash": fingerprint(report),
        "candidate_hash": fingerprint(value), "candidate": deepcopy(value),
        "notice": "完整C候选未被接受；原固定登记及核验任务保留。若确有必要材料或原意冲突，必须保留冲突供平台阻断，不得删真实依赖、漏项或缩小原句迎合冻结"}
    if rejected not in feedback:
        feedback.append(rejected)
    return result


def _prior_registration_targets(job, payload, batch_id):
    """Resolve identities from the index actually delivered to C, not future rows.

    These are outgoing association targets only. Their materials must never be
    appended to this parent, nor can this parent update their frozen B tasks.
    Keep invalid/duplicate entries visible so a connected ambiguous link fails.
    """
    targets = {}
    fields = ("id", "item_id", "original", "target", "fragment_ids")
    for indexed in payload.get("readonly_registered_index", []):
        parent_id = indexed.get("registration_batch_id")
        if parent_id == batch_id and not uses_item_acceptance(job.get("protocol_contract")):
            continue
        current = job["items"].get(indexed.get("id"))
        parent = job["registrations"].get(parent_id)
        revisions = (parent or {}).get("revisions") or []
        number = _item_registration_revision(job, current) if current and revisions else 0
        accepted = [row for row in revisions[number - 1]["items"] if row.get("id") == indexed.get("id")] if number else []
        valid = bool(parent_id and current and current.get("registration_batch_id") == parent_id
                     and current.get("body_hash") == job["body_hash"] and len(accepted) == 1
                     and all(indexed.get(key) == current.get(key) == accepted[0].get(key) for key in fields))
        targets.setdefault(indexed.get("item_id"), []).append({"id": indexed.get("id"), "valid": valid})
    return targets


def _necessary_registration_items(item, registration_items, *, prior_targets=None):
    """Follow local incoming dependencies; validate delivered prior targets only."""
    by_local, incoming = {}, {}
    for row in registration_items:
        by_local.setdefault(row["item_id"], []).append(row)
        for target in row.get("supports_core_ids", []):
            incoming.setdefault(target, []).append(row["item_id"])
    selected, states = [], {}
    stack = [(item["item_id"], False)]
    while stack:
        local, finished = stack.pop()
        if finished:
            states[local] = "done"
            continue
        if states.get(local) == "active":
            raise ValueError("本条明确必要依赖存在循环，保留原登记，不能猜测必要材料")
        if states.get(local) == "done":
            continue
        matches = by_local.get(local, [])
        if len(matches) != 1:
            raise ValueError("本条必要依赖编号在同一已接受登记中缺失或不唯一，不能跨批猜测")
        row = matches[0]
        if local == item["item_id"] and row["id"] != item["id"]:
            raise ValueError("本条必要依赖与已接受登记身份不一致，不能跨批猜测")
        for target in row.get("supports_core_ids", []):
            local_matches = by_local.get(target, [])
            prior_matches = (prior_targets or {}).get(target, [])
            if len(local_matches) + len(prior_matches) != 1:
                raise ValueError("本条必要依赖引用在当前登记及本次已交付历史索引中缺失或不唯一，不能跨批猜测")
            if prior_matches and not prior_matches[0]["valid"]:
                raise ValueError("跨批关联不能对应本次已交付索引与已接受登记身份，保留原记录且不猜测来源")
        states[local] = "active"
        selected.append(row)
        stack.append((local, True))
        stack.extend((source, False) for source in incoming.get(local, []))
    return selected


def _unread_item_sources(item, packet, payload, *, registration_items=None, prior_targets=None):
    necessary = _necessary_registration_items(item, registration_items, prior_targets=prior_targets) if registration_items is not None else [item]
    required = {ref for row in necessary for ref in row.get("required_source_refs", [])}
    required.update(ref for row in necessary for gap in row.get("gaps", []) for ref in gap.get("source_refs", []))
    known = {unit["ref"] for unit in registration_sources(packet)}
    delivered = {unit["ref"] for unit in decode_registration_sources(payload)}
    return sorted((required & known) - delivered)


def _pending_c_background_sources(item, packet, payload, requests, *, registration_items, prior_targets=None):
    """Wait only when this item's necessary background is incomplete and C requested known material."""
    necessary = _necessary_registration_items(item, registration_items, prior_targets=prior_targets)
    if not any(row.get("context_complete") is False for row in necessary):
        return []
    refs = set(requests.get("source_refs") or [])
    questions = set(requests.get("question_keys") or [])
    requested = {unit["ref"] for unit in registration_sources(packet)
                 if unit["ref"] in refs or unit.get("question_key") in questions}
    delivered = {unit["ref"] for unit in decode_registration_sources(payload)}
    return sorted(requested - delivered)


def _same_registration_materials(registered, current, *, protocol_contract=None):
    fields = ("id", "item_id", "original", "target", "kind", "importance", "gaps", "supports_core_ids", "required_source_refs",
              "required_context_fragment_ids", "context_complete", "quantity", "verification_notes", "comparison_targets", "registration_contract")
    if classification_rule(protocol_contract):
        fields += ("numeric_mentions", "quantifier_mentions", "classification_only", "classification_sentence", "category_label", "population_id")
    if classification_rule(protocol_contract, "identity_registration"):
        fields += ("identity_mentions", "identity_mismatches", "source_identity_issues")
    if classification_rule(protocol_contract, "ranking_registration"):
        fields += ("ranking_mentions",)
    return all(registered.get(key) == current.get(key) for key in fields)


def _item_registration_revision(job, item):
    parent = job["registrations"].get(item.get("registration_batch_id"))
    if uses_item_acceptance(job.get("protocol_contract")):
        number = item.get("registration_delivery_revision")
        if type(number) is not int or not parent or not 1 <= number <= len(parent["revisions"]):
            raise ValueError("条目缺少其独立接收轮次，不能以本批最后回执替代")
        return number
    return len((parent or {}).get("revisions", []))


def _accepted_item_delivery(job, item):
    """Prove historical delivery from an accepted C revision, never a rebuilt payload."""
    parent = job["registrations"].get(item.get("registration_batch_id"))
    if not parent or not parent["revisions"]:
        raise ValueError("缺少本条已接受C登记的历史交付证据")
    number = _item_registration_revision(job, item)
    revision = parent["revisions"][number - 1]
    registered = next((row for row in revision["items"] if row["id"] == item["id"]), None)
    if not registered or not _same_registration_materials(registered, item, protocol_contract=job.get("protocol_contract")):
        raise ValueError("当前条目不能对应最后已接受C登记，不能猜测交付情况")
    packet = validate_frozen(job["frozen"])
    sources = {unit["ref"]: unit for unit in registration_sources(packet)}
    evidence = (parent.get("accepted_deliveries") or {}).get(str(number))
    if evidence and evidence.get("kind") == "audit_revision_import":
        if (evidence.get("audit_revision_id") != job.get("locator", {}).get("audit_revision_id")
                or evidence.get("accepted_registration_hash") != fingerprint(revision)):
            raise ValueError("机械修订交付来源与已接受登记不一致")
        from app.services.report_audit_revisions import imported_delivery
        return imported_delivery(job, item)
    matches = []
    for call in job["calls"]:
        if (call.get("collection") != "registrations" or call.get("parent_ids") != [parent["id"]]
                or call.get("state") not in {"received", "applied"}):
            continue
        if evidence and (call.get("logical_id") != evidence.get("logical_id")
                         or call.get("request_hash") != evidence.get("request_hash")):
            continue
        try:
            if fingerprint(call["request"]) != call["request_hash"]:
                continue
            payload = decode_registration_context(registration_request_payload(call["request"], call.get("route") or {}))
            units = decode_registration_sources(payload)
            refs = [unit["ref"] for unit in units]
            if (payload["body_hash"] != job["body_hash"] or payload["readonly_report"] != job["body"]
                    or payload["owner_fragment_ids"] != parent["owner_ids"]
                    or payload["questions"] != packet["questions"]
                    or payload.get("statistics") != packet.get("statistics")
                    or payload.get("research_task") != packet.get("research_task")
                    or len(refs) != len(set(refs)) or any(sources.get(unit["ref"]) != unit for unit in units)):
                continue
            if uses_item_acceptance(job.get("protocol_contract")):
                # The immutable accepted subset is the proof. Re-running the
                # original partly invalid response as one batch would reject
                # accepted siblings and violate their independent acceptance.
                if (evidence and evidence.get("accepted_registration_hash") == fingerprint(revision)
                        and evidence.get("response_hash") == fingerprint(call["response"])
                        and _transport_completion(job, call["logical_id"], call["route"])):
                    matches.append(payload)
                continue
            accepted = validate_registration(parse_json(call["response"]), job["body"], parent["owner_ids"],
                                             packet, delivered_refs=refs, frozen_items=list(job["items"].values()),
                                             previous_registration=payload.get("previous_registration"),
                                             reuse_template=payload.get("registration_reuse_template"), **_protocol_options(job))
            if accepted == revision:
                matches.append(payload)
        except (ValueError, KeyError, TypeError, IndexError):
            continue
    if len(matches) != 1:
        raise ValueError("已接受C登记的原请求/响应交付证据缺失或不唯一，不能派发A")
    return matches[0]


def _item_delivery_evidence(job, item):
    parent = job["registrations"].get(item.get("registration_batch_id")) or {}
    proof = parent.get("accepted_deliveries", {}).get(str(_item_registration_revision(job, item)))
    if proof and proof.get("kind") == "audit_revision_import":
        from app.services.report_audit_revisions import imported_evidence
        return imported_evidence(job, item)
    return proof


def _supplement_gate(job, key):
    """Item-local scheduling gate; retained A requests and attempt budgets stay fixed."""
    parent = job["supplements"][key]
    if parent["state"] in {"completed", "not_needed_after_c"}:
        return False
    item = job["items"].get(parent.get("item_id"))
    decision, reason = "evidence_blocked", "找不到A请求对应的登记条目，保留请求且不新增调用"
    if item:
        try:
            payload = _accepted_item_delivery(job, item)
            revision = job["registrations"][item["registration_batch_id"]]["revisions"][_item_registration_revision(job, item) - 1]
            revision_items = revision["items"]
            prior_targets = _prior_registration_targets(job, payload, item["registration_batch_id"])
            for needed in _necessary_registration_items(item, revision_items, prior_targets=prior_targets):
                current_needed = job["items"].get(needed["id"])
                if (not current_needed or current_needed.get("registration_batch_id") != item["registration_batch_id"]
                        or not _same_registration_materials(needed, current_needed, protocol_contract=job.get("protocol_contract"))):
                    raise ValueError("本条必要依赖已有新材料或登记变化，尚未由同批C重新接受，不能按旧交付证据派发A")
            unread = _unread_item_sources(item, validate_frozen(job["frozen"]), payload,
                                          registration_items=revision_items, prior_targets=prior_targets)
            background_unread = _pending_c_background_sources(item, validate_frozen(job["frozen"]), payload,
                revision["context_requests"], registration_items=revision_items, prior_targets=prior_targets)
            unread = sorted(set(unread) | set(background_unread))
            core_gaps = [gap for gap in item["gaps"] if gap.get("kind") == "core_source_unclear"]
            received = any(call.get("collection") == "supplements" and call.get("parent_ids") == [key]
                           and call.get("state") in {"received", "dispatching"} for call in job["calls"])
            if not core_gaps and not unread and not received:
                decision, reason = "not_needed_after_c", "本条已由C补齐，无需再调用A；原请求及既有尝试记录保留"
            elif item.get("frozen_at"):
                reason = "本条已交付固定核验任务，保留原A记录且不回流补材料"
            elif unread:
                decision, reason = "waiting_for_c", "本条必要原答已定位但尚未交付，先补C登记；补齐后仍来源不明再单独请写作员"
                if background_unread:
                    reason = "本条或明确必要依赖背景未齐，已有已定位材料待C读取，A暂缓；补齐后仍来源不明再单独请写作员"
                batch = job["registrations"][item["registration_batch_id"]]
                if batch["state"] not in {"queued", "waiting_retry", "running"}:
                    reason += "；本批登记当前不能继续，A仍暂缓，请先查看登记停止原因：" + (batch.get("reason") or "登记父项已停止安排请求")
            elif core_gaps and item["importance"] in {"core", "undetermined"}:
                decision, reason = "ready", "本条已无可定位的未交付必要材料，按原请求单独补充核心来源"
            else:
                reason = "本条尚不能确认原A请求已无需处理，保留请求且不新增调用"
        except ValueError as exc:
            reason = str(exc)
    previous = (parent.get("dispatch_gate"), parent.get("reason"))
    parent.update(dispatch_gate=decision, reason=reason)
    if decision == "not_needed_after_c":
        parent["state"] = decision
    if previous != (decision, reason):
        _event(job, reason, stage="supplement", status="progress" if decision == "ready" else "warning")
    return decision == "ready"


def _refresh_supplement_gates(job):
    for key, parent in job["supplements"].items():
        if parent["state"] in {"queued", "waiting_retry"}:
            _supplement_gate(job, key)


async def _registration_step(identifier, token, batch_id, *, store, collect, get_key):
    job = store.read(identifier)
    batch = job["registrations"][batch_id]
    packet = validate_frozen(job["frozen"])
    route = job["routes"]["registration"]
    per_item = uses_item_acceptance(job.get("protocol_contract"))
    pending_positions = _registration_targets(job, batch) if per_item else []
    eligible_positions = [row for row in pending_positions if row["total_attempts"] < 3]
    request = registration_request(job["body"], batch["owner_ids"], packet, job["prompts"]["registration"], route,
        delivery_policy=batch.get("material_delivery_policy"), previous=batch["previous"], requested=batch["requested"],
        registered_index=list(job["items"].values()), registration_batch_id=batch_id,
        **({"body_manifest": job["registration_manifest"], "correction_targets": eligible_positions} if per_item else {}),
        **_protocol_options(job))
    payload, messages = request["payload"], request["messages"]
    revision_record = None
    if job.get("locator", {}).get("audit_revision_id"):
        from app.services.report_audit_revisions import revision_for_job
        from app.services.report_audit_packing import _registration_messages
        revision_record = revision_for_job(job)
        if revision_record["registration_mode"] != "supplement_fields":
            return  # Mechanical reuse never invents a new C registration.
        payload["audit_revision"] = {"id": revision_record["id"], "source_job_id": revision_record["source_job_id"],
            "notice": "仅为readonly_original补allowed_additions字段。照抄revision_source_item_id及原条目，其余字段逐字不变；不得新增条目、换来源或缩小群体。保留旧A说明由平台回挂，C不得伪造。",
            "items": deepcopy(batch["revision_templates"])}
        messages = _registration_messages(job["prompts"]["registration"], payload, route)
    if isinstance(messages[1]["content"], list):
        _mutate(store, identifier, lambda current: _event(current,
            "本批已请求5分钟固定材料缓存；是否命中及实际费用以服务回执为准，完整材料未删减",
            stage="registration"), token=token)
    if request["delivery_mode"] != "legacy":
        raw_count = sum(unit.get("kind") not in {"statistics_metadata", "question_definition"} for unit in payload["source_units"])
        delivery_text = "全部" if request["delivery_mode"] == "all_frozen_sources" else "本次指定的"
        _mutate(store, identifier, lambda current: _event(current,
            f"已按容量交付{delivery_text}{raw_count}条完整原答给登记员；送达不代表支持结论，缺少必要材料仍须明确申请",
            stage="registration"), token=token)
    literal_refs = payload.get("literal_source_candidates", {}).get("additional_source_refs", [])
    if literal_refs:
        _mutate(store, identifier, lambda current: _event(current,
            f"已按未完成条目的正文英文名称补送{len(literal_refs)}条完整同词原答给登记员；词面命中不代表支持结论，已固定任务不变",
            stage="registration"), token=token)
    try:
        value = await _invoke(identifier, token, "registrations", [batch_id], "registration",
            messages, route,
            store=store, collect=collect, get_key=get_key)
        if value is None:
            return
        delivered_refs = [unit["ref"] for unit in payload["source_units"]]
        try:
            if per_item:
                fixed_items = [item for item in job["items"].values() if not any(
                    p["registration_type"] == "item" and loc["start"] <= p["start"] and loc["end"] >= p["end"]
                    for p in eligible_positions for loc in item["locations"])]
                registered = validate_registration_items(value, job["body"], batch["owner_ids"], packet,
                    delivered_refs=delivered_refs, accepted_items=fixed_items, correction_targets=eligible_positions,
                    body_manifest=job["registration_manifest"],
                    previous_registration=payload.get("previous_registration"), reuse_template=payload.get("registration_reuse_template"),
                    exhausted_targets=[row for row in pending_positions if row["total_attempts"] >= 3],
                    accepted_coverage=job["coverage"], **_protocol_options(job))
                aliases = {}
                for item in registered["items"]:
                    item["registration_identity_owner_ids"] = deepcopy(batch["owner_ids"])
                    prior = [old for old in job["items"].values() if old["locations"] == item["locations"]
                             and any(p["registration_type"] == "item" and loc["start"] <= p["start"] and loc["end"] >= p["end"]
                                     for p in eligible_positions for loc in old["locations"])]
                    if len(prior) == 1 and prior[0]["id"] != item["id"]:
                        aliases[item["item_id"]] = prior[0]["item_id"]
                        item.update(submitted_item_id=item["item_id"], item_id=prior[0]["item_id"], id=prior[0]["id"])
                        item["registration_identity_owner_ids"] = deepcopy(prior[0]["registration_identity_owner_ids"])
                    elif len(prior) == 1:
                        item["registration_identity_owner_ids"] = deepcopy(prior[0]["registration_identity_owner_ids"])
                if aliases:
                    registered["item_id_aliases"] = aliases
                    for item in registered["items"]:
                        item["supports_core_ids"] = [aliases.get(key, key) for key in item.get("supports_core_ids", [])]
                        for field in ("numeric_mentions", "quantifier_mentions"):
                            for record in item.get(field, []):
                                if record.get("quantity_item_id") in aliases:
                                    record["quantity_item_id"] = aliases[record["quantity_item_id"]]
                    for row in registered["coverage"]:
                        row["item_ids"] = [aliases.get(key, key) for key in row.get("item_ids", [])]
                for item in list(registered["items"]):
                    conflict = _frozen_registration_conflict(job["items"].get(item["id"]), item, protocol_contract=job.get("protocol_contract"))
                    if conflict:
                        registered["items"].remove(item)
                        raw = next(r for r in value["items"] if r.get("item_id") == item.get("submitted_item_id", item["item_id"]))
                        registered["rejected_items"].append(deepcopy(raw))
                        for position in eligible_positions:
                            if any(loc["start"] <= position["start"] and loc["end"] >= position["end"] for loc in item["locations"]):
                                registered["item_errors"].append({**position, "reason": str(conflict)})
            else:
                registered = validate_registration(value, job["body"], batch["owner_ids"], packet,
                                               delivered_refs=delivered_refs, frozen_items=list(job["items"].values()),
                                               previous_registration=payload.get("previous_registration"),
                                               reuse_template=payload.get("registration_reuse_template"), **_protocol_options(job))
        except CapacityBlocked:
            raise
        except ValueError as exc:
            reason = str(exc)
            def rejected(current):
                parent = current["registrations"][batch_id]
                parent["previous"] = registration_validation_feedback(value, current["body"], parent["owner_ids"],
                    packet, delivered_refs=delivered_refs, previous=parent["previous"], reason=reason,
                    frozen_items=list(current["items"].values()), reuse_template=payload.get("registration_reuse_template"), **_protocol_options(job))
                try:
                    requested = registration_context_requests(value, current["body"], packet)
                except ValueError as request_error:
                    _event(current, "登记草稿仍未接受，材料请求本身不合法，未应用任何部分请求：" + str(request_error),
                           stage="registration", status="warning")
                else:
                    if any(requested.values()):
                        previous_requests = parent.get("requested") or {}
                        parent["requested"] = {field: sorted(set(previous_requests.get(field) or []) | set(requested.get(field) or []))
                            for field in ("source_refs", "question_keys", "fragment_ids")}
                        parent.setdefault("unaccepted_material_requests", []).append({
                            "candidate_hash": fingerprint(value), "body_hash": current["body_hash"],
                            "owner_fragment_ids": deepcopy(parent["owner_ids"]), "requested": deepcopy(requested),
                            "registration_accepted": False, "material_request_only": True})
                        _event(current, "登记草稿仍未接受；C明确申请且验证合法的冻结材料将交给C补登记，不代表观点正确或登记合格",
                               stage="registration")
                _consume(current, "registrations", [batch_id])
                _fail_parent(current, "registrations", [batch_id], reason, retryable=True)
                _event(current, "本批登记未通过结构检查；完整未接受候选与原原因已保留，供登记员修正", stage="registration", status="warning")
            _mutate(store, identifier, rejected, token=token)
            return
        if revision_record is not None:
            from app.services.report_audit_revisions import validate_revision_item
            for candidate in list(registered["items"]):
                try:
                    if candidate.get("revision_source_item_id") not in revision_record["source_items"]:
                        raise ValueError("补字段回执须照抄平台给定的旧条目编号")
                    original = validate_revision_item(revision_record, candidate)
                except ValueError as exc:
                    registered["items"].remove(candidate)
                    rejected_row = next(row for row in value["items"] if row.get("item_id") == candidate["item_id"])
                    registered["rejected_items"].append(deepcopy(rejected_row))
                    from app.services.report_audit_registration import candidate_positions
                    registered["item_errors"].extend({**position, "reason": str(exc), "candidate_item_id": candidate["item_id"]}
                        for position in candidate_positions(rejected_row, job["body"], job["registration_manifest"]["blocks"], batch["owner_ids"]))
                    continue
                candidate["source_records"] = deepcopy(original["source_records"])
                candidate["a_supplements"] = deepcopy(original.get("a_supplements", []))
        if not per_item:
            value = decode_registration_reuse(value, job["body"], batch["owner_ids"], packet,
                previous=payload.get("previous_registration"), template=payload.get("registration_reuse_template"), **_protocol_options(job))
        def save(current):
            parent = current["registrations"][batch_id]
            if revision_record is not None:
                from app.services.report_audit_revisions import record_actual_changes
                for candidate in registered["items"]:
                    check = deepcopy(candidate)
                    check["source_records"] = [row for row in candidate["source_records"] if row.get("provenance") != "a_posthoc_supplement"]
                    changes = record_actual_changes(revision_record, check)
                    for change in changes:
                        existing = [row for row in current.setdefault("audit_revision_changes", [])
                                    if row["source_item_id"] == change["source_item_id"] and row["field"] == change["field"]]
                        if existing and existing != [change]:
                            raise ValueError("修订已接受字段差异不得再次替换")
                        if not existing:
                            current["audit_revision_changes"].append(change)
            prior_targets = _prior_registration_targets(current, payload, batch_id)
            if per_item:
                for candidate in registered["items"]:
                    prior_targets.pop(candidate["item_id"], None)
            confirmed_prior_links = set()
            parent["revisions"].append(deepcopy(registered))
            call = next((row for row in reversed(current["calls"]) if row.get("collection") == "registrations"
                         and row["parent_ids"] == [batch_id] and row["state"] == "received"
                         and row["request_hash"] == fingerprint(messages)), None)
            if call:
                parent.setdefault("accepted_deliveries", {})[str(len(parent["revisions"]))] = {
                    "logical_id": call["logical_id"], "request_hash": call["request_hash"],
                    "source_refs": delivered_refs, "body_hash": payload["body_hash"],
                    "owner_fragment_ids": deepcopy(payload["owner_fragment_ids"])}
                if per_item:
                    parent["accepted_deliveries"][str(len(parent["revisions"]))].update(
                        accepted_registration_hash=fingerprint(parent["revisions"][-1]), response_hash=fingerprint(call["response"]))
            parent["previous"] = deepcopy(value)
            needs_c = bool(any(registered["context_requests"].values()))
            requested_refs = set(parent["requested"].get("source_refs") or [])
            c_material_roots = set()
            for item in registered["items"]:
                old = current["items"].get(item["id"])
                if per_item and old and not any(p["registration_type"] == "item" and loc["start"] <= p["start"] and loc["end"] >= p["end"]
                                               for p in eligible_positions for loc in old["locations"]):
                    continue
                if old and old.get("frozen_at"):
                    conflict = _frozen_registration_conflict(old, item, protocol_contract=current.get("protocol_contract"))
                    if conflict:
                        raise conflict
                    if old.get("pending_scope"):
                        if old.get("a_supplements"):
                            preserve_disclosed_scope(old, item)
                        old.update(quantity=deepcopy(item.get("quantity")), gaps=deepcopy(item["gaps"]),
                                   scope_context_complete=item.get("context_complete"),
                                   scope_context_fragment_ids=deepcopy(item.get("required_context_fragment_ids", [])),
                                   registration_revision=old["registration_revision"] + 1)
                        if per_item:
                            old["registration_delivery_revision"] = len(parent["revisions"])
                        _admit(current, old, scope_only=True)
                        if old.get("pending_scope"):
                            needs_c = True
                            if old.get("state") != "capacity_blocked" or any(
                                    gap.get("kind") in {"registration_missing", "scope_unclear"} for gap in old["gaps"]):
                                c_material_roots.add(old["id"])
                            parent["previous"].setdefault("platform_feedback", []).append({"item_id": old["item_id"], "reason": old["reason"]})
                    continue
                if old and old.get("a_supplements"):
                    preserve_disclosed_scope(old, item)
                    item["a_supplements"] = deepcopy(old["a_supplements"])
                    for record in old["source_records"]:
                        if record["provenance"] == "a_posthoc_supplement" and record not in item["source_records"]:
                            item["source_records"].append(deepcopy(record))
                    item["required_source_refs"] = sorted(set(item["required_source_refs"]) | set(old["required_source_refs"]))
                item["registration_batch_id"] = batch_id
                if per_item:
                    item["registration_delivery_revision"] = len(parent["revisions"])
                item["registration_revision"] = (old or {}).get("registration_revision", 0) + 1
                current["items"][item["id"]] = item
                if _admit_bounded_scope_material(current, item):
                    continue
                for gap in item["gaps"]:
                    if gap.get("kind") in {"registration_missing", "scope_unclear"}:
                        needs_c = True
                        c_material_roots.add(item["id"])
                        requested_refs.update(gap.get("source_refs") or [])
                try:
                    _necessary_registration_items(item, registered["items"], prior_targets=prior_targets)
                    confirmed_prior_links.update(target for target in item.get("supports_core_ids", []) if target in prior_targets)
                except ValueError as exc:
                    item.update(state="registration_blocked", reason=str(exc))
                    needs_c = True
                    parent["previous"].setdefault("platform_feedback", []).append({"item_id": item["item_id"], "reason": str(exc)})
                    continue
                core_gaps = [gap for gap in item["gaps"] if gap.get("kind") == "core_source_unclear"]
                if core_gaps and item["importance"] in {"core", "undetermined"} and not item.get("a_supplements"):
                    try:
                        unread = _unread_item_sources(item, packet, payload, registration_items=registered["items"], prior_targets=prior_targets)
                        background_unread = _pending_c_background_sources(item, packet, payload,
                            registered["context_requests"], registration_items=registered["items"], prior_targets=prior_targets)
                        unread = sorted(set(unread) | set(background_unread))
                    except ValueError as exc:
                        item.update(state="registration_blocked", reason=str(exc))
                        needs_c = True
                        parent["previous"].setdefault("platform_feedback", []).append({"item_id": item["item_id"], "reason": str(exc)})
                        continue
                    if unread:
                        needs_c = True
                        c_material_roots.add(item["id"])
                        requested_refs.update(unread)
                        reason = ("本条或明确必要依赖背景未齐，已有已定位材料待C读取，A暂缓；补齐后仍来源不明再单独请写作员"
                                  if background_unread else "本条必要原答已定位但尚未交付，先补C登记；补齐后仍来源不明再单独请写作员")
                        _event(current, reason, stage="registration")
                    else:
                        request = supplement_request(item, packet)
                        key = request["supplement_id"]
                        pending = any(row.get("item_id") == item["id"]
                                      and row["state"] not in {"completed", "not_needed_after_c"}
                                      for row in current["supplements"].values())
                        if not pending:
                            current["supplements"].setdefault(key, {"id": key, "item_id": item["id"], "request": request,
                                "stage_parent_id": request["stage_parent_id"],
                                "state": "queued", "attempts": 0, "cycle_attempts": 0, "next_run_at": 0})
                elif not item["gaps"] or can_split_meaning(item):
                    _admit(current, item)
                    if item.get("state") == "registration_blocked" or item.get("pending_scope"):
                        needs_c = True
                        if item.get("state") != "capacity_blocked":
                            c_material_roots.add(item["id"])
                        parent["previous"].setdefault("platform_feedback", []).append({"item_id": item["item_id"], "reason": item["reason"]})
            # question_keys describes only this round's request. Keep the
            # declared material of unfinished C work explicitly, including its
            # same-parent necessary dependencies, before checking progress.
            known_refs = {unit["ref"] for unit in registration_sources(packet)}
            for item in registered["items"]:
                if item["id"] not in c_material_roots:
                    continue
                current_item = current["items"][item["id"]]
                try:
                    necessary = _necessary_registration_items(current_item, registered["items"], prior_targets=prior_targets)
                    required = {ref for row in necessary for ref in row.get("required_source_refs", [])}
                    required.update(ref for row in necessary for gap in row.get("gaps", []) for ref in gap.get("source_refs", []))
                    if required - known_refs:
                        raise ValueError("本条必要原答编号不在冻结材料中，保留原登记，不能猜测或替换来源")
                    requested_refs.update(required)
                except ValueError as exc:
                    current_item.update(state="registration_blocked", reason=str(exc))
                    feedback = {"item_id": current_item["item_id"], "reason": str(exc)}
                    records = parent["previous"].setdefault("platform_feedback", [])
                    if feedback not in records:
                        records.append(feedback)
            for row in registered["coverage"]:
                if per_item:
                    # Coverage is cumulative for accepted siblings, rather
                    # than the last correction response's subset of C IDs.
                    ids = sorted({item["item_id"] for item in current["items"].values() if row["fragment_id"] in item["fragment_ids"]})
                    current["coverage"][row["fragment_id"]] = ({"fragment_id": row["fragment_id"], "disposition": "registered", "item_ids": ids}
                                                                if ids else deepcopy(row))
                else:
                    current["coverage"][row["fragment_id"]] = row
            requests = registered["context_requests"]
            requests["source_refs"] = sorted(requested_refs | set(requests.get("source_refs") or []))
            signature = fingerprint({"requests": requests, "gaps": [item["gaps"] for item in registered["items"]],
                                     "feedback": parent["previous"].get("platform_feedback")})
            no_progress = parent.get("gap_signature") == signature
            parent.update(requested=requests, gap_signature=signature)
            if per_item:
                _finish_registration_items(current, parent, registered, call)
            elif needs_c:
                _fail_parent(current, "registrations", [batch_id], "登记仍需补齐材料或背景", retryable=not no_progress)
            else:
                parent["state"] = "completed"
            message = ("本批登记已保存，已有冻结统计说明已关联；完整合格条目可独立进入核验"
                       if any(STATISTICS_METADATA_REF in item["required_source_refs"] for item in registered["items"])
                       else "本批登记已保存；完整合格条目可独立进入核验")
            reused = sum(item.get("reuse_frozen_registration") is True for item in value.get("items", []) if isinstance(item, dict))
            if reused:
                message += f"；已沿用{reused}条原冻结登记，仅补齐未完成项"
            _event(current, message, stage="registration")
            if confirmed_prior_links:
                _event(current, "已按本次C实际收到的历史登记索引确认跨批关联；既有核验任务和材料保持固定", stage="registration")
            if any(item.get("verification_notes") for item in registered["items"]):
                _event(current, "登记备注已保存；材料齐备时随固定任务交核验员，解释和措辞事项本身不触发补材料", stage="registration")
            _consume(current, "registrations", [batch_id])
            _refresh_supplement_gates(current)
        try:
            _mutate(store, identifier, save, token=token)
        except FrozenRegistrationConflict as exc:
            def frozen_rejected(current):
                parent = current["registrations"][batch_id]
                parent["previous"] = registration_frozen_feedback(value, current["body"], parent["owner_ids"], packet,
                    registered_items=list(current["items"].values()), registration_batch_id=batch_id,
                    delivered_refs=delivered_refs, previous=parent["previous"], conflict=exc, **_protocol_options(current))
                _consume(current, "registrations", [batch_id])
                _fail_parent(current, "registrations", [batch_id], str(exc), retryable=True)
                event = {"at": now(), "stage": "registration", "status": "warning",
                    "message": "本批C草稿未接受；条目" + exc.item_id + "的冻结字段冲突（" + "、".join(exc.fields)
                    + "）：" + str(exc) + "。完整未接受草稿已保留，原任务及有效结果不变"}
                current["events"].append(event)
                return event
            saved, event = _mutate(store, identifier, frozen_rejected, token=token)
            # Announce persisted feedback only after the transaction wrote it.
            operator = bind_runtime_operator(saved.get("owner_name") or "后台任务")
            try:
                runtime_log("报告核验", "warning", event["message"], run_id=identifier, stage=event["stage"])
            finally:
                reset_runtime_operator(operator)
    except (ValueError, CapacityBlocked) as exc:
        def fail(current):
            _consume(current, "registrations", [batch_id])
            _fail_parent(current, "registrations", [batch_id], str(exc), retryable=not isinstance(exc, CapacityBlocked))
        _mutate(store, identifier, fail, token=token)


async def _supplement_step(identifier, token, key, *, store, collect, get_key):
    if not _mutate(store, identifier, lambda current: _supplement_gate(current, key), token=token)[1]:
        return
    job = store.read(identifier)
    parent = job["supplements"][key]
    route = job["routes"]["supplement"]
    try:
        value = await _invoke(identifier, token, "supplements", [key], "supplement",
            request_messages(job["prompts"]["supplement"], parent["request"], SUPPLEMENT_FORMAT), route,
            store=store, collect=collect, get_key=get_key, pre_dispatch=lambda current: _supplement_gate(current, key))
        if value is None:
            return
        def save(current):
            supplement = current["supplements"][key]
            item = current["items"][supplement["item_id"]]
            revised = apply_supplement(item, supplement["request"], value, validate_frozen(current["frozen"]))
            current["items"][item["id"]] = revised
            supplement.update(state="completed", response=deepcopy(value))
            if value["disclosure_status"] == "provided":
                batch = current["registrations"][item["registration_batch_id"]]
                batch["requested"]["source_refs"] = sorted(set(batch["requested"].get("source_refs") or []) | set(revised["required_source_refs"]))
                batch["state"] = "queued" if batch["cycle_attempts"] < config.REPORT_AUDIT_MAX_ATTEMPTS else "interrupted"
                if uses_item_acceptance(current.get("protocol_contract")):
                    _open_item_correction(current, revised, "A事后补充已保存，仅此条需C独立确认")
                    batch["state"] = "queued" if any(row["total_attempts"] < 3 for row in _registration_targets(current, batch)) else "interrupted"
                batch["previous"]["a_posthoc_supplements"] = deepcopy(revised["a_supplements"])
                revised["state"] = "registration_pending"
            else:
                revised.update(state="unverifiable", reason=value.get("unavailable_reason") or "核心来源未能明确提供")
            _event(current, "核心来源说明已保存为事后补充，原句和原引用保持固定", stage="supplement")
            _consume(current, "supplements", [key])
        _mutate(store, identifier, save, token=token)
    except (ValueError, CapacityBlocked) as exc:
        def fail(current):
            _consume(current, "supplements", [key])
            _fail_parent(current, "supplements", [key], str(exc), retryable=not isinstance(exc, CapacityBlocked))
        _mutate(store, identifier, fail, token=token)


async def _b_step(identifier, token, batch, *, store, collect, get_key):
    job = store.read(identifier)
    task_ids = batch["task_ids"]
    phase = job["tasks"][task_ids[0]]["snapshot"]["stage"]
    try:
        value = await _invoke(identifier, token, "tasks", task_ids, phase, batch["messages"], batch["route"],
                              store=store, collect=collect, get_key=get_key)
    except CapacityBlocked as exc:
        def block(current):
            for key in task_ids:
                current["tasks"][key].update(state="execution_blocked", reason=str(exc))
        _mutate(store, identifier, block, token=token)
        return
    if value is None:
        return
    _apply_b_response(identifier, token, task_ids, value, store=store)


def _b_delivery_evidence(job, task_ids):
    """Prove omissions from the recorded B request, never from B's prose.

    Unknown or inconsistent delivery records are not positive defect evidence.
    Necessary refs come from this exact frozen task, including its own slice;
    another task's material is never treated as required for this task.
    """
    call = next((row for row in reversed(job["calls"]) if row.get("collection") == "tasks"
                 and row.get("parent_ids") == list(task_ids) and row.get("state") == "received"), None)
    if not call or not isinstance(call.get("transport_completion"), dict) or call["transport_completion"].get("verified") is not True:
        return {}
    def unique_fields(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("发送包字段重复，不能证明交付缺陷")
            result[key] = value
        return result
    try:
        if fingerprint(call["request"]) != call.get("request_hash"):
            return {}
        payload = json.loads(call["request"][1]["content"], object_pairs_hook=unique_fields)
        if not isinstance(payload, dict) or payload.get("protocol") != job.get("protocol", TARGET_PROTOCOL):
            return {}
        pool = {"source_units": payload["source_pool"]}
        if "source_pool_format" in payload:
            pool.update(source_unit_format=payload["source_pool_format"],
                        source_unit_columns=payload.get("source_pool_columns"),
                        source_unit_question_contexts=payload.get("source_pool_question_contexts"))
        delivered = decode_registration_sources(pool)
        if not isinstance(delivered, list) or any(not isinstance(unit, dict) or not isinstance(unit.get("ref"), str)
                                                 for unit in delivered):
            return {}
        delivered_refs = {unit["ref"] for unit in delivered}
        if len(delivered_refs) != len(delivered):
            return {}
        packet = validate_frozen(job["frozen"])
        units = registration_sources(packet)
        catalog = {unit["ref"]: unit for unit in units}
        if len(catalog) != len(units) or not isinstance(payload.get("tasks"), list):
            return {}
        targets = payload["tasks"]
        if any(not isinstance(target, dict) for target in targets):
            return {}
        output = {}
        for key in task_ids:
            task = job["tasks"][key]
            snapshot = validate_snapshot(task)
            matches = [target for target in targets if target.get("task_id") == key]
            if len(matches) != 1:
                continue
            expected_target = {k: v for k, v in snapshot.items() if k not in {"sources", "route"}}
            expected_target["task_snapshot_hash"] = task["snapshot_hash"]
            actual_target = {k: v for k, v in matches[0].items() if k != "response_validation_feedback"}
            if actual_target != expected_target:
                continue
            missing = sorted(unit["ref"] for unit in snapshot["sources"]
                             if unit["ref"] not in delivered_refs and catalog.get(unit["ref"]) == unit)
            if missing:
                output[key] = {"task_snapshot_hash": task["snapshot_hash"], "request_hash": call["request_hash"],
                               "logical_id": call["logical_id"], "missing_source_refs": missing}
        return output
    except (KeyError, TypeError, ValueError, IndexError):
        return {}


def _apply_b_response(identifier, token, task_ids, value, *, store):
    """Replay a durable received response before any scheduling/repacking."""
    job = store.read(identifier)
    phase = job["tasks"][task_ids[0]]["snapshot"]["stage"]
    if any(job["tasks"][key]["snapshot"].get("stage_contract_hash") != stage_contract(phase, **_protocol_options(job)) for key in task_ids):
        def incompatible(current):
            for key in task_ids:
                if current["tasks"][key]["state"] not in TERMINAL_TASKS:
                    current["tasks"][key].update(state="execution_blocked", reason="已保存响应对应旧固定规则，当前不能换规则解释或重跑")
            for call in current["calls"]:
                if call["state"] == "received" and call.get("collection") == "tasks" and call["parent_ids"] == list(task_ids):
                    call["state"] = "compatibility_blocked"
        _mutate(store, identifier, incompatible, token=token)
        return
    try:
        rows = value.get("results") if isinstance(value, dict) else None
        evidence = _b_delivery_evidence(job, task_ids) if isinstance(rows, list) and any(
            isinstance(row, dict) and row.get("execution_status") == "unverifiable" for row in rows) else {}
        valid, errors = bind_results(value, [job["tasks"][key] for key in task_ids], delivery_evidence=evidence)
    except ValueError as exc:
        valid, errors = {}, {key: str(exc) for key in task_ids}
    def save(current):
        for key, result in valid.items():
            task = current["tasks"][key]
            if task["state"] in TERMINAL_TASKS:
                continue
            task.update(result=result, state=result["execution_status"], completed_at=now())
        for key, error in errors.items():
            task = current["tasks"][key]
            if task["state"] in TERMINAL_TASKS:
                continue
            task["validation_feedback"] = {"kind": "result_validation", "task_id": key,
                "task_snapshot_hash": task["snapshot_hash"], "reason": error}
            _fail_parent(current, "tasks", [key], error, retryable=True)
            if len(task_ids) > 1:
                current["tasks"][key]["retry_batch_limit"] = max(1, len(task_ids) // 2)
        for item_id in {current["tasks"][key]["snapshot"]["item_id"] for key in task_ids}:
            item = current["items"][item_id]
            scope = [current["tasks"][key] for key in item.get("frozen_task_ids", [])
                     if current["tasks"][key]["snapshot"]["stage"] == "scope"]
            if scope and all(task["state"] in TERMINAL_TASKS for task in scope) and not item.get("scope_result", {}).get("complete"):
                item["scope_result"] = {**aggregate_scope(scope), "stage_contract_hash": stage_contract("scope", **_protocol_options(current)),
                    "task_snapshot_hashes": {task["id"]: task["snapshot_hash"] for task in scope}, "aggregated_at": now()}
        message = (f"本批已保存{len(valid)}项有效返回；{len(errors)}项返回未通过校验，后续仅向原固定任务反馈填写问题"
                   if errors else "本批独立有效结果已保存，只恢复未完成的固定任务")
        _event(current, message, stage=phase)
        _consume(current, "tasks", task_ids)
    _mutate(store, identifier, save, token=token)


def _eligible(parent):
    return parent["state"] in {"queued", "waiting_retry"} and parent.get("next_run_at", 0) <= _timestamp()


def job_view(job):
    items = []
    tiers = {name: {"registered": 0, "completed": 0, "unverifiable": 0, "unfinished": 0, "uncertain": 0} for name in ("core", "supplementary", "undetermined")}
    for item in job["items"].values():
        row = deepcopy(item)
        tasks = [job["tasks"][key] for key in item.get("frozen_task_ids", [])]
        results = [deepcopy(task["result"]) for task in tasks if task.get("result")]
        scope_tasks = [task for task in tasks if task["snapshot"]["stage"] == "scope"]
        compatible_scope = all(task["snapshot"].get("stage_contract_hash") == stage_contract("scope", **_protocol_options(job)) for task in scope_tasks)
        row["scope_result"] = (deepcopy(item["scope_result"]) if item.get("scope_result") else
            aggregate_scope(scope_tasks) if scope_tasks and compatible_scope else
            {"complete": False, "status": "compatibility_blocked", "precision": "rough", "reason": "旧范围规则与当前版本不兼容，原始结果保留"}
            if scope_tasks else None)
        if scope_tasks and not compatible_scope and not item.get("scope_result", {}).get("complete"):
            state = "execution_blocked"
            row["reason"] = row["scope_result"]["reason"]
        elif item.get("pending_scope"):
            state = item.get("state", "registration_blocked")
        elif any(task["state"] == "unverifiable" for task in tasks) or item.get("state") == "unverifiable":
            state = "unverifiable"
        elif item.get("frozen_at") and not item.get("pending_scope") and all(task["state"] == "completed" for task in tasks):
            state = "completed"
        elif any(task["state"] == "running" for task in tasks):
            state = "running"
        elif any(task["state"] in {"interrupted", "capacity_blocked", "execution_blocked"} for task in tasks):
            state = next(task["state"] for task in tasks if task["state"] in {"interrupted", "capacity_blocked", "execution_blocked"})
        else:
            state = item.get("state", "registration_pending")
        row.update(state=state, results=results)
        if range_rule(job.get("protocol_contract")):
            local_results = [entry.get("result") or {} for entry in item.get("local_results", [])]
            check_source = row.get("scope_result") or next((result for result in reversed(local_results) if "range_check" in result), {})
            row["range_check"] = deepcopy(check_source.get("range_check"))
            row["comparison_result"] = deepcopy(check_source.get("comparison_result"))
            row["objective_results"] = deepcopy([entry for entry in item.get("local_results", []) if entry.get("kind") == "quantity"])
            row["meaning_results"] = [deepcopy(task["result"]) for task in tasks if task["snapshot"]["stage"] == "meaning" and task.get("result")]
        row["execution_details"] = [{"task_id": task["id"], "state": task["state"], "stage": task["snapshot"]["stage"],
                                     "reason": task.get("reason", "")} for task in tasks]
        if item.get("pending_scope"):
            row["execution_details"].append({"task_id": None, "state": "registration_blocked", "stage": "scope",
                                             "reason": item.get("pending_scope_reason", "数量范围尚未完成准入")})
        reasons = [task.get("reason") for task in tasks if task.get("reason") and task["state"] != "completed"]
        if reasons:
            row["reason"] = "；".join(dict.fromkeys(reasons))
        source_pool = {}
        for task in tasks:
            for record in task["snapshot"].get("source_records", []):
                if record not in row.setdefault("source_records", []):
                    row["source_records"].append(deepcopy(record))
            for unit in task["snapshot"]["sources"]:
                source_pool[unit["ref"]] = deepcopy(unit)
        row["sources"] = list(source_pool.values())
        tier = tiers[item["importance"]]
        tier["registered"] += 1
        tier["completed" if state == "completed" else "unverifiable" if state == "unverifiable" else "unfinished"] += 1
        if any(result.get("verdict") == "uncertain" for result in results) or (row.get("scope_result") or {}).get("verdict") == "uncertain":
            tier["uncertain"] += 1
        items.append(row)
    blocks = fragments(job["body"])
    registration_complete = (len(job["coverage"]) == len(blocks) and
                             all(parent["state"] == "completed" for parent in job["registrations"].values()))
    if uses_item_acceptance(job.get("protocol_contract")) and any(row["state"] == "pending" for row in job["registration_item_budgets"].values()):
        registration_complete = False
    return {"protocol": job["protocol"],
            **({"protocol_contract": deepcopy(job["protocol_contract"]), "audit_features": deepcopy(job["audit_features"]),
                "range_acceptance": range_acceptance_gate(enabled=job["audit_features"]["range_enabled"])}
               if range_rule(job.get("protocol_contract")) else {}), "job_id": job["id"], "revision": job["revision"], "body_hash": job["body_hash"],
            **({"audit_revision_id": job["locator"]["audit_revision_id"]} if job["locator"].get("audit_revision_id") else {}),
            "version": job["locator"]["version"], "offset_unit": "unicode_codepoints", "status": job["state"], "reason": job["reason"], "items": items,
            "tiers": tiers, "registration_complete": registration_complete, "registered_fragments": len(job["coverage"]),
            **({"registration_gaps": [deepcopy(row) for row in job["registration_item_budgets"].values() if row["state"] == "pending"]}
               if uses_item_acceptance(job.get("protocol_contract")) else {}),
            "total_fragments": len(blocks) if registration_complete else None, "usage": summary(job["ledger"], job["calls"]),
            "queue_wait_seconds": sum(call.get("queue_wait_seconds", 0) for call in job["calls"]),
            **({"comparison_validation": deepcopy(job["comparison_validation"])} if "comparison_validation" in job else {}),
            "comparison_complete": (job.get("comparison_validation") or {}).get("status") in {"passed", "needs_review", "not_applicable"},
            "created_at": job["created_at"], "body_readable_at": job["body_readable_at"], "updated_at": job["updated_at"],
            "postwrite_elapsed_seconds": elapsed_between(job["body_readable_at"], job.get("execution_ended_at") or now()),
            "timing_notice": "活动耗时可并发，不等于总经过时间；缺失的计时和用量单独保留为未知。",
            "events": deepcopy(job["events"]), "notice": "仅核来源、原意和数量范围；不自动修改报告正文。"}


def authorize_job(identifier, login, *, write=False, store=None):
    try:
        job = (store or JobStore()).read(identifier)
    except ValueError as exc:
        raise HTTPException(400, "核验任务编号无效") from exc
    if not job or job.get("record_type") != "job":
        raise HTTPException(404, "核验任务不存在或无权访问")
    require_record(job, login, write=write)
    require_permission(login, "survey", write=write)
    _require_binding(job, login, write=write)
    _guard(job)
    return job


def _resume_routes(job, routes):
    """Completed upstream stages cannot invalidate already frozen B work."""
    registration_complete = (
        set(job["coverage"]) == {block["id"] for block in fragments(job["body"])}
        and all(parent["state"] == "completed" for parent in job["registrations"].values())
    )
    upstream_complete = registration_complete and all(
        parent["state"] in {"completed", "not_needed_after_c"} for parent in job["supplements"].values()
    )
    return {phase: route for phase, route in routes.items()
            if not upstream_complete or phase not in {"registration", "supplement"}}


def _retry_complete_registration_admission(job):
    """Recheck complete accepted C after numeric/serialization fixes, no LLM."""
    changed = set()
    for item in job["items"].values():
        if _admit_bounded_scope_material(job, item):
            changed.add(item["registration_batch_id"])
            continue
        numeric_block = (item.get("state") == "registration_blocked"
            and item.get("reason") == "范围或主次判断缺必要群体、分母及比较范围"
            and item.get("registration_contract") == REGISTRATION_CONTRACT
            and item.get("kind") != "quantity" and not item.get("quantity")
            and not set(item.get("required_checks") or []) & {"quantity", "scope"})
        capacity_block = (item.get("state") == "capacity_blocked"
            and item.get("reason") == "完整任务超过已验证安全容量；没有裁剪原文"
            and item.get("registration_contract") == REGISTRATION_CONTRACT)
        if (not (numeric_block or capacity_block) or item.get("frozen_at") or item.get("gaps")
                or item.get("context_complete") is not True
                or item.get("pending_scope")):
            continue
        try:
            payload = _accepted_item_delivery(job, item)
        except ValueError:
            continue
        delivered = {unit["ref"] for unit in decode_registration_sources(payload)}
        if set(item.get("required_source_refs", [])) - delivered:
            continue
        _admit(job, item)
        if item.get("state") not in {"registration_blocked", "capacity_blocked"}:
            changed.add(item["registration_batch_id"])
    for batch_id in changed:
        parent = job["registrations"][batch_id]
        if not parent.get("revisions"):
            continue
        last = parent["revisions"][-1]
        if any(last.get("context_requests", {}).get(key) for key in ("source_refs", "question_keys", "fragment_ids")):
            continue
        rows = [row for row in job["items"].values() if row.get("registration_batch_id") == batch_id]
        if any((row.get("gaps") or row.get("context_complete") is not True)
               and not (row.get("platform_bounded_scope_material") and row.get("frozen_at"))
               or row.get("pending_scope") or row.get("state") in {"registration_blocked", "registration_pending"} for row in rows):
            continue
        if uses_item_acceptance(job.get("protocol_contract")) and _registration_targets(job, parent):
            continue
        parent.update(state="completed", reason="")
        _event(job, "已按原完整材料恢复未交B的登记；原有口径说明、已接受C记录和既有B任务保持不变，未再次请求C",
               stage="registration")


def continue_job(identifier, login, request, *, store=None):
    store = store or JobStore()
    current = authorize_job(identifier, login, write=True, store=store)
    if not request.idempotency_key:
        raise ValueError("继续核验必须提供本次操作编号")
    if _resume_must_wait(store, current):
        return job_view(current)
    if request.idempotency_key in current["resume_keys"] or current["state"] in ACTIVE or current["state"] == "ended":
        return job_view(current)
    if request.expected_revision is not None and request.expected_revision != current["revision"]:
        from app.storage.report_audit_jobs import RevisionConflict
        raise RevisionConflict("核验进度已更新，请刷新后重试")
    key = require_background_llm_api_key(login)
    # Preflight before clearing the credential block. A route failure must not
    # accidentally unlock other jobs sharing this account.
    routes = current["routes"]
    if len(routes) != 4 and not current["calls"] and not current["tasks"]:
        routes = {phase: route_for(phase) for phase in ("registration", "supplement", "meaning", "scope")}
    for phase, route in _resume_routes(current, routes).items():
        validate_route_compatibility(phase, route)
    slots = store.read(_SLOTS_ID)
    account = fingerprint(key)
    observed_block = deepcopy((slots or {}).get("account_blocks", {}).get(account))
    def resume(job):
        if _resume_must_wait(store, job):
            return
        if request.idempotency_key in job["resume_keys"] or job["state"] in ACTIVE:
            return
        if job["state"] == "ended":
            return
        if len(job["routes"]) != 4 and not job["calls"] and not job["tasks"]:
            job["routes"] = {phase: route_for(phase) for phase in ("registration", "supplement", "meaning", "scope")}
        for phase, route in _resume_routes(job, job["routes"]).items():
            validate_route_compatibility(phase, route)
        require_background_llm_api_key(login)
        job["resume_keys"].append(request.idempotency_key)
        job.update(cycle=job["cycle"] + 1, state="queued", reason="", stop_requested=False)
        job.pop("execution_ended_at", None)
        for name in ("registrations", "supplements", "tasks"):
            for parent in job[name].values():
                if parent["state"] in {"interrupted", "waiting_retry", "queued"}:
                    parent.update(state="queued", cycle_attempts=0, next_run_at=0)
        _retry_complete_registration_admission(job)
        _event(job, "正在恢复原版本的未完成项，已完成任务保持不变", stage="resume")
        return True
    updated, resumed = _mutate(store, identifier, resume, expected_revision=request.expected_revision, allow_capability_bootstrap=True)
    if not resumed:
        return job_view(updated)
    # A rejected or unsaved resume must never unlock other jobs on the account.
    # Keep a newer fault even when the original resume was durably committed.
    def clear_observed_block(record):
        blocks = record.setdefault("account_blocks", {})
        current = blocks.get(account)
        if current != observed_block:
            return current is None
        blocks.pop(account, None)
        return True
    try:
        unlocked = store.mutate(_SLOTS_ID, clear_observed_block)[1] if store.read(_SLOTS_ID) else True
        reason = "恢复期间同一模型账号出现新的故障记录，仍暂停新增请求；请查看服务状态后继续"
    except OSError:
        unlocked = False
        reason = "恢复状态已保存，但模型账号的故障暂停标记尚未可靠解除，仍暂停新增请求；请检查存储后继续"
    if not unlocked:
        def retain_block(job):
            job.update(state="blocked", reason=reason, stop_requested=True)
            _event(job, reason, stage="resume", status="warning")
        updated, _ = _mutate(store, identifier, retain_block)
    return job_view(updated)


def stop_job(identifier, login, *, store=None):
    store = store or JobStore()
    current = authorize_job(identifier, login, write=True, store=store)
    if current["state"] not in ACTIVE:
        return job_view(current)
    def stop(job):
        if job["state"] not in ACTIVE:
            return
        job.update(stop_requested=True, state="cancelled", reason="已停止安排新核验请求；在途请求可能仍在完成")
        _event(job, job["reason"], stage="stop", status="warning")
    updated, _ = _mutate(store, identifier, stop)
    return job_view(updated)


async def run_job(identifier, *, store=None, collect=None, get_key=None, publish=None):
    store, collect = store or JobStore(), collect or collect_chat_completion
    get_key = get_key or require_background_llm_api_key
    if _audit_paused():
        return
    token = claim_job(identifier, store=store)
    if not token:
        return
    execution_key = (str(store.root.resolve()), identifier)
    execution = {"task": asyncio.current_task(), "token": token, "halted": False,
                 "storage_failed": False, "owner": "后台任务"}
    _EXECUTIONS[execution_key] = execution
    _sync_personal_usage(store, identifier)
    storage_reason = "核验存储连续续租失败，已暂停新增请求；在途结果尽量保存，请检查存储后继续"
    def storage_pause(job):
        if job["state"] != "cancelled" and (job["state"] != "blocked" or job["reason"] != storage_reason):
            job.update(state="blocked", stop_requested=True, reason=storage_reason)
            _event(job, storage_reason, stage="lease", status="error")
    def cancel_execution(job):
        if job["state"] in ACTIVE:
            job.update(state="running", reason="核验执行器已中断；保留原任务和未知记录，重启后自动继续")
            _event(job, job["reason"], stage="recovery", status="warning")
    def begin_shutdown():
        execution["halted"] = True
        if "shutdown_deadline" not in execution:
            execution["shutdown_deadline"] = asyncio.get_running_loop().time() + config.REPORT_AUDIT_SHUTDOWN_GRACE_SECONDS
        if not execution.get("shutdown_recorded"):
            execution["shutdown_recorded"] = True
            with suppress(OSError, ValueError):
                _mutate(store, identifier, cancel_execution, token=token)
    def lease_log(level, message, **fields):
        operator = bind_runtime_operator(execution["owner"])
        try:
            runtime_log("报告核验", level, message, run_id=identifier, stage="lease", **fields)
        finally:
            reset_runtime_operator(operator)
    async def heartbeat():
        failures = 0
        while True:
            await asyncio.sleep(max(1, config.REPORT_AUDIT_LEASE_SECONDS / 3))
            try:
                def renew(job):
                    job["lease"].update(expires_at=_timestamp() + config.REPORT_AUDIT_LEASE_SECONDS)
                    if execution["storage_failed"]:
                        storage_pause(job)
                _mutate(store, identifier, renew, token=token)
            except OSError:
                failures += 1
                if failures >= 3:
                    execution.update(halted=True, storage_failed=True)
                if failures in {1, 3}:
                    lease_log("error" if failures >= 3 else "warning",
                              storage_reason if failures >= 3 else "核验续租暂时失败，将继续重试；原在途请求保留",
                              attempt=failures)
            else:
                if failures and not execution["storage_failed"]:
                    lease_log("progress", "核验租约续期已恢复，原在途请求继续保存，未重复派发")
                failures = 0
    pulse = asyncio.create_task(heartbeat())
    work = []
    group = None
    async def step(coroutine):
        try:
            return await coroutine
        except BaseException:
            execution["halted"] = True
            raise
    async def wait_steps(group):
        try:
            # wait leaves the actual work alive when this executor is
            # cancelled, without leaving a cancelled shield wrapper behind.
            await asyncio.wait({group})
            return group.result()
        except asyncio.CancelledError:
            begin_shutdown()
            # A second cancellation cannot restart the clock. asyncio.wait,
            # unlike wait_for, never waits indefinitely for child cancellation.
            while not group.done():
                remaining = execution["shutdown_deadline"] - asyncio.get_running_loop().time()
                if remaining <= 0:
                    break
                try:
                    await asyncio.wait({group}, timeout=remaining)
                except asyncio.CancelledError:
                    continue
            if not group.done():
                group.cancel()
            # A transport may ignore cancellation. Fence its eventual writes
            # in settle, and observe the detached gather's exception when done.
            group.add_done_callback(lambda completed: None if completed.cancelled() else completed.exception())
            raise
    try:
        while True:
            if pulse.done():
                raise StorageFailure("核验租约续期失败，停止新增模型请求") from pulse.exception()
            job = store.read(identifier)
            execution["owner"] = job.get("owner_name") or "后台任务"
            if _audit_paused():
                break
            if job["stop_requested"] or job["state"] == "blocked" or execution["halted"]:
                break
            if any(item.get("kind") == "quantity" and not item.get("frozen_at") and item.get("gaps")
                   for item in job["items"].values()):
                job, completed_local = _mutate(store, identifier, _complete_registered_objective_quantities, token=token)
                if completed_local and publish:
                    await publish(job)
                if job["stop_requested"] or job["state"] == "blocked":
                    break
            received = next((call for call in job["calls"]
                             if call["state"] == "received" and call.get("collection") == "tasks"), None)
            if received:
                if _transport_completion(job, received["logical_id"], received["route"]):
                    _apply_b_response(identifier, token, received["parent_ids"], _b_response_value(received["response"]), store=store)
                else:
                    _reject_cached_transport(identifier, token, received, store=store)
                continue
            options = {"store": store, "collect": collect, "get_key": get_key}
            work = []
            if any(parent["state"] in {"queued", "waiting_retry"} for parent in job["supplements"].values()):
                job = _mutate(store, identifier, _refresh_supplement_gates, token=token)[0]
            # Only this A item's actual missing delivery defers it to C.
            supplement = next((key for key, parent in job["supplements"].items()
                               if _eligible(parent) and parent.get("dispatch_gate") == "ready"), None)
            registration = next((key for key, parent in job["registrations"].items() if _eligible(parent)), None)
            if supplement:
                work.append(_supplement_step(identifier, token, supplement, **options))
            elif registration:
                work.append(_registration_step(identifier, token, registration, **options))
            for phase in ("meaning", "scope"):
                ready = [task for task in job["tasks"].values() if task["snapshot"]["stage"] == phase and _eligible(task)]
                if not ready:
                    continue
                batches, blocked = pack_tasks(ready, job["prompts"]["verifier"], job["routes"][phase])
                if blocked:
                    def mark(current):
                        for row in blocked:
                            current["tasks"][row["task_id"]].update(state="capacity_blocked", reason=row["reason"])
                    _mutate(store, identifier, mark, token=token)
                for batch in batches:
                    if len(work) >= config.REPORT_AUDIT_REPORT_CONCURRENCY:
                        break
                    work.append(_b_step(identifier, token, batch, **options))
            if not work:
                waiting = [parent for name in ("registrations", "supplements", "tasks") for parent in job[name].values()
                           if parent["state"] == "waiting_retry"
                           and (name != "supplements" or parent.get("dispatch_gate") == "ready")]
                if waiting:
                    await asyncio.sleep(min(1, max(0.05, min(parent.get("next_run_at", 0) for parent in waiting) - _timestamp())))
                    continue
                break
            group = asyncio.gather(*(step(coroutine) for coroutine in work), return_exceptions=True)
            work = []
            outcomes = await wait_steps(group)
            failure = next((result for result in outcomes if isinstance(result, Exception)), None)
            if failure is not None:
                raise failure
            if any(isinstance(result, asyncio.CancelledError) for result in outcomes):
                execution["halted"] = True
                if not execution["storage_failed"] and not store.read(identifier)["stop_requested"]:
                    # A cancelled child can represent a crash after durable
                    # receipt, rather than a user stop. Preserve the active
                    # recovery state and propagate only after peers drain.
                    execution["recoverable_interruption"] = True
                    raise asyncio.CancelledError()
            if publish:
                await publish(store.read(identifier))
        def finish(current):
            if execution["storage_failed"]:
                storage_pause(current)
            if _audit_paused() and current["state"] not in {"cancelled", "blocked"}:
                current.update(state="queued", reason="管理员已暂停新增核验请求；在途结果已保留，等待明确恢复")
                return
            view = job_view(current)
            unfinished = sum(tier["unfinished"] for tier in view["tiers"].values())
            if current["state"] not in {"cancelled", "blocked"}:
                current["state"] = "ended" if view["registration_complete"] and view["comparison_complete"] and not unfinished else "partial"
                current["reason"] = ("核验已结束，无法核对项请查看具体原因" if current["state"] == "ended" else "仍有登记或执行未完成项，请查看原因")
                if not view["comparison_complete"]:
                    current["reason"] = "量表比较校验尚未完成；已完成的来源、原意和范围结果保留，请查看比较依据或执行原因"
                _event(current, current["reason"], stage="ended", status="success" if current["state"] == "ended" else "warning")
            current["execution_ended_at"] = now()
        _mutate(store, identifier, finish, token=token)
        if publish:
            await publish(store.read(identifier))
    except asyncio.CancelledError:
        begin_shutdown()
        raise
    except Exception as exc:
        def failed(job):
            if job["state"] != "cancelled":
                if execution["storage_failed"]:
                    storage_pause(job)
                else:
                    job.update(state="blocked", reason="核验执行或保存尚未可靠完成，请检查记录后继续")
                    _event(job, job["reason"], stage="blocked", status="error", error_type=type(exc).__name__)
        with suppress(OSError, ValueError):
            _mutate(store, identifier, failed, token=token)
    finally:
        try:
            for coroutine in work:
                coroutine.close()
            pulse.cancel()
            def settle(job):
                # Drained steps retain their receipts. Past the shutdown
                # deadline a missing terminal proof stays unknown, never zero.
                for row in job["ledger"]:
                    if row["status"] == "started":
                        row.update(status="unknown", usage_complete=False,
                                   reason="本地执行已收尾，响应或最终用量尚未确认")
                for call in job["calls"]:
                    if call["state"] == "dispatching":
                        call.update(state="failed", ended_at=now(), error_category="execution_interrupted",
                                    response_unknown=True)
                for collection in ("registrations", "supplements", "tasks"):
                    for parent in job[collection].values():
                        if parent["state"] == "running":
                            parent.update(state="interrupted", recoverable_interruption=True,
                                          reason="本次执行已收尾，尚未形成有效完整结果")
                job["lease"]["expires_at"] = 0
                if execution.get("shutdown_recorded"):
                    # Fence even before a new owner claims the released lease.
                    job["lease"]["token"] = uuid.uuid4().hex
            try:
                _mutate(store, identifier, settle, token=token)
            except (OSError, ValueError):
                lease_log("error", "核验收尾尚未可靠保存，保留原租约及未知记录，等待存储恢复后处理")
            else:
                _sync_personal_usage(store, identifier)
                if publish and not execution.get("shutdown_recorded"):
                    try:
                        await publish(store.read(identifier))
                    except (OSError, ValueError):
                        lease_log("error", "核验收尾已保存，但报告进度同步尚未完成，请检查存储后恢复同步")
            with suppress(asyncio.CancelledError, OSError, ValueError):
                await pulse
        finally:
            _EXECUTIONS.pop(execution_key, None)


@asynccontextmanager
async def audit_jobs_lifespan(app_instance):
    store = JobStore()
    stopped = asyncio.Event()
    async def coordinator():
        next_recovery = 0
        next_error_log = 0
        warned_records = set()
        bad_this_scan = set()
        def bad_record(identifier, error_type):
            bad_this_scan.add(identifier)
            if identifier not in warned_records:
                runtime_log("报告核验", "warning", "单个核验记录无法读取或缺少调度字段，已跳过；其他任务继续，原文件保留",
                            run_id=identifier, filename=identifier + ".json", scan_error=True, error_type=error_type)
                warned_records.add(identifier)
        while not stopped.is_set():
            bad_this_scan = set()
            try:
                if _timestamp() >= next_recovery:
                    from app.services.report_history import recover_pending_target_audits
                    await recover_pending_target_audits()
                    next_recovery = _timestamp() + config.REPORT_AUDIT_LEASE_SECONDS
                for job in store.records(on_error=bad_record):
                    identifier = job["id"]
                    try:
                        if job.get("record_type") == "slots":
                            continue
                        if job.get("record_type") != "job" or not isinstance(job.get("state"), str):
                            raise ValueError("缺少有效任务类型或调度状态")
                        _sync_personal_usage(store, identifier, job=job)
                        if job["state"] not in ACTIVE:
                            continue
                        if _audit_paused():
                            continue
                        if identifier in _LIVE and not _LIVE[identifier].done():
                            continue
                        if job.get("lease", {}).get("expires_at", 0) > _timestamp():
                            continue
                        from app.services.report_history import publish_target_audit_job
                        _LIVE[identifier] = asyncio.create_task(run_job(identifier, store=store, publish=publish_target_audit_job))
                    except Exception as exc:
                        bad_record(identifier, type(exc).__name__)
            except Exception as exc:
                # Keep ordinary scan/recovery failures from killing the worker.
                # Throttle logs only; retain the existing scheduling cadence.
                current_time = time.monotonic()
                if current_time >= next_error_log:
                    message = ("核验存储暂不可用，本轮扫描已中断，后台稍后重试"
                               if isinstance(exc, OSError) else "核验后台扫描未完成，后台稍后重试，请检查任务记录")
                    runtime_log("报告核验", "error", message, error_type=type(exc).__name__)
                    next_error_log = current_time + 60
            else:
                # A successful scan ends the warning episode for repaired or
                # removed records. Do not clear suppression after a failed scan.
                warned_records.intersection_update(bad_this_scan)
            try:
                await asyncio.wait_for(stopped.wait(), timeout=0.5)
            except (TimeoutError, asyncio.TimeoutError):
                pass
    worker = asyncio.create_task(coordinator())
    try:
        yield
    finally:
        stopped.set()
        deadline = asyncio.get_running_loop().time() + config.REPORT_AUDIT_SHUTDOWN_GRACE_SECONDS
        running = [task for task in _LIVE.values() if not task.done()]
        for execution in _EXECUTIONS.values():
            if execution["task"] in running:
                execution.update(halted=True, shutdown_deadline=deadline)
        # Stop recovery/scanning before awaiting it; a stalled publisher must
        # not postpone cancellation of the active jobs indefinitely.
        worker.cancel()
        for task in running:
            task.cancel()
        pending = {worker, *running}
        while pending:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            try:
                _, pending = await asyncio.wait(pending, timeout=remaining)
            except asyncio.CancelledError:
                continue
        for task in pending:
            task.cancel()
        for task in {worker, *running}:
            task.add_done_callback(lambda completed: None if completed.cancelled() else completed.exception())
        # Deliver the deadline cancellation so run_job can synchronously settle
        # and fence its lease. Never await an uncooperative transport here.
        if pending:
            await asyncio.sleep(0)
