"""Authenticated HTTP entry points for the operations workspace."""
import asyncio

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import ValidationError

from app.core import config
from app.core.responses import _make_download_response
from app.schemas.group_operations import LocalContactQuery, OperationsUpdate, PlayerExport, TaskCopyTranslation
from app.services import group_operations as operations
from app.services.audit import audit_log
from app.services.auth import _current_login
from app.services.group_ops_export import export_players
from app.services.group_ops_lark import LocalLarkError, search_contacts
from app.services.group_ops_translation import translate_task_copy

router = APIRouter(prefix="/api/group-operations")


@router.get("")
async def workspace(request: Request, response: Response, version_only: bool = False, logs_only: bool = False):
    response.headers["Cache-Control"] = "no-store"
    if logs_only:
        doc = await asyncio.to_thread(operations.read, await _current_login(request))
        return {"logs": doc["state"]["logs"]}
    result = await asyncio.to_thread(operations.read, await _current_login(request), version_only)
    if not version_only and config.GROUP_OPS_SANDBOX:
        result["platformTranslation"] = callable(getattr(request.app.state, "group_ops_translator", None))
    return result


@router.put("")
async def save(body: OperationsUpdate, request: Request):
    return await asyncio.to_thread(operations.update, await _current_login(request), body)


@router.post("/players/export")
async def download_players(request: Request):
    # Do not echo pasted identifiers or unexpected fields in validation errors.
    try:
        body = PlayerExport.model_validate_json(await request.body())
    except ValidationError:
        raise HTTPException(422, "请选择有效的玩家和群组后再导出，编号不能重复") from None
    data, filename = await asyncio.to_thread(export_players, await _current_login(request), body)
    await audit_log(request, "roster", "导出玩家名单",
                    f"共 {len(body.player_ids)} 位玩家，选择了 {len(body.group_ids)} 个群组")
    response = _make_download_response(
        data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", filename)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@router.post("/translate")
async def translate(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    # Reject invalid requests without echoing announcement text in validation errors.
    try:
        body = TaskCopyTranslation.model_validate_json(await request.body())
    except ValidationError:
        raise HTTPException(422, "请检查公告正文和目标语言，正文不超过 8000 字") from None
    return await translate_task_copy(body, await _current_login(request), request=request)


@router.post("/contacts")
async def contacts(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    headers = request.headers
    if (getattr(request.app.state, "allow_local_contacts", False) is not True
            or not config.GROUP_OPS_SANDBOX or not request.client
            or len(headers.getlist("origin")) != 1 or len(headers.getlist("host")) != 1
            or headers.get("sec-fetch-site", "same-origin") != "same-origin"
            or any(k == "forwarded" or k.startswith("x-forwarded-") for k in headers)):
        raise HTTPException(403, "当前环境不允许查询本机飞书联系人")
    # Keep FastAPI validation errors from echoing the submitted search term.
    try:
        body = LocalContactQuery.model_validate_json(await request.body())
    except ValidationError:
        raise HTTPException(422, "请填写有效的工作台和联系人搜索词") from None
    login = await _current_login(request)
    operations._authorize(login)
    try:
        return await asyncio.to_thread(
            search_contacts, body.query, workspace=body.workspace, expected_workspace=operations._key(login),
            sandbox=config.GROUP_OPS_SANDBOX, client_host=request.client.host, scheme=request.scope["scheme"],
            host=headers["host"], origin=headers["origin"],
        )
    except LocalLarkError as exc:
        raise HTTPException(exc.status_code, exc.detail, headers={"Cache-Control": "no-store"}) from None
