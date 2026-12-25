"""Check the operations task lifecycle and rederive each new settlement from locked feedback."""

from collections import Counter, defaultdict
import json
import re

from app.core.player_identity import player_identity_key
from app.services.group_ops_validation import _check, _copy_fields, _count, _date, _groups, _index, _period


_NEXT = {
    "待发布": {"进行中"},
    "进行中": {"待标注"},
    "待标注": {"待结算"},
    "待结算": {"待发放", "已完成"},
    "待发放": {"已完成", "待结算"},
    "已完成": set(),
}
_REVIEWED = {"待结算", "待发放", "已完成"}


def _snapshot(value):
    # JSON preserves type distinctions such as true versus 1 in lock checks.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _except(row, *names):
    return _snapshot({k: v for k, v in row.items() if k not in names})


def _key(ori):
    match = re.fullmatch(r"([0-9]+)\s*\(\s*([0-9]+)\s*\)", player_identity_key(ori or ""))
    return "{}({})".format(*match.groups()) if match else None


def _text(value):
    return isinstance(value, str) and value.strip()


def _unique(values):
    return isinstance(values, list) and len(values) == len(set(values))


def _membership(task, person):
    return task.get("groupSnapshot", {}).get(person["id"], [
        gid for gid in person["groups"] if gid in task["groups"]
    ])


def _value(task, answer):
    part = task["parts"][answer["part"]]
    if answer["count"] < part["min"] or answer["grade"] not in ("有效", "优秀"):
        return 0
    return part["base"] + (part["bonus"] if answer["grade"] == "优秀" else 0)


def _check_task(task, previous, people):
    status = task["status"]
    draft = status == "待发布" and not task.get("archive")
    _check(isinstance(task["title"], str) and (draft or _text(task["title"])) and status in _NEXT,
           "任务状态或名称不正确")
    _groups(task["groups"], allow_empty=draft)
    _copy_fields(task, is_task=task.get("type") not in ("社群活动", "运营事务"))
    _period(task, allow_empty=draft)
    for field in ("remind", "payout", "publishedOn", "closedOn", "reviewedOn"):
        if task.get(field):
            _date(task[field])
    if task.get("archive"):
        _check(status == "已完成" and not any(task.get(k) for k in ("responses", "parts", "audience", "exempt")),
               "历史排期不能添加参与记录")
        _check(not previous or _snapshot(task) == _snapshot(previous), "历史排期只读")
        return
    _check(not (previous and previous.get("archive")), "历史排期只读")
    before = previous["status"] if previous else None
    if previous:
        _check(status == before or status in _NEXT[before], "任务状态变化无效，请刷新")
    else:
        _check(status == "待发布", "新建任务需先保存为待发布")
    _check(_text(task["type"]) and isinstance(task.get("note", ""), str), "任务类型或备注不正确")
    if task.get("remind"):
        _check((not task["start"] or task["start"] <= task["remind"])
               and (not task["end"] or task["remind"] <= task["end"]), "提醒日期须在任务期内")
    if task.get("payout") and task["end"]:
        _check(task["payout"] >= task["end"], "发放日期不能早于截止日期")
    audience, exempt = task["audience"], task.get("exempt", [])
    _check((draft or audience) and _unique(audience) and set(audience) <= people.keys(), "任务名单无效")
    _check(_unique(exempt) and set(exempt) <= set(audience)
           and all(_text(task.get("excuses", {}).get(pid)) for pid in exempt), "豁免名单或原因无效")
    _check(set(task.get("excuses", {})) == set(exempt), "豁免说明与名单不一致")
    _check(task["parts"] and len({p["name"] for p in task["parts"]}) == len(task["parts"]), "子任务名称重复或为空")
    for part in task["parts"]:
        _check(_text(part["name"]) and all(_count(part[k]) and part[k] <= 1000000
                                          for k in ("min", "base", "bonus")) and part["min"] >= 1,
               "奖励和次数须为有效整数")
    if before in (None, "待发布"):
        notices = task.get("notices", {})
        _check(isinstance(notices, dict) and all(isinstance(n, str) for n in notices.values()), "分群公告格式不正确")
        if status == "进行中":
            # Validate only the final messages at publication. Templates may
            # retain placeholders, and older published notices stay immutable.
            _check(task["title"].strip() not in ("未命名任务", "未命名活动"), "发布前请填写任务或活动名称")
            _check(all(_text(notices.get(gid)) for gid in task["groups"]), "请核对分群公告")
            _check(not any("【问卷链接】" in text or "[问卷链接]" in text for text in notices.values()),
                   "请先补全问卷链接或移除链接标记")
        if status == "进行中" or previous is None or audience != previous["audience"] or task["groups"] != previous["groups"]:
            expected = {pid: [g for g in people[pid]["groups"] if g in task["groups"]] for pid in audience}
            _check(all(people[pid]["active"] and expected[pid] for pid in audience), "任务成员已变动，请重新选择")
            if status == "进行中":
                _check(len(exempt) < len(audience) and task.get("groupSnapshot") == expected,
                       "请在发布前核对任务群组和参与资格")
        _check(not task["responses"] and not task.get("reminders"), "发布前不能提交反馈或提醒")
        return

    if before == "进行中" and task["end"] != previous["end"]:
        _check(status == before and previous["type"] not in ("社群活动", "运营事务"),
               "仅进行中的任务可以调整截止日期")
        # The deadline edit is a separate action. Only move a reminder if it would fall outside the task.
        mutable = ["end"]
        if previous.get("remind") and previous["remind"] > task["end"]:
            _check(task.get("remind") == task["end"], "超出新截止日期的提醒须同步调整到截止日")
            mutable.append("remind")
    elif before == "进行中":
        mutable = ["responses", "exempt", "excuses", "reminders", "closedOn"]
        old_rows = previous["responses"]
        _check(_snapshot(task["responses"][:len(old_rows)]) == _snapshot(old_rows), "已录入的反馈不能覆盖")
        _check(all(r["grade"] == "待复核" for r in task["responses"][len(old_rows):]), "新反馈需等待复核")
        reminders, old = task.get("reminders", []), previous.get("reminders", [])
        _check(reminders[:len(old)] == old, "提醒记录不能覆盖")
        missing = set(audience) - set(exempt) - {r["pid"] for r in task["responses"]}
        for row in reminders[len(old):]:
            _check(row["pids"] and _unique(row["pids"]) and set(row["pids"]) <= missing
                   and _text(row["text"]), "提醒名单或正文不正确")
            _date(row["date"])
    elif before == "待标注":
        if status == "待结算":
            _check(task.get("reviewedOn"), "确认质量标注时请登记复核日期")
        mutable = ["responses", "reviewedOn"]
        _check([_except(r, "grade", "qrBy") for r in previous["responses"]]
               == [_except(r, "grade", "qrBy") for r in task["responses"]], "进入标注后不能改动原始反馈")
    else:
        mutable = []
    _check(_except(previous, "status", *mutable) == _except(task, "status", *mutable),
           "任务规则、名单或已确认的标注已锁定")
    seen, allowed = set(), set(audience) - set(exempt)
    _check(status == "进行中" or task["responses"], "空任务不能进入标注")
    for answer in task["responses"]:
        key = answer["pid"], answer["part"]
        _check(answer["pid"] in allowed and _count(answer["part"]) and answer["part"] < len(task["parts"])
               and key not in seen, "反馈重复、玩家已豁免或不在参与名单中")
        seen.add(key)
        _check(_text(answer["text"]) and _count(answer["count"]) and answer["count"] > 0,
               "反馈内容或完成次数有误")
        if answer.get("receivedOn"):
            _date(answer["receivedOn"])
        _check(answer["grade"] in ("待复核", "优秀", "有效", "无效")
               and not (status in _REVIEWED and answer["grade"] == "待复核"), "请先完成质量复核")


def _eligible(person, tasks, earned_ids):
    if not person.get("active"):
        return False
    if earned_ids:
        return all(set(_membership(t, person)).intersection(person["groups"])
                   for t in tasks if t["id"] in earned_ids)
    return any(set(t["groups"]).intersection(person["groups"]) for t in tasks)


def _failure(person, tasks, earned_ids, accounts):
    if not _eligible(person, tasks, earned_ids):
        return "已离群"
    if not person.get("ori"):
        return "账号缺失"
    key = _key(person["ori"])
    if not key:
        return "账号格式有误"
    return "账号重复" if accounts[key] > 1 else ""


def _new_batch(batch, tasks, people, accounts):
    rows = batch["items"] + batch["excluded"]
    answers = defaultdict(list)
    for task in tasks:
        for answer in task["responses"]:
            answers[answer["pid"]].append((task, answer))
    ids = [r["pid"] for r in rows]
    _check(_unique(ids) and answers.keys() <= set(ids) <= people.keys(), "名单不完整或存在重复玩家")
    for i, row in enumerate(rows):
        person = people[row["pid"]]
        base = bonus = 0
        breakdown, earned_ids, names = [], set(), []
        for task, answer in answers[row["pid"]]:
            part = task["parts"][answer["part"]]
            value = _value(task, answer)
            if value:
                base += part["base"]
                bonus += value - part["base"]
                earned_ids.add(task["id"])
                if task["title"] not in names:
                    names.append(task["title"])
            breakdown.append(dict(tid=task["id"], name=task["title"]+" · "+part["name"],
                                  amount=value, reason="数量不足" if answer["count"] < part["min"] else answer["grade"]))
        other, note = row["other"], row.get("note", "")
        _check(_count(other) and type(row.get("skip")) is bool, "追加奖励或排除选项不正确")
        if other:
            _check(_text(note) and len(note) <= 100 and _eligible(person, tasks, set()), "追加奖励需要在群玩家和有效原因")
            breakdown.append(dict(name="其他奖励", amount=other, reason=note))
        _check(breakdown and _snapshot(row["breakdown"]) == _snapshot(breakdown), "奖励明细与标注不一致")
        subtotal = base + bonus + other
        fail = _failure(person, tasks, earned_ids, accounts)
        reason = fail or ("无应发奖励" if not subtotal else "人工排除" if row["skip"] else "")
        title = "、".join(names) + ((" · " if names else "") + note if other else "")
        amounts = (row["base"], row["bonus"], row["expected"], row["amount"])
        _check(all(_count(n) for n in amounts) and amounts == (base, bonus, subtotal, 0 if reason else subtotal)
               and row["title"] == title and row["ori"] == (person.get("ori") or "")
               and row["reason"] == reason and row["fail"] == fail
               and (i < len(batch["items"])) == (not reason), "奖励金额、账号或排除结果不匹配")
    _check(_count(sum(r["amount"] for r in batch["items"])), "本批奖励超出可保存范围")


def _batches(old_batches, batches, old_tasks, tasks, people):
    claims, released = {}, set()
    accounts = Counter(_key(p.get("ori")) for p in people.values() if p["active"])
    for bid, batch in batches.items():
        old = old_batches.get(bid)
        tids = batch["tids"]
        status = batch["status"]
        _check(tids and _unique(tids) and set(tids) <= tasks.keys() and batch["items"], "无效的批次或任务")
        sources = [tasks[tid] for tid in tids]
        _check(all(not t.get("archive") for t in sources), "历史任务不可结算")
        if old:
            _check(_except(old, "status", "paidOn") == _except(batch, "status", "paidOn"), "已锁定批次不能修改")
            if batch != old:
                _check(old["status"] == "待发放" and status in ("已发放", "已作废"), "历史批次不允许重复处理")
                if status == "已发放":
                    _date(batch["paidOn"])
                    for row in batch["items"]:
                        person = people[row["pid"]]
                        earned = {z["tid"] for z in row["breakdown"] if z.get("tid") and z["amount"]}
                        _check(not _failure(person, sources, earned, accounts) and row["ori"] == person.get("ori"),
                               "发放前账号或群籍变化，请作废后重整")
                else:
                    _check("paidOn" not in batch, "作废记录不得带发放日期")
                    released.update(tids)
        else:
            _date(batch["date"])
            _check(all(not t.get("deleted") for t in sources), "已删除任务不能用于新批次")
            _check(status == "待发放" and "paidOn" not in batch
                   and all(old_tasks.get(tid, {}).get("status") == "待结算" for tid in tids),
                   "仅可为待结算任务建立新批次")
            _new_batch(batch, sources, people, accounts)
        if status != "已作废":
            for tid in tids:
                _check(tid not in claims, "同一任务不能重复发放")
                claims[tid] = batch

    for tid, task in tasks.items():
        if task.get("archive"):
            continue
        claim = claims.get(tid)
        if claim:
            _check(task["status"] == ("已完成" if claim["status"] == "已发放" else "待发放"),
                   "任务与批次状态不匹配")
        elif tid in released:
            _check(task["status"] == "待结算", "作废批次后需重新结算")
        else:
            _check(task["status"] != "待发放" and old_tasks.get(tid, {}).get("status") != "待发放",
                   "待发放任务缺少对应批次")
            if task["status"] == "已完成":
                _check(not any(_value(task, row) for row in task["responses"]), "有应发奖励的任务不能直接完成")
    return claims


def _validate_history(old_people, people, tasks, batches, claims, changed_tasks, changed_batches):
    """Changes to task-linked history must originate from review or a paid batch."""
    required = set()
    answers = defaultdict(list)
    needed_rewards = {}
    for tid in changed_tasks:
        task = tasks[tid]
        if task["status"] in _REVIEWED and not task.get("archive"):
            for row in task["responses"]:
                key = row["pid"], tid
                answers[key].append(row)
                if task.get("reviewedOn") or claims.get(tid, {}).get("paidOn"):
                    required.add(key)
    for bid in changed_batches:
        batch = batches[bid]
        if batch["status"] == "已发放":
            for item in batch["items"]:
                sums = defaultdict(int)
                for line in item["breakdown"]:
                    if line["amount"]:
                        sums[line.get("tid", "")] += line["amount"]
                for tid, amount in sums.items():
                    person = people[item["pid"]]
                    if tid:
                        title = tasks[tid]["title"]
                        groups = _membership(tasks[tid], person)
                    else:
                        title = item["note"]
                        groups = [gid for gid in person["groups"]
                                  if any(gid in tasks[t]["groups"] for t in batch["tids"])]
                    needed_rewards[item["pid"], bid, tid] = amount, title, groups
    for pid, person in people.items():
        old = old_people.get(pid, {}).get("history", [])
        prior, current = {}, {}
        for collection, table in ((old, prior), (person["history"], current)):
            for row in collection:
                key = row.get("bid") or "", row.get("tid") or ""
                if not key[0] and not key[1]:
                    continue  # Independently imported history may not have platform references.
                if key[0] not in batches and (key[1] not in tasks or tasks[key[1]].get("archive")):
                    continue
                _check(key not in table, "玩家历史明细重复")
                table[key] = row
        _check(prior.keys() <= current.keys(), "已确认的任务与奖励历史不可删除")
        for (bid, tid), row in current.items():
            if bid:
                key = pid, bid, tid
                if key in needed_rewards:
                    amount, title, groups = needed_rewards.pop(key)
                    _check(row["kind"] == "reward" and row["date"] == batches[bid]["paidOn"]
                           and _count(row["amount"]) and row["amount"] == amount
                           and row["title"] == title and row["groups"] == groups
                           and row.get("valid") is None and row.get("excellent") is None
                           and not row.get("demo"), "发放历史与批次不一致")
                else:
                    _check(_snapshot(row) == _snapshot(prior.get((bid, tid))), "已发放记录不可修改")
                continue
            required.discard((pid, tid))
            if tid not in changed_tasks:
                _check(_snapshot(row) == _snapshot(prior.get((bid, tid))), "历史反馈不可脱离任务修改")
                continue
            task = tasks[tid]
            _check(task["status"] in _REVIEWED and row["kind"] == "task", "任务未经确认不可写入历史")
            responses = answers[pid, tid]
            completion = min((r["receivedOn"] for r in responses if r.get("receivedOn")), default="")
            passed = [r for r in responses if r["count"] >= task["parts"][r["part"]]["min"]
                      and r["grade"] in ("有效", "优秀")]
            expected_date = claims.get(tid, {}).get("paidOn") or task.get("payout") or task.get("reviewedOn")
            _check(responses and row["valid"] is bool(passed)
                   and row["excellent"] is any(r["grade"] == "优秀" for r in passed)
                   and (not expected_date or row["date"] == expected_date)
                   and row["title"] == task["title"] and row["amount"] == 0
                   and row.get("groups") == _membership(task, person)
                   and row.get("completedOn", "") == completion and not row.get("demo"), "任务历史与复核结果不一致")
            previous = prior.get((bid, tid))
            _check(not previous or _except(row, "date") == _except(previous, "date"), "历史反馈只允许更新发放日期")
    _check(not required and not needed_rewards, "玩家任务或奖励记录不完整")


def validate_tasks(old: dict, new: dict) -> None:
    """Validate complete snapshots in the same revision lock as the final write."""
    try:
        tasks, old_tasks = _index(new["tasks"]), _index(old["tasks"])
        people, old_people = _index(new["players"]), _index(old["players"])
        batches, old_batches = _index(new["batches"]), _index(old["batches"])
        _check(old_tasks.keys() <= tasks.keys() and old_batches.keys() <= batches.keys()
               and old_people.keys() <= people.keys(), "不能删除玩家、任务或历史批次")
        changed_tasks, changed_batches = set(), set()
        for tid, task in tasks.items():
            previous = old_tasks.get(tid)
            if task is previous or _snapshot(task) == _snapshot(previous):
                continue
            _check(not previous or previous.get("archive") == task.get("archive"), "不得修改任务归档标志")
            _check(not task.get("archive") or not previous, "已归档任务不能修改")
            _check(type(task.get("deleted", False)) is bool, "任务删除标志不正确")
            if previous and previous.get("deleted"):
                # A pending batch must still be payable or voidable, even if its
                # source has since been hidden. _batches checks the paired transition.
                _check(previous["status"] == "待发放" and task["status"] in ("已完成", "待结算")
                       and _except(task, "status") == _except(previous, "status"), "已删除任务不能恢复或修改")
            elif task.get("deleted"):
                _check(previous and not previous.get("archive")
                       and _except(task, "deleted") == _except(previous, "deleted"),
                       "仅可删除已创建的非归档任务，不能同时修改任务内容")
                # A deletion alone may not rewrite a review or a player's history.
                continue
            _check_task(task, previous, people)
            changed_tasks.add(tid)
        for bid, batch in batches.items():
            if _snapshot(batch) != _snapshot(old_batches.get(bid)):
                changed_batches.add(bid)
        if changed_tasks or changed_batches or old["players"] is not new["players"]:
            claims = _batches(old_batches, batches, old_tasks, tasks, people)
            _validate_history(old_people, people, tasks, batches, claims, changed_tasks, changed_batches)
    except (AttributeError, KeyError, TypeError, IndexError, OverflowError):
        raise ValueError("任务或奖励记录不完整，请刷新后核对") from None
