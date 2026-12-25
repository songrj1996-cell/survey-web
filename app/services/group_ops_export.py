"""Build a player workbook from one authorized, saved operations snapshot."""
from io import BytesIO
import re

from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.cell import Cell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.schemas.group_operations import PlayerExport
from app.services import group_operations
from app.services.group_ops_validation import GROUPS

# Match the member migration template through 设备. Omit notes and demographics.
_MEMBERS = (
    "玩家编号", "玩家昵称", "所属群组", "在群状态", "Discord 账号", "WhatsApp 账号",
    "正式服 ID", "测试服 ID", "入群日期", "地区", "近两月发言数", "名单任务数",
    "资料已更新", "分路", "段位", "常用英雄", "设备",
)
# One row per membership for the bulk-update form, with independent count columns.
_DETAILS = (
    "玩家编号", "所属群组", "近两月发言数", "名单任务数", "当前段位", "玩家昵称",
    "在群状态", "入群日期", "入群批次", "地区", "分路", "生涯最高段位", "常用职业",
    "常用英雄", "设备", "资料已更新", "测试服",
)
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _sheet(book, title, columns, widths):
    sheet = book.create_sheet(title)
    sheet.freeze_panes = "C2"
    sheet.row_dimensions[1].height = 26
    sheet.append(columns)
    for cell, width in zip(sheet[1], widths, strict=True):
        sheet.column_dimensions[get_column_letter(cell.column)].width = width
        cell.fill = PatternFill("solid", fgColor="5544B3")
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(vertical="center")
    return sheet


def _append(sheet, values):
    cells = []
    for index, value in enumerate(values, 1):
        if value is None or value == "":
            cells.append(None)
        elif type(value) is int and abs(value) < 10**15:
            cells.append(value)
        else:
            text = str(value) if type(value) is int else value
            if not isinstance(text, str) or len(text) > 32767 or _INVALID_XML.search(text):
                column = sheet.cell(1, index).value
                raise HTTPException(422, f"「{sheet.title}」第 {sheet.max_row + 1} 行的{column}格式不支持或过长，请检查后再导出")
            cell = Cell(sheet, value=text)
            # Explicit text preserves long IDs, leading zeroes and literal formula-like data.
            cell.data_type = "s"
            cell.number_format = "@"
            cells.append(cell)
    sheet.append(cells)


def _flag(value):
    return None if value is None else ("是" if value else "否")


def _counts(player, gids, field, fallback):
    # Mirror getChat / crewCount. Legacy chat totals are ambiguous for multi-group players.
    values = player.get(field, {})
    result = []
    for gid in gids:
        original = gid == player["groups"][0] and not player.get("crewNew", {}).get(gid)
        if fallback == "chat" and len(player["groups"]) != 1:
            original = False
        result.append(values.get(gid, player.get(fallback) if original else None))
    return result


def _packed(values):
    if len(values) == 1:
        return values[0]
    return "|".join("" if v is None else str(v) for v in values)


def _write_player(members, details, p, gids):
    primary = "WhatsApp" if p["groups"][0] == "wa" else "Discord"
    accounts = p.get("crewAccounts", {primary: p.get("channel")})
    dc = accounts.get("Discord") if any(gid != "wa" for gid in gids) else None
    wa = accounts.get("WhatsApp") if "wa" in gids else None
    status = "在群" if p["active"] else "已离群"
    updated = _flag(p.get("updated"))
    chats = _counts(p, gids, "groupChats", "chat")
    counts = _counts(p, gids, "groupCounts", "count")
    dates = [p.get("crewDates", {}).get(gid, p.get("joined")) for gid in gids]
    _append(members, (
        p["id"], p["name"], "|".join(GROUPS[gid] for gid in gids), status, dc, wa,
        p.get("ori"), p.get("test"), dates[0] if len(gids) == 1 else p.get("joined"),
        p.get("region"), _packed(chats), _packed(counts), updated, p.get("lane"),
        p.get("rank"), p.get("heroes"), p.get("device"),
    ))
    for gid, chat, count, joined in zip(gids, chats, counts, dates, strict=True):
        _append(details, (
            p["id"], GROUPS[gid], chat, count, p.get("rank"), p["name"], status, joined,
            p.get("batch"), p.get("region"), p.get("lane"), p.get("peakRank"), p.get("role"),
            p.get("heroes"), p.get("device"), updated, _flag(p.get("adv")),
        ))


def export_players(login, body: PlayerExport) -> tuple[bytes, str]:
    snapshot = group_operations.read(login)
    if snapshot["workspace"] != body.workspace:
        raise HTTPException(403, "登录账号已变化，请重新载入后再导出")
    if snapshot["version"] != body.version:
        raise HTTPException(409, "平台名单已更新，请重新载入并核对导出范围")
    scope = set(body.group_ids)
    if not scope <= GROUPS.keys():
        raise HTTPException(422, "导出范围包含未知群组，请重新选择")
    players = {p["id"]: p for p in snapshot["state"]["players"]}
    selected = []
    for pid in body.player_ids:
        player = players.get(pid)
        if not player or not scope.intersection(player["groups"]):
            raise HTTPException(422, "部分玩家不存在或不属于所选群组，请重新选择")
        selected.append((player, [gid for gid in player["groups"] if gid in scope]))

    # Return the file directly without keeping an export in platform storage.
    book = Workbook()
    book.remove(book.active)
    members = _sheet(book, "玩家名单", _MEMBERS, (23, 24, 34, 13, 26, 26, 30, 25, 16, 14, 18, 16, 16, 14, 18, 28, 18))
    details = _sheet(book, "分群明细", _DETAILS, (23, 24, 18, 16, 18, 24, 13, 16, 16, 14, 14, 20, 16, 28, 18, 16, 12))
    for player, gids in selected:
        _write_player(members, details, player, gids)
    for sheet in book:
        sheet.auto_filter.ref = sheet.dimensions
    output = BytesIO()
    book.save(output)
    return output.getvalue(), f"玩家名单_{snapshot['today']}.xlsx"
