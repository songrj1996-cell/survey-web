"""Member rotation business rules shared by scheduled jobs and state validation.

The caller holds the workspace storage lock for the complete read / mutate / write.
No external membership changes or deliveries take place here.
"""
from calendar import monthrange
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from operator import lt, le, eq, ge, gt
import re

from app.services.group_ops_validation import GROUPS


_BEIJING = timezone(timedelta(hours=8))
_METRICS = {
    "chat": ("近两月发言数", "条"),
    "count": ("名单任务数", "次"),
    "valid": ("有效任务记录", "条"),
    "rate": ("反馈有效率", "%"),
    "good": ("优秀反馈率", "%"),
    "info": ("资料未更新", ""),
    "none": ("无关联任务记录", ""),
}
_OPERATORS = {"lt": (lt, "<"), "le": (le, "≤"), "eq": (eq, "="), "ge": (ge, "≥"), "gt": (gt, ">")}
_HISTORY = {"none", "valid", "rate", "good"}


def _require(condition, message="清退计划格式不正确，请核对规则"):
    if not condition:
        raise ValueError(message)


def _day(value):
    _require(isinstance(value, str) and len(value) == 10)
    parsed = date.fromisoformat(value)
    _require(parsed.isoformat() == value)
    return parsed


def _check_rule(rule, ids):
    _require(isinstance(rule, dict))
    _require(rule.get("join") in ("all", "any") and rule.get("freq") in ("week", "two", "month"))
    _require(type(rule.get("period")) is int and 1 <= rule["period"] <= 3)
    _require(type(rule.get("grace")) is int and 0 <= rule["grace"] <= 3650)
    _require(isinstance(rule.get("exclude"), list) and set(rule["exclude"]) <= ids)
    _require(isinstance(rule.get("criteria"), list) and 1 <= len(rule["criteria"]) <= 5)
    _require(_day(rule.get("start")).year <= 2099)
    for condition in rule["criteria"]:
        _require(isinstance(condition, dict))
        key = condition.get("k")
        _require(key in _METRICS and condition.get("op") in _OPERATORS)
        limit = 100 if _METRICS[key][1] == "%" else 1_000_000
        _require(type(condition.get("n")) is int and 0 <= condition["n"] <= limit)


def _next_day(rule, day):
    if rule["freq"] != "month":
        return day + timedelta(days=7 if rule["freq"] == "week" else 14)
    year = day.year + (day.month == 12)
    month = day.month % 12 + 1
    # Always use the anchor day. Jan 31 -> Feb 28 -> Mar 31.
    return date(year, month, min(_day(rule["start"]).day, monthrange(year, month)[1]))


def _title(rule):
    parts = []
    for condition in rule["criteria"]:
        label, unit = _METRICS[condition["k"]]
        if unit:
            label += f" {_OPERATORS[condition['op']][1]} {condition['n']}{unit}"
        parts.append(label)
    title = (" 且 " if rule["join"] == "all" else " 或 ").join(parts)
    if any(c["k"] in _HISTORY for c in rule["criteria"]):
        title += f" · 近 {rule['period']} 期"
    return title


def _joined(player, gid):
    dates = player.get("crewDates", {})
    if gid in dates:
        return _day(dates[gid]) if dates[gid] else None
    if player.get("joined"):
        return _day(player["joined"])
    matched = re.fullmatch(r"(\d{2}|\d{4})年(\d{1,2})月", player.get("batch") or "")
    if matched:
        year, month = int(matched[1]) + (2000 if len(matched[1]) == 2 else 0), int(matched[2])
        if year >= 100 and 1 <= month <= 12:
            return date(year, month, monthrange(year, month)[1])
    return None


def _locked(state, gid):
    tids = {t["id"] for t in state.get("tasks", []) if gid in t["groups"]}
    return {i["pid"] for b in state.get("batches", []) if b["status"] == "待发放"
            and tids.intersection(b.get("tids", [])) for i in b["items"]}


def _history(players, day, gid, rule):
    """Empty periods and unknown flags cannot be interpreted as zero."""
    if not any(c["k"] in _HISTORY for c in rule["criteria"]):
        return None, {}
    rows = [(p, h) for p in players for h in p.get("history", [])
            if not h.get("demo") and h["date"] <= day.isoformat()]
    dates = sorted({h["date"] for _, h in rows}, reverse=True)[:rule["period"]]
    covered, result = set(), {}
    for p, row in rows:
        if row["date"] in dates and row["kind"] == "task" and gid in (row.get("groups") or p["groups"]):
            covered.add(row["date"])
            result.setdefault(p["id"], []).append(row)
    if len(covered) != rule["period"]:
        return None, {}
    return _day(dates[-1]), result


def _values(p, gid, joined, start, rows):
    new_member = p.get("crewNew", {}).get(gid)
    if new_member:
        rows = [row for row in rows if joined and row["date"] >= joined.isoformat()]
    valid = excellent = None
    if rows and all(row.get("valid") is not None for row in rows):
        valid = sum(bool(row["valid"]) for row in rows)
    if rows and all(row.get("excellent") is not None for row in rows):
        excellent = sum(bool(row["excellent"]) for row in rows)
    first = not new_member and p["groups"][0] == gid
    return {
        "chat": p.get("groupChats", {}).get(gid, p.get("chat") if first and len(p["groups"]) == 1 else None),
        "count": p.get("groupCounts", {}).get(gid, p.get("count") if first else None),
        "valid": valid,
        "rate": 100 * valid / len(rows) if valid is not None else None,
        "good": 100 * excellent / len(rows) if excellent is not None else None,
        "none": not rows if start and joined and joined <= start else None,
        "info": not p["updated"] if p.get("updated") is not None else None,
    }


def _explain(values, condition):
    key = condition["k"]
    label, unit = _METRICS[key]
    number = values[key]
    if not unit:
        return label + " 是" if number else ""
    if not _OPERATORS[condition["op"]][0](number, condition["n"]):
        return ""
    rounded = Decimal(str(number)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{label} {rounded:,.1f}".removesuffix(".0") + unit


def _evaluate(state, day, gid, rule, *, history_day=None):
    players = state["players"]
    start, history = _history(players, history_day or day, gid, rule)
    skip = set(rule["exclude"]) | _locked(state, gid)
    title = _title(rule)
    hits, safe, missing = [], 0, 0
    for p in players:
        if not p["active"] or gid not in p["groups"]:
            continue
        joined = _joined(p, gid)
        if p["id"] in skip or rule["grace"] and joined and (day - joined).days < rule["grace"]:
            safe += 1
            continue
        values = _values(p, gid, joined, start, history.get(p["id"], []))
        if (rule["grace"] and not joined) or any(values[c["k"]] is None for c in rule["criteria"]):
            missing += 1
            continue
        reasons = [_explain(values, c) for c in rule["criteria"]]
        if (all if rule["join"] == "all" else any)(reasons):
            hits.append((p, "、".join(filter(None, reasons)) + f"（{title}）"))
    return hits, safe, missing


def _service(gid):
    return "WhatsApp" if gid == "wa" else "Discord"


def _invalidate(item, bid):
    message = f"已被 {bid} 的成员状态变更替代"
    if item["status"] == "已处理" and not item.get("archived"):
        item["archived"] = True
        message = "已归档，" + message
    elif item["status"] in ("异常", "待处理"):
        item["status"] = "已失效"
    else:
        return
    item["note"] = " · ".join(filter(None, [item.get("note"), message]))


def _remove(p, gid, reason, stamp, bid):
    groups = p["groups"]
    accounts = p.setdefault("crewAccounts", {_service(groups[0]): p.get("channel") or ""})
    if len(groups) == 1:
        p["active"] = False
    else:
        for g in groups:
            p.setdefault("groupCounts", {}).setdefault(
                g, p.get("count") if g == groups[0] and not p.get("crewNew", {}).get(g) else None)
            p.setdefault("groupChats", {}).setdefault(g, None)
        p["groups"] = [g for g in groups if g != gid]
        p["channel"] = accounts.get(_service(p["groups"][0])) or ""
    p.get("crewDates", {}).pop(gid, None)
    p.setdefault("changes", []).insert(0, f"{stamp} · {GROUPS[gid]} · 自动清退 · {bid} · {reason}")
    action = "移出 WhatsApp 群" if gid == "wa" else "移除本群身份组"
    if gid != "wa" and p["active"] and any(g != "wa" for g in p["groups"]):
        action = "仅移除本群身份组，保留其他群"
    return {
        "pid": p["id"], "name": p["name"], "channel": accounts.get(_service(gid)) or "",
        "ori": p.get("ori") or "", "before": "在群", "after": "退出本群，保留其他群" if p["active"] else "已离群",
        "reason": reason, "status": "待处理", "note": "", "action": action,
    }


def _execute(state, gid, plan, now):
    rule = plan["saved"]
    title, day = _title(rule), now.date()
    stamp = day.isoformat()
    hits, safe, missing = _evaluate(state, day, gid, rule)
    bid, message = "", f"{GROUPS[gid]} · {stamp} · 无符合条件的成员"
    if hits:
        active = sum(p["active"] and gid in p["groups"] for p in state["players"])
        baseline = state.setdefault("crewBaseCounts", {})
        baseline[gid] = max(baseline.get(gid, 0), active)
        batches = state.setdefault("crewBatches", [])
        highest = max((int(b["id"][2:]) for b in batches if re.fullmatch(r"MC\d+", b["id"])), default=0)
        bid = f"MC{highest+1:03d}"
        selected = {p["id"] for p, _ in hits}
        for previous in batches:
            if previous["gid"] == gid:
                for item in previous["items"]:
                    if item["pid"] in selected:
                        _invalidate(item, bid)
        items = [_remove(p, gid, reason, stamp, bid) for p, reason in hits]
        batches.insert(0, {
            "id": bid, "gid": gid, "kind": "清退", "title": title, "mode": "自动",
            "date": stamp, "time": now.strftime("%H:%M"), "items": items, "detail": "",
        })
        message = f"{bid} · {GROUPS[gid]} · 自动清退 {len(items)} 人 · {title}"
    plan.setdefault("runs", []).insert(0, {
        "date": stamp, "title": title, "mode": "自动", "rule": deepcopy(rule), "count": len(hits), "bid": bid,
        "safe": safe, "missing": missing,
    })
    state.setdefault("logs", []).insert(0, {
        "msg": message, "time": now.strftime("%Y-%m-%d %H:%M:%S"), "actor": "自动计划",
    })


def run_due(state: dict, now: datetime) -> bool:
    """Run each due plan once. Coalesce missed rounds after downtime using today's data."""
    now = now.astimezone(_BEIJING) if now.tzinfo else now
    cutoff = now.date() if now.hour >= 9 else now.date() - timedelta(days=1)
    changed = False
    for gid, plan in state.get("crewRules", {}).items():
        if not plan["enabled"]:
            continue
        scheduled = _day(plan["next"])
        if scheduled > cutoff:
            continue
        _check_rule(plan["saved"], {p["id"] for p in state["players"]})
        _execute(state, gid, plan, now)
        while scheduled <= cutoff:
            scheduled = _next_day(plan["saved"], scheduled)
        plan["next"] = scheduled.isoformat()
        changed = True
    return changed


def _check_batch(batch, previous, players):
    fields = ("id", "gid", "title", "date", "time", "kind", "mode", "detail")
    gid = batch["gid"]
    _require(batch["mode"] in ("手动", "自动") and batch["kind"] in ("补员", "清退"))
    _require(all(isinstance(batch.get(k, ""), str) for k in fields))
    _day(batch["date"])
    if previous:
        _require(all(batch.get(f) == previous.get(f) for f in fields), "不能修改已生成的更替批次")
        _require(len(batch["items"]) == len(previous["items"]), "不能增删已生成的处理名单")
    seen = set()
    for i, item in enumerate(batch["items"]):
        pid, status = item["pid"], item["status"]
        _require(pid not in seen and pid in players, "处理名单中的成员重复或不存在")
        seen.add(pid)
        _require(status in ("待处理", "异常", "已失效", "已处理"))
        _require(not item.get("archived") or status == "已处理")
        _require(isinstance(item.get("note", ""), str) and isinstance(item.get("updates", []), list))
        _require(all(isinstance(event, dict) for event in item.get("updates", [])))
        if previous:
            old = previous["items"][i]
            frozen = ("pid", "name", "channel", "ori", "before", "after", "reason", "action")
            _require(all(old.get(k) == item.get(k) for k in frozen), "不能更改批次执行时的成员快照")
            _require(old.get("updates", []) == item.get("updates", [])[:len(old.get("updates", []))],
                     "不能改写历史跟进记录")
            if old.get("archived") or old["status"] == "已失效":
                _require(old == item, "已失效或已归档的记录不可修改")
        if status != "已失效" and not item.get("archived"):
            player = players[pid]
            present = player["active"] and gid in player["groups"]
            _require(present == (batch["kind"] == "补员"), "旧的群组处理记录必须随成员变更失效")


def _verify_run(old, people, gid, rule, run, batch, day, now):
    """The browser preview cannot authorize a different set of removals at commit time."""
    hits, safe, missing = _evaluate(old, day, gid, rule, history_day=min(now.date(), day))
    _require((len(hits), safe, missing) == (run["count"], run["safe"], run["missing"]),
             "规则命中人数已变化，请刷新后重新核对")
    _require(run["title"] == _title(rule), "清退条件和执行记录不一致")
    actual = {i["pid"] for i in batch["items"]} if batch else set()
    _require(actual == {p["id"] for p, _ in hits}, "清退名单与已保存的条件不一致")
    for person in old["players"]:
        if not person["active"] or gid not in person["groups"]:
            continue
        current = people[person["id"]]
        still_member = current["active"] and gid in current["groups"]
        _require(still_member == (person["id"] not in actual), "成员状态与清退名单不一致")


def validate_rotation(old: dict, new: dict, *, sandbox=False, now=None) -> None:
    """Validate user-authored state before committing the same revision as the workspace."""
    now = now or datetime.now(_BEIJING)
    now = now.astimezone(_BEIJING) if now.tzinfo else now
    plans, previous = new.get("crewRules", {}), old.get("crewRules", {})
    people = {p["id"]: p for p in new["players"]}
    prior_batches = {b["id"]: b for b in old.get("crewBatches", [])}
    batches = {b["id"]: b for b in new.get("crewBatches", [])}
    _require(previous.keys() <= plans.keys() <= GROUPS.keys(), "暂停计划后应保留执行记录")
    _require(prior_batches.keys() <= batches.keys(), "不能删除更替批次")
    for bid, batch in batches.items():
        _check_batch(batch, prior_batches.get(bid), people)
    for gid in GROUPS:
        pending = _locked(new, gid)
        for p in old.get("players", []):
            if p["id"] in pending and p["active"] and gid in p["groups"]:
                current = people[p["id"]]
                _require(current["active"] and gid in current["groups"], "待发放成员不能移出对应群")

    automatic = set()
    for gid, plan in plans.items():
        _require(isinstance(plan, dict) and type(plan.get("enabled")) is bool)
        rule, runs = plan.get("saved"), plan.get("runs")
        old_runs = previous.get(gid, {}).get("runs", [])
        _require(isinstance(runs, list) and len(runs) >= len(old_runs))
        added = len(runs) - len(old_runs)
        _require(runs[added:] == old_runs, "不能修改历史清退记录")
        if plan["enabled"] or rule is not None:
            _check_rule(rule, people.keys())
            _require(_day(plan["next"]) >= _day(rule["start"]))
        for run in runs[:added]:
            day = _day(run["date"])
            _require(run["mode"] in ("自动", "手动") and isinstance(run["title"], str))
            _require(all(type(run.get(k)) is int and run[k] >= 0 for k in ("count", "safe", "missing")))
            bid = run["bid"]
            if bid:
                _require(bid in batches and bid not in prior_batches)
                b = batches[bid]
                _require((gid, "清退", run["mode"], run["count"], run["date"]) ==
                         (b["gid"], b["kind"], b["mode"], len(b["items"]), b["date"]))
            else:
                _require(not run["count"])
            snapshot = run.get("rule")
            _check_rule(snapshot, people.keys())
            if run["mode"] == "自动":
                _require(rule == snapshot and _day(plan["next"]) > day)
                _require(sandbox or day == now.date() and now.hour >= 9, "自动清退未到执行时间")
                if bid:
                    automatic.add(bid)
            _verify_run(old, people, gid, snapshot, run, batches.get(bid), day, now)
    for bid in batches.keys() - prior_batches.keys():
        batch = batches[bid]
        if batch["mode"] == "自动":
            _require(bid in automatic, "自动清退缺少执行记录")
