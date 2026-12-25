"""core/parsing:上传文件解析(CSV / Excel → 行数据)。纯无状态工具,不含业务逻辑。"""
import csv
import io
import zipfile
from itertools import islice
from contextlib import closing
from xml.etree.ElementTree import ParseError

import openpyxl


def _parse_csv(content: bytes, *, max_rows: int | None = None) -> list[list]:
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb2312"):
        try:
            text = content.decode(enc)
            reader = csv.reader(io.StringIO(text))
            rows = list(islice(reader, max_rows))
            while rows and all(not c.strip() for c in rows[-1]):
                rows.pop()
            return rows
        except (UnicodeDecodeError, csv.Error):
            continue
    raise ValueError("无法解析 CSV 文件，请确认文件编码为 UTF-8 或 GBK")


def _excel_cell_text(value: object, *, normalize_integer_numbers: bool) -> str:
    if value is None:
        return ""
    # Only normalize actual Excel numbers; text IDs must retain every character.
    if normalize_integer_numbers and isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


_EXCEL_READ_ERRORS = (
    OSError, ValueError, KeyError, ParseError, zipfile.BadZipFile,
    openpyxl.utils.exceptions.InvalidFileException,
)
_EXCEL_READ_ERROR_MESSAGE = "无法解析 .xlsx 文件，请确认文件未损坏且格式正确"


def _open_excel(content: bytes, *, data_only: bool = True):
    try:
        return openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=data_only)
    except _EXCEL_READ_ERRORS as exc:
        raise ValueError(_EXCEL_READ_ERROR_MESSAGE) from exc


def _select_worksheet(workbook, sheet_name: str | None):
    if sheet_name is None:
        worksheet = workbook.active
    else:
        try:
            worksheet = workbook[sheet_name]
        except KeyError as exc:
            raise ValueError(f"找不到工作表：{sheet_name}") from exc
    if worksheet not in workbook.worksheets:
        raise ValueError("当前工作表无法读取表格数据")
    return worksheet


def inspect_excel_sheets(filename: str, content: bytes) -> dict:
    """Inspect worksheet dimensions and headers without creating an upload session."""
    name = filename.lower()
    if name.endswith(".csv"):
        return {"is_excel": False, "sheets": [], "default_sheet": None}
    if not name.endswith(".xlsx"):
        raise ValueError("不支持的文件格式，请上传 .csv 或 .xlsx 文件")

    sheets = []
    with closing(_open_excel(content)) as workbook:
        active = workbook.active
        sheet_indexes = {name: index for index, name in enumerate(workbook.sheetnames)}
        worksheets = [(sheet_indexes[ws.title], ws) for ws in workbook.worksheets]
        visible = [(index, ws) for index, ws in worksheets if ws.sheet_state == "visible"]
        for index, worksheet in visible or worksheets:
            worksheet.reset_dimensions()
            row_count = 0
            col_count = 0
            headers = []
            try:
                for row_index, row in enumerate(worksheet.iter_rows(values_only=True), start=1):
                    for column_index, value in enumerate(row, start=1):
                        if value is None or (isinstance(value, str) and not value.strip()):
                            continue
                        row_count = row_index
                        col_count = max(col_count, column_index)
                        if row_index == 1 and len(headers) < 5:
                            headers.append(str(value).strip()[:30])
            except _EXCEL_READ_ERRORS as exc:
                raise ValueError(_EXCEL_READ_ERROR_MESSAGE) from exc
            sheets.append({
                "name": worksheet.title,
                "index": index,
                "is_active": worksheet is active,
                "row_count": row_count,
                "col_count": col_count,
                "headers_preview": headers,
            })

    default = max(
        (sheet for sheet in sheets if sheet["row_count"] >= 2),
        key=lambda sheet: (sheet["row_count"], sheet["is_active"]),
        default=None,
    )
    if default is None and sheets:
        default = next((sheet for sheet in sheets if sheet["is_active"]), sheets[0])
    default_name = default["name"] if default else None
    return {
        "is_excel": True,
        "sheets": sheets,
        "default_sheet": default_name,
        "recommended_sheet": default_name,
    }


def _parse_excel(
    content: bytes, *, normalize_integer_numbers: bool = False, sheet_name: str | None = None,
    max_rows: int | None = None,
) -> list[list]:
    with closing(_open_excel(content)) as workbook:
        ws = _select_worksheet(workbook, sheet_name)
        ws.reset_dimensions()
        try:
            rows = [
                [_excel_cell_text(c, normalize_integer_numbers=normalize_integer_numbers) for c in row]
                for row in islice(ws.iter_rows(values_only=True), max_rows)
            ]
        except _EXCEL_READ_ERRORS as exc:
            raise ValueError(_EXCEL_READ_ERROR_MESSAGE) from exc
    while rows and all(not c.strip() for c in rows[-1]):
        rows.pop()
    max_cols = max((len(row) for row in rows), default=0)
    if max_cols:
        for row in rows:
            if len(row) < max_cols:
                row.extend([""] * (max_cols - len(row)))
    return rows


def _parse_file(
    filename: str, content: bytes, *, normalize_integer_numbers: bool = False,
    sheet_name: str | None = None, max_rows: int | None = None,
) -> list[list]:
    name_lower = filename.lower()
    if name_lower.endswith(".csv"):
        return _parse_csv(content, max_rows=max_rows)
    elif name_lower.endswith(".xlsx"):
        return _parse_excel(
            content, normalize_integer_numbers=normalize_integer_numbers, sheet_name=sheet_name,
            max_rows=max_rows,
        )
    raise ValueError("不支持的文件格式，请上传 .csv 或 .xlsx 文件")


def parse_file_with_cell_metadata(
    filename: str, content: bytes, *, sheet_name: str | None = None,
) -> tuple[list[list], dict]:
    """Opt-in identity safety metadata; existing survey parsing is unchanged."""
    rows = _parse_file(filename, content, normalize_integer_numbers=True, sheet_name=sheet_name)
    issues: dict[str, str] = {}
    if filename.lower().endswith(".xlsx"):
        with closing(_open_excel(content, data_only=False)) as workbook:
            ws = _select_worksheet(workbook, sheet_name)
            ws.reset_dimensions()
            for row_index, cells in enumerate(ws.iter_rows()):
                for column_index, cell in enumerate(cells):
                    value = cell.value
                    issue = ""
                    if cell.data_type == "f":
                        issue = "身份单元格是公式，请改用原始文本 ID"
                    elif isinstance(value, (int, float)) and not isinstance(value, bool):
                        if isinstance(value, float) and (not value.is_integer() or abs(value) >= 10 ** 15):
                            issue = "数字身份可能已失去精度，请从原始来源补填文本 ID"
                        elif abs(value) >= 10 ** 15:
                            issue = "长 ID 保存为 Excel 数字，无法证明精度完整，请补填文本 ID"
                    if issue:
                        issues[f"{row_index}:{column_index}"] = issue
    return rows, issues
