"""routers/crosstab:倍市得跑数表模式上传接口（HTTP 壳）。

文件解析、列结构生成、session 创建全部在 services/crosstab_service。
后续方案/统计/报告复用 survey 的共享流程，仅上传入口在此。
"""
from fastapi import APIRouter, Depends, File, Form, Request, UploadFile

from app.services.audit import audit_log
from app.services.auth import _current_login
from app.services.crosstab_service import handle_crosstab_upload

from app.services.feature_access import legacy_route_access

router = APIRouter(dependencies=[Depends(legacy_route_access)])


@router.post("/api/upload/crosstab")
async def upload_crosstab(
    request: Request,
    survey_file: UploadFile = File(...),
    data_file: UploadFile = File(...),
    crosstab_file: UploadFile | None = File(None),
    data_sheet_name: str | None = Form(None),
):
    survey_content = await survey_file.read()
    data_content = await data_file.read()
    ct_content = await crosstab_file.read() if crosstab_file is not None else None
    login = await _current_login(request)
    result = await handle_crosstab_upload(
        survey_content, survey_file.filename or "survey.xlsx",
        data_content, data_file.filename or "data.xlsx",
        ct_content,
        (crosstab_file.filename or "crosstab.xlsx") if crosstab_file else None,
        login,
        data_sheet_name=data_sheet_name,
    )
    await audit_log(
        request, "survey", "上传跑数表数据",
        f"问卷：{survey_file.filename or '?'}；数据：{data_file.filename or '?'}；"
        f"跑数表：{(crosstab_file.filename if crosstab_file else '未上传')}；"
        f"样本行数：{result['total_rows']}",
        metadata={
            "session_id": result["session_id"],
            "rows": result["total_rows"],
            "mode": result["mode"],
            "stats_source": result["stats_source"],
        },
    )
    return result
