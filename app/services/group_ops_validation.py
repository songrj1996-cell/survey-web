"""Structural invariants shared by imports, interactive changes and scheduled rotations."""
from base64 import b64decode, b64encode
from datetime import date
import re
import unicodedata
from urllib.parse import urlsplit

GROUPS = {"g1": "UE Discord 1.0", "g2": "UE Discord 2.0", "wa": "UE WhatsApp", "hero": "Hero ADV"}
COLLECTIONS = ("players", "tasks", "batches", "cases", "recruits", "crewBatches")
SECTIONS = {*COLLECTIONS, "crewRules", "crewBaseCounts", "rules", "notes", "weekly", "usePlatformRoster",
            "calendarItems", "agendaGroups", "agendaDeadlines", "businessLines"}
_CALENDAR_FIELDS = {"id", "title", "kind", "start", "end", "groups", "note", "cancelled"}
_CALENDAR_OPTIONAL = {"urgent", "localizations", "surveyLinks", "requesterId", "line", "owner"}
_CALENDAR_KINDS = ("task", "ops", "activity", "special", "urgent", "other")
_CASE_IMAGE_BYTES = 3 * 1024 * 1024
_UNSAFE = {"__proto__", "prototype", "constructor", "toString", "valueOf", "hasOwnProperty"}


def _check(condition, message="群组数据格式不正确，请刷新后核对"):
    if not condition:
        raise ValueError(message)


def _date(value):
    _check(isinstance(value, str) and len(value) == 10 and date.fromisoformat(value).isoformat() == value,
           "日期格式必须是年-月-日")


def _identifier(value):
    _check(isinstance(value, str) and value not in _UNSAFE and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value),
           "记录编号格式不正确")


def _safe_fields(value, path=()):
    _check(len(path) < 18)
    if isinstance(value, dict):
        for key, sub in value.items():
            _check(key not in _UNSAFE)
            # 'id' is the Indonesian locale here, not a record identifier.
            locale = (key == "id" and isinstance(sub, dict)
                      and path in (("tasks", None, "localizations"), ("calendarItems", None, "localizations")))
            if key in {"pid", "tid", "bid", "gid", "id"} and sub and not locale:
                _identifier(sub)
            if key in {"date", "joined", "start", "end", "remind", "payout", "paidOn", "next", "clock"} and sub:
                _date(sub)
            _safe_fields(sub, path + (key,))
    elif isinstance(value, list):
        for sub in value:
            _safe_fields(sub, path + (None,))
    elif isinstance(value, (float, int)):
        _check(abs(value) <= 9007199254740991, "数值超出可保存范围")


def _groups(gids, *, allow_empty=False):
    _check(isinstance(gids, list) and (allow_empty or gids) and len(set(gids)) == len(gids)
           and set(gids) <= GROUPS.keys(), "群组归属不正确")


def _period(row, *, allow_empty=False):
    for day in (row["start"], row["end"]):
        if not allow_empty or day != "":
            _date(day)
    if row["start"] and row["end"]:
        _check(row["start"] <= row["end"], "排期结束日期不能早于开始日期")


def _survey_url(link):
    _check(isinstance(link, str) and len(link) <= 2048, "问卷链接最多 2048 个字符")
    try:
        url = urlsplit(link)
        valid = (url.scheme in ("https", "http") and url.hostname and url.username is None
                 and url.port != 0 and not re.search(r'[\s\\<>"\x00-\x1f\x7f]', link))
    except ValueError:
        valid = False
    _check(valid, "请填写完整的 HTTP 或 HTTPS 问卷链接")


def _copy_fields(row, *, is_task):
    _check(all(isinstance(row.get(field, ""), str) for field in ("owner", "line")), "需求方和业务线须为文本")
    requester = row.get("requesterId", "")
    _check(isinstance(requester, str) and (not requester or re.fullmatch(r"ou_[A-Za-z0-9_-]{1,125}", requester)),
           "飞书需求方编号不正确")
    urgent = row.get("urgent", False)
    _check(type(urgent) is bool and (is_task or not urgent), "仅任务可标记为紧急")
    links = row.get("surveyLinks", {})
    _check(isinstance(links, dict) and (is_task or not links) and links.keys() <= set(row["groups"]),
           "仅可为任务的已选群组设置问卷链接")
    for link in links.values():
        _survey_url(link)
    copies = row.get("localizations", {})
    _check(isinstance(copies, dict) and copies.keys() <= {"zh", "en", "id"}, "任务文案语言不正确")
    for copy in copies.values():
        _check(isinstance(copy, dict) and copy.keys() == {"text", "link"}, "任务文案字段不正确")
        text, link = copy["text"], copy["link"]
        _check(isinstance(text, str) and len(text) <= 8000, "每种语言的任务文案最多 8000 个字符")
        if link != "":
            _survey_url(link)


def _business_lines(lines):
    _check(isinstance(lines, list), "业务线设置格式不正确")
    seen = set()
    for entry in lines:
        _check(isinstance(entry, dict) and entry.keys() == {"name", "enabled"} and type(entry["enabled"]) is bool,
               "业务线设置格式不正确")
        name = entry["name"]
        _check(isinstance(name, str) and name.strip() and len(name) <= 60, "业务线名称需为 1 至 60 个字符")
        key = unicodedata.normalize("NFKC", name).strip().casefold()
        _check(key not in seen, "业务线名称重复")
        seen.add(key)


def _count(value):
    return type(value) is int and 0 <= value <= 9007199254740991


def _index(records):
    _check(isinstance(records, list))
    result = {}
    for row in records:
        key = row["id"]
        _identifier(key)
        _check(key not in result, "同类记录的编号不能重复")
        result[key] = row
    return result


def _calendar_items(before, after):
    items = _index(after)
    for old in before:
        _check(old["id"] in items, "不能删除日历条目，请使用取消排期")
        _check(not old["cancelled"] or items[old["id"]] == old, "已取消的排期不能修改")
    for key, row in items.items():
        _check(_CALENDAR_FIELDS <= row.keys() <= _CALENDAR_FIELDS | _CALENDAR_OPTIONAL
               and key.startswith("EVT_") and len(key) > 4,
               "日历条目字段或编号不正确")
        _check(isinstance(row["title"], str) and row["title"].strip() and len(row["title"]) <= 200,
               "排期标题不能为空或超过 200 个字符")
        _check(row["kind"] in _CALENDAR_KINDS, "排期类型不正确")
        _period(row, allow_empty=True)
        _groups(row["groups"], allow_empty=True)
        _copy_fields(row, is_task=row["kind"] == "task")
        _check(isinstance(row["note"], str) and len(row["note"]) <= 4000, "排期备注不能超过 4000 个字符")
        _check(type(row["cancelled"]) is bool, "排期取消状态不正确")


def _agenda_overrides(agenda, overrides):
    """Keep platform changes separate from the read-only source records."""
    _check(isinstance(overrides, dict), "导入排期的设置格式不正确")
    imported = _index(agenda)
    for key, value in overrides.items():
        _check(key in imported and key.startswith("CAL_") and len(key) > 4, "找不到对应的导入排期")
        yield imported[key], value


def _agenda_start(row):
    """Mirror sourcePeriod in agenda.js, always using the original end for single-day imports."""
    end = (row.get("deadline") or "")[:10] or row.get("end")
    _date(end)
    start = row.get("start")
    explicit = (row.get("fromAt") or "")[:10] or (start if start != end else "")
    candidate = explicit or (row.get("created") or "")[:10] or start
    try:
        _date(candidate)
    except ValueError:
        return end
    return min(candidate, end)


def _case_images(images):
    """Registration and resolution have separate limits. Only accept canvas output formats."""
    _check(isinstance(images, list) and len(images) <= 6, "违规登记和处理说明各最多附 6 张截图")
    remaining = _CASE_IMAGE_BYTES
    too_large = "违规登记和处理说明的截图各不能超过 3 MB"
    invalid = "截图格式不正确，请重新粘贴 PNG 或 WebP 图片"
    for item in images:
        _check(isinstance(item, str), invalid)
        header, _, payload = item.partition(",")
        _check(header in ("data:image/png;base64", "data:image/webp;base64"), invalid)
        _check(len(payload) <= 4 * ((remaining + 2) // 3), too_large)
        try:
            data = b64decode(payload, validate=True)
        except ValueError:
            raise ValueError(invalid) from None
        remaining -= len(data)
        _check(remaining >= 0, too_large)
        _check(b64encode(data).decode("ascii") == payload, invalid)
        if header == "data:image/png;base64":
            _check(data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR") and len(data) >= 57
                   and data.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82"), invalid)
        else:
            _check(data.startswith(b"RIFF") and int.from_bytes(data[4:8], "little") == len(data) - 8
                   and data[8:12] == b"WEBP" and data[12:16] in (b"VP8 ", b"VP8L", b"VP8X")
                   and len(data) >= 25, invalid)


def _person(p, accounts):
    _groups(p["groups"])
    _check(type(p["active"]) is bool and isinstance(p["name"], str) and p["name"].strip(),
           "成员需要昵称与在群状态")
    for key in ("channel", "ori", "test", "joined", "region", "note", "batch", "heroes", "rank", "lane", "device"):
        _check(isinstance(p.get(key) or "", str))
    channels = p.get("crewAccounts", {"WhatsApp" if p["groups"][0] == "wa" else "Discord": p.get("channel")})
    _check(isinstance(channels, dict) and set(channels) <= {"Discord", "WhatsApp"})
    for key, value in (*channels.items(), ("ori", p.get("ori")), ("test", p.get("test"))):
        if not value:
            continue
        norm = unicodedata.normalize("NFKC", value).strip().casefold()
        if key == "ori":
            norm = "".join(norm.split())
        _check((key, norm) not in accounts, "账号已关联其他玩家，请使用原档案分群")
        accounts.add((key, norm))
    for key in ("adv", "updated"):
        _check(p.get(key) is None or type(p[key]) is bool)
    for key in ("chat", "count"):
        _check(p.get(key) is None or _count(p[key]))
    for field in ("groupChats", "groupCounts", "crewDates", "crewNew"):
        for gid, value in p.get(field, {}).items():
            _check(gid in GROUPS)
            if field == "crewDates":
                if value:
                    _date(value)
            elif field == "crewNew":
                _check(type(value) is bool)
            else:
                _check(value is None or _count(value))
    _check(isinstance(p.get("history"), list))
    for h in p["history"]:
        _check(h["kind"] in ("task", "reward") and isinstance(h["title"], str))
        _date(h["date"])
        if h.get("groups"):
            _groups(h["groups"])
        _check(all(h.get(k) is None or type(h[k]) is bool for k in ("valid", "excellent")))
        _check(h.get("amount") is None or _count(h["amount"]))


def validate_state(old, new, changes):
    _check(set(changes) <= SECTIONS, "无法写入未知的数据区")
    _safe_fields(changes)
    if "calendarItems" in changes:
        _calendar_items(old.get("calendarItems", []), new["calendarItems"])
    if "agendaGroups" in changes:
        for _, gids in _agenda_overrides(old.get("agenda", []), new["agendaGroups"]):
            _groups(gids)
    if "agendaDeadlines" in changes:
        for row, end in _agenda_overrides(old.get("agenda", []), new["agendaDeadlines"]):
            _date(end)
            _check(end >= _agenda_start(row), "截止日期不能早于排期开始日期")
    if "businessLines" in changes:
        _business_lines(new["businessLines"])
    _check(new["usePlatformRoster"] is True, "仅使用平台名单，请在玩家管理中维护成员")
    indexes = {}
    for key in COLLECTIONS:
        indexes[key] = _index(new[key])
        _check(all(x["id"] in indexes[key] for x in old[key]), "历史记录不能移除，请使用状态变更")
    people = indexes["players"]
    accounts = set()
    for p in people.values():
        _person(p, accounts)
    _check(len(new["rules"]) == len(GROUPS) and {x["gid"] for x in new["rules"]} == GROUPS.keys())
    for rule in new["rules"]:
        _check(rule["chatMin"] is None or _count(rule["chatMin"]))
    for key in ("crewBaseCounts", "crewRules"):
        _check(isinstance(new[key], dict) and new[key].keys() <= GROUPS.keys())
    _check(all(_count(n) for n in new["crewBaseCounts"].values()))
    for r in new["recruits"]:
        _check(r["gid"] in GROUPS and r["status"] in ("已入群", "待筛选", "待邀请", "已邀请", "未通过"))
        _check(isinstance(r["name"], str) and isinstance(r["channel"], str))
        _check(not r.get("pid") or r["pid"] in people)
    for row in new["cases"]:
        _check(row["gid"] in GROUPS and row["pid"] in people)
    if "cases" in changes:
        previous = {row["id"]: row for row in old["cases"]}
        for row in new["cases"]:
            before = previous.get(row["id"], {})
            for field in ("reasonImages", "descImages"):
                if field in row and row[field] != before.get(field, []):
                    _case_images(row[field])
    for key in ("notes", "weekly"):
        _check(isinstance(new[key], dict))
        for day, entries in new[key].items():
            _date(day)
            _check(isinstance(entries, dict))
            for gid, item in entries.items():
                if key == "weekly" and gid == "chatLimit":
                    _check(_count(item) and 1 <= item <= 9999999)
                    continue
                _check(gid in GROUPS)
                if key == "notes":
                    _check(isinstance(item, dict) and all(isinstance(s, str) and len(s) <= 4000 for s in item.values()))
                else:
                    _check(isinstance(item, list) and len({x["pid"] for x in item}) == len(item))
                    _check(all(x["pid"] in people and _count(x["chat"]) and x["chat"] <= 9999999
                               and _count(x["valid"]) and x["valid"] <= 999999 for x in item))
    for task in new["tasks"]:
        draft = task.get("status") == "待发布" and not task.get("archive")
        _groups(task["groups"], allow_empty=draft)
        _check(isinstance(task["title"], str) and (draft or task["title"].strip()))
        _check(all(isinstance(task[k], list) for k in ("audience", "parts", "responses")))
        _check(set(task["audience"]) <= people.keys())
        _check(set(task.get("notices", {})) <= GROUPS.keys())
    for batch in new["crewBatches"]:
        _check(batch["gid"] in GROUPS and batch["kind"] in ("清退", "补员"))
        _check(batch["items"] and all(x["pid"] in people and x["status"] in (
            "待处理", "异常", "已处理", "已失效") for x in batch["items"]))
