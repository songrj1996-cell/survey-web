"""飞书导出：OAuth 网页登录 + 用「登录用户」身份把 markdown 报告导成飞书云文档。

设计：
- 用户走 OAuth 授权 → 拿到 user_access_token（归属本人）。
- 用 user_access_token 调 drive 导入接口创建 docx → 文档天然归该用户所有（无需转移 owner）。
- 「核心结论」高亮块（callout）为 best-effort：失败则核心结论以普通段落留在正文，不影响主流程。

所有配置来自环境变量：
  FEISHU_APP_ID / FEISHU_APP_SECRET / FEISHU_BASE / FEISHU_REDIRECT_URI [/ FEISHU_SCOPE]
"""

from __future__ import annotations

import asyncio
import base64
from collections import Counter
from copy import deepcopy
import hashlib
import hmac
import json
import os
import re
import time
from urllib.parse import quote, unquote, urldefrag, urlencode, urlsplit
import uuid

import httpx
from dotenv import load_dotenv

from app.core.report_rich_text import inline_runs
from app.core.runtime_logging import runtime_log

# 自包含:确保 .env 已加载后再读取下方环境变量(不依赖被谁先 import)
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"))

FEISHU_APP_ID       = os.getenv("FEISHU_APP_ID", "")
FEISHU_APP_SECRET   = os.getenv("FEISHU_APP_SECRET", "")
FEISHU_BASE         = os.getenv("FEISHU_BASE", "https://open.feishu.cn/open-apis").rstrip("/")
FEISHU_REDIRECT_URI = os.getenv("FEISHU_REDIRECT_URI", "")
FEISHU_SCOPE        = ""  # 留空用应用默认权限；不要用单一 drive:file:upload 覆盖授权范围


def is_configured() -> bool:
    return bool(FEISHU_APP_ID and FEISHU_APP_SECRET and FEISHU_REDIRECT_URI)


# ── app_access_token（OIDC 换 token 时作鉴权头）──────────────
_app_token_cache: dict = {"value": "", "exp": 0.0}


async def _app_access_token() -> str:
    now = time.time()
    if _app_token_cache["value"] and _app_token_cache["exp"] > now + 60:
        return _app_token_cache["value"]
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(
            f"{FEISHU_BASE}/auth/v3/app_access_token/internal",
            json={"app_id": FEISHU_APP_ID, "app_secret": FEISHU_APP_SECRET},
        )
        data = resp.json()
        if data.get("code") != 0:
            raise RuntimeError(f"获取 app_access_token 失败: {data}")
        _app_token_cache["value"] = data["app_access_token"]
        _app_token_cache["exp"] = now + data.get("expire", 7000)
        return _app_token_cache["value"]


# ── OAuth ────────────────────────────────────────────────────

def build_authorize_url(state: str) -> str:
    params = {
        "app_id": FEISHU_APP_ID,
        "redirect_uri": FEISHU_REDIRECT_URI,
        "state": state,
    }
    if FEISHU_SCOPE:
        params["scope"] = FEISHU_SCOPE
    return f"{FEISHU_BASE}/authen/v1/authorize?{urlencode(params)}"


async def _get_email_via_contact(open_id: str) -> str:
    """用 app_access_token + Contact API 查用户邮箱（需 contact:user.base:readonly）。"""
    try:
        app_token = await _app_access_token()
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                f"{FEISHU_BASE}/contact/v3/users/{open_id}",
                headers={"Authorization": f"Bearer {app_token}"},
                params={"user_id_type": "open_id"},
            )
            data = resp.json()
            if data.get("code") != 0:
                runtime_log(
                    "飞书登录", "warning", "通过飞书通讯录补查邮箱失败",
                    open_id=open_id, code=data.get("code"), status=data.get("msg", ""),
                )
                return ""
            user = data.get("data", {}).get("user", {})
            email = (user.get("email") or user.get("enterprise_email") or "").strip().lower()
            if email:
                runtime_log(
                    "飞书登录", "success", "已通过飞书通讯录补齐登录邮箱",
                    open_id=open_id, email=email,
                )
            else:
                runtime_log(
                    "飞书登录", "warning", "飞书通讯录没有返回邮箱",
                    open_id=open_id, returned_fields=",".join(user.keys()),
                )
            return email
    except Exception as e:
        runtime_log("飞书登录", "warning", "补查飞书邮箱时发生异常", error=e)
        return ""


async def exchange_code(code: str) -> dict:
    """authorization_code → user_access_token，并取用户信息。返回登录态字典。"""
    app_token = await _app_access_token()
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(
            f"{FEISHU_BASE}/authen/v1/oidc/access_token",
            headers={"Authorization": f"Bearer {app_token}",
                     "Content-Type": "application/json; charset=utf-8"},
            json={"grant_type": "authorization_code", "code": code},
        )
        data = resp.json()
        if data.get("code") != 0:
            raise RuntimeError(f"换取 user_access_token 失败: {data}")
        d = data["data"]
        token = d["access_token"]
        info = await _get_user_info(token)
        open_id = info.get("open_id", "")
        email = (info.get("email") or info.get("enterprise_email") or "").strip().lower()
        runtime_log(
            "飞书登录", "info", "已取得飞书登录用户信息",
            open_id=open_id, email=email, has_name=bool(info.get("name", "")),
        )
        # 若 /authen/v1/user_info 未返回邮箱，用 app_access_token + Contact API 补查
        if not email and open_id:
            email = await _get_email_via_contact(open_id)
        return {
            "open_id": open_id,
            "union_id": info.get("union_id", ""),
            "user_id": info.get("user_id", ""),
            "name": info.get("name", ""),
            "email": email,
            "token": token,
            "refresh": d.get("refresh_token", ""),
            "exp": time.time() + int(d.get("expires_in", 7000)),
        }


async def refresh_token(refresh: str) -> dict:
    app_token = await _app_access_token()
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(
            f"{FEISHU_BASE}/authen/v1/oidc/refresh_access_token",
            headers={"Authorization": f"Bearer {app_token}",
                     "Content-Type": "application/json; charset=utf-8"},
            json={"grant_type": "refresh_token", "refresh_token": refresh},
        )
        data = resp.json()
        if data.get("code") != 0:
            raise RuntimeError(f"刷新 token 失败: {data}")
        d = data["data"]
        return {
            "token": d["access_token"],
            "refresh": d.get("refresh_token", refresh),
            "exp": time.time() + int(d.get("expires_in", 7000)),
        }


async def _get_user_info(user_token: str) -> dict:
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(
            f"{FEISHU_BASE}/authen/v1/user_info",
            headers={"Authorization": f"Bearer {user_token}"},
        )
        data = resp.json()
        if data.get("code") != 0:
            raise RuntimeError(f"获取用户信息失败: {data}")
        return data["data"]


# ── 用机器人（app_access_token）创建文档 + 发消息 ──────────────

async def create_doc_via_bot(
    title: str,
    content: str,
    open_id: str | None = None,
    callout_sections: list[dict] | None = None,
    apply_report_format: bool = False,
    block_navigation: dict | list[dict] | None = None,
    player_case_specs: list[dict] | None = None,
    preserve_emphasis: bool = False,
) -> tuple[str, str, str]:
    """用 tenant_access_token 创建文档，返回 (URL, doc_token, doc_type)。
    若提供 open_id，文档创建后转移所有权给该用户（文档移入用户我的空间）。
    """
    content, rich_text = _prepare_rich_import(content, preserve_emphasis=preserve_emphasis)
    fname = f"{title}.md"
    md_bytes = content.encode("utf-8")
    app_token = await _app_access_token()

    # 1. 上传 md 文件
    files = {"file": (fname, md_bytes, "text/markdown")}
    fdata = {"file_name": fname, "parent_type": "explorer", "parent_node": "", "size": str(len(md_bytes))}
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(
            f"{FEISHU_BASE}/drive/v1/files/upload_all",
            headers={"Authorization": f"Bearer {app_token}"},
            files=files, data=fdata,
        )
        res = r.json()
        if res.get("code") != 0:
            raise RuntimeError(f"上传 md 失败 code={res.get('code')} {res.get('msg','')} — 请确认机器人已获取 drive 写入权限")
        file_token = res["data"]["file_token"]

    # 2. 创建导入任务
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.post(
            f"{FEISHU_BASE}/drive/v1/import_tasks",
            headers={"Authorization": f"Bearer {app_token}"},
            json={"file_extension": "md", "file_token": file_token, "type": "docx",
                  "file_name": title, "point": {"mount_type": 1, "mount_key": ""}},
        )
        res = r.json()
        if res.get("code") != 0:
            raise RuntimeError(f"创建导入任务失败: {res}")
        ticket = res["data"]["ticket"]

    # 3. 轮询任务结果
    deadline = asyncio.get_event_loop().time() + 180
    async with httpx.AsyncClient(timeout=10) as client:
        while True:
            r = await client.get(
                f"{FEISHU_BASE}/drive/v1/import_tasks/{ticket}",
                headers={"Authorization": f"Bearer {app_token}"},
            )
            res = r.json()
            if res.get("code") != 0:
                raise RuntimeError(f"查询导入任务失败: {res}")
            task = res["data"]["result"]
            status = task.get("job_status")
            if status in (1, 2):
                if asyncio.get_event_loop().time() > deadline:
                    raise RuntimeError("导入任务超时")
                await asyncio.sleep(1.5)
                continue
            if status == 0 and task.get("token"):
                doc_token = task["token"]
                doc_type = task.get("type") or "docx"
                doc_url = task.get("url") or f"https://feishu.cn/{doc_type}/{doc_token}"
                break
            raise RuntimeError(f"导入失败: status={status} {task.get('job_error_msg','')}")

    # 在结构调整前恢复行内格式。后续卡片、表格和导航均以已恢复的元素为准。
    if rich_text:
        await _restore_rich_import(doc_token, app_token, rich_text)

    # 4. 高亮块处理（best-effort，必须在转移所有权前做，确保机器人仍有编辑权限）
    if callout_sections:
        await apply_callout_sections(doc_token, callout_sections)
    if apply_report_format:
        await apply_report_styles(doc_token, **({"player_case_specs": player_case_specs} if player_case_specs else {}))
    if block_navigation:
        # Resolve final block IDs after structural formatting and before handing
        # ownership to the user, while the bot still has edit permission.
        plans = block_navigation if isinstance(block_navigation, list) else [block_navigation]
        for plan in plans:
            await apply_block_navigation(doc_token, doc_url, plan)

    # 5. 转移所有权给用户（best-effort）
    if open_id:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                await client.post(
                    f"{FEISHU_BASE}/drive/v1/permissions/{doc_token}/members/transfer_owner",
                    headers={"Authorization": f"Bearer {app_token}",
                             "Content-Type": "application/json; charset=utf-8"},
                    params={"type": doc_type},
                    json={"member_type": "openid", "member_id": open_id},
                )
        except Exception:
            pass

    return doc_url, doc_token, doc_type


async def upload_pdf_via_bot(
    title: str,
    content: bytes,
    open_id: str | None = None,
) -> tuple[str, str, str]:
    """Upload a generated PDF to Feishu Drive and return (URL, file_token, type)."""
    safe_title = re.sub(r'[\\/:*?"<>|]', "_", (title or "调研报告").strip())[:120] or "调研报告"
    fname = f"{safe_title}.pdf"
    app_token = await _app_access_token()

    files = {"file": (fname, content, "application/pdf")}
    fdata = {"file_name": fname, "parent_type": "explorer", "parent_node": "", "size": str(len(content))}
    async with httpx.AsyncClient(timeout=120) as client:
        r = await client.post(
            f"{FEISHU_BASE}/drive/v1/files/upload_all",
            headers={"Authorization": f"Bearer {app_token}"},
            files=files,
            data=fdata,
        )
        res = r.json()
        runtime_log(
            "飞书导出",
            "success" if res.get("code") == 0 else "warning",
            "飞书 PDF 上传接口已返回结果",
            code=res.get("code"), status=res.get("msg", ""),
        )
        if res.get("code") != 0:
            raise RuntimeError(
                f"上传 PDF 失败 code={res.get('code')} {res.get('msg', '')}，请确认应用已开通 drive 文件写入权限"
            )
        data = res.get("data") or {}
        file_token = data.get("file_token")
        if not file_token:
            raise RuntimeError(f"上传 PDF 后未返回 file_token: {res}")

    file_url = data.get("url") or data.get("file_url") or f"https://feishu.cn/file/{file_token}"

    if open_id:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                await client.post(
                    f"{FEISHU_BASE}/drive/v1/permissions/{file_token}/members/transfer_owner",
                    headers={
                        "Authorization": f"Bearer {app_token}",
                        "Content-Type": "application/json; charset=utf-8",
                    },
                    params={"type": "file"},
                    json={"member_type": "openid", "member_id": open_id},
                )
        except Exception as e:
            runtime_log(
                "飞书导出", "warning",
                "PDF 已上传，但转移文件所有者失败",
                error=e,
            )

    return file_url, file_token, "file"


class HtmlFileTransferError(RuntimeError):
    """飞书已保存文件，但未能确认所有权转移。"""


async def upload_html_via_bot(
    title: str,
    content: bytes,
    open_id: str | None = None,
) -> tuple[str, str, str]:
    """保留单文件网页的原始字节，直接上传云盘，不走文档导入。"""
    safe_title = re.sub(r'[\x00-\x1f\\/:*?"<>|]', "_", (title or "").strip())[:120] or "调研报告"
    filename = f"{safe_title}.html"
    headers = {"Authorization": f"Bearer {await _app_access_token()}"}
    async with httpx.AsyncClient(timeout=120) as client:
        response = await client.post(
            f"{FEISHU_BASE}/drive/v1/files/upload_all",
            headers=headers,
            files={"file": (filename, content, "text/html; charset=utf-8")},
            data={"file_name": filename, "parent_type": "explorer", "parent_node": "", "size": str(len(content))},
        )
        result = response.json()
        data = result.get("data") or {}
        file_token = data.get("file_token")
        if result.get("code") != 0 or not file_token:
            runtime_log("飞书导出", "error", "上传 HTML 未取得云盘文件编号", code=result.get("code"))
            raise RuntimeError(f"上传 HTML 失败 code={result.get('code')}")

        if open_id:
            try:
                transfer = await client.post(
                    f"{FEISHU_BASE}/drive/v1/permissions/{quote(file_token, safe='')}/members/transfer_owner",
                    headers=headers,
                    params={"type": "file"},
                    json={"member_type": "openid", "member_id": open_id},
                    timeout=10,
                )
                transfer_result = transfer.json()
                code = transfer_result.get("code") if isinstance(transfer_result, dict) else None
            except (httpx.HTTPError, ValueError) as exc:
                raise HtmlFileTransferError("未收到有效的所有权转移结果") from exc
            if code != 0:
                raise HtmlFileTransferError(f"转移 HTML 文件所有权失败 code={code}")

    file_url = data.get("url") or data.get("file_url")
    if not file_url:
        base = urlsplit(FEISHU_BASE)
        file_url = f"{base.scheme}://{base.netloc.removeprefix('open.')}/file/{quote(file_token, safe='')}"
    return file_url, file_token, "file"


class HtmlDocumentError(RuntimeError):
    """创建交互式文档失败，仅携带操作名称和数字错误码。"""


def _html_doc_result(response: httpx.Response, action: str) -> dict:
    """飞书可能用 HTTP 200 返回业务错误，两个状态都需要确认。"""
    try:
        result = response.json()
    except ValueError as exc:
        raise HtmlDocumentError(f"{action}失败，飞书未返回有效结果") from exc
    code = result.get("code") if isinstance(result, dict) else None
    if not response.is_success or type(code) is not int or code != 0:
        reason = f"飞书错误码 {code}" if type(code) is int and code else f"HTTP {response.status_code}，未确认成功"
        raise HtmlDocumentError(f"{action}失败，{reason}")
    return result.get("data") or {}


def _html_doc_file_blocks(children: list[dict]) -> tuple[str, str | None]:
    """文件块可直接返回，或作为 view 的子块编号（也兼容内联子块）。"""
    file_id = next((block["block_id"] for block in children
                    if block.get("block_type") == 23 and block.get("block_id")), None)
    for block in children:
        if block.get("block_type") == 33:
            for child in block.get("children") or []:
                if isinstance(child, dict) and child.get("block_type", 23) == 23:
                    child = child.get("block_id")
                if isinstance(child, str) and child and (not file_id or child == file_id):
                    return child, block.get("block_id")
    if file_id:
        # A parent_id alone does not tell us whether the parent is a view.
        return file_id, None
    raise HtmlDocumentError("飞书未返回 HTML 文件块编号")


async def _find_html_doc_view(client: httpx.AsyncClient, headers: dict, blocks: str, file_id: str) -> str:
    """绑定后按文件编号查找外层视图，兼容父子块分属不同页的响应。"""
    params = {"page_size": 500}
    seen_tokens = set()
    views = set()
    parent_id = None
    while True:
        response = await client.get(blocks, headers=headers, params=params, timeout=10)
        page = _html_doc_result(response, "查询 HTML 预览视图")
        for block in page.get("items") or []:
            block_id = block.get("block_id")
            if block.get("block_type") == 23 and block_id == file_id:
                parent_id = block.get("parent_id")
            elif block.get("block_type") == 33 and block_id:
                views.add(block_id)
                for child in block.get("children") or []:
                    if (child.get("block_id") if isinstance(child, dict) else child) == file_id:
                        return block_id
        if parent_id in views:
            return parent_id
        if not page.get("has_more"):
            raise HtmlDocumentError("未找到包裹 HTML 文件的视图块")
        token = page.get("page_token")
        if not token or token in seen_tokens:
            raise HtmlDocumentError("查询 HTML 预览视图时飞书返回的分页信息无效")
        seen_tokens.add(token)
        params = {"page_size": 500, "page_token": token}


async def create_html_embedded_doc_via_bot(
    title: str, html_bytes: bytes, open_id: str | None = None,
) -> tuple[str, str, str]:
    """将 HTML 作为新文档的文件块上传、绑定，成功后将文档转给用户。"""
    safe_title = re.sub(r'[\x00-\x1f\\/:*?"<>|]', "_", title.strip())[:120] or "调研报告"
    filename = f"{safe_title}.html"
    headers = {"Authorization": f"Bearer {await _app_access_token()}"}
    documents = f"{FEISHU_BASE}/docx/v1/documents"
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(documents, headers=headers, json={"title": title})
        data = _html_doc_result(response, "创建飞书文档")
        document = data.get("document") or data
        doc_id = document.get("document_id")
        if not doc_id:
            raise HtmlDocumentError("飞书未返回文档编号")
        doc_key = quote(doc_id, safe="")
        blocks = f"{documents}/{doc_key}/blocks"
        response = await client.post(
            f"{blocks}/{doc_key}/children", headers=headers,
            json={"children": [{"block_type": 23, "file": {}}]},
        )
        children = _html_doc_result(response, "创建 HTML 文件块").get("children") or []
        file_id, view_id = _html_doc_file_blocks(children)

        response = await client.post(
            f"{FEISHU_BASE}/drive/v1/medias/upload_all", headers=headers,
            data={"file_name": filename, "parent_type": "docx_file", "parent_node": file_id,
                  "size": str(len(html_bytes))},
            files={"file": (filename, html_bytes, "text/html; charset=utf-8")}, timeout=120,
        )
        token = _html_doc_result(response, "上传 HTML 素材").get("file_token")
        if not token:
            raise HtmlDocumentError("飞书未返回 HTML 素材编号")
        response = await client.patch(
            f"{blocks}/{quote(file_id, safe='')}", headers=headers, json={"replace_file": {"token": token}},
        )
        _html_doc_result(response, "绑定 HTML 文件块")

        try:
            if not view_id:
                view_id = await _find_html_doc_view(client, headers, blocks, file_id)
            response = await client.patch(
                f"{blocks}/{quote(view_id, safe='')}", headers=headers,
                json={"update_view": {"view_type": 2}}, timeout=10,
            )
            _html_doc_result(response, "切换 HTML 预览视图")
        except Exception as exc:
            # HtmlDocumentError 只含安全的操作说明和错误码，网络异常不记录原文。
            runtime_log("飞书导出", "warning", "未能切换到预览视图，已保留 HTML 文件块",
                        error=str(exc) if isinstance(exc, HtmlDocumentError) else type(exc).__name__)

        if open_id:
            try:
                response = await client.post(
                    f"{FEISHU_BASE}/drive/v1/permissions/{doc_key}/members/transfer_owner",
                    headers=headers, params={"type": "docx"},
                    json={"member_type": "openid", "member_id": open_id}, timeout=10,
                )
                _html_doc_result(response, "转移飞书文档所有权")
            except Exception as exc:
                raise HtmlFileTransferError("已嵌入 HTML，但未能确认飞书文档所有权转移成功") from exc

    base = urlsplit(FEISHU_BASE)
    doc_url = (document.get("url") or data.get("url")
               or f"{base.scheme}://{base.netloc.removeprefix('open.')}/docx/{doc_key}")
    return doc_url, doc_id, "docx"


async def send_message_to_user(open_id: str, text: str) -> None:
    """用机器人发送文本消息给指定用户。"""
    import json as _json
    try:
        app_token = await _app_access_token()
        async with httpx.AsyncClient(timeout=10) as client:
            await client.post(
                f"{FEISHU_BASE}/im/v1/messages",
                params={"receive_id_type": "open_id"},
                headers={"Authorization": f"Bearer {app_token}",
                         "Content-Type": "application/json; charset=utf-8"},
                json={"receive_id": open_id, "msg_type": "text",
                      "content": _json.dumps({"text": text}, ensure_ascii=False)},
            )
    except Exception as e:
        runtime_log("飞书通知", "warning", "发送飞书通知失败", error=e)


# ── 用用户身份创建文档（旧方案，保留备用）────────────────────────

async def _upload_md(user_token: str, filename: str, content: bytes) -> str:
    files = {"file": (filename, content, "text/markdown")}
    data = {"file_name": filename, "parent_type": "explorer", "parent_node": "", "size": str(len(content))}
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(
            f"{FEISHU_BASE}/drive/v1/files/upload_all",
            headers={"Authorization": f"Bearer {user_token}"},
            files=files, data=data,
        )
        r = resp.json()
        if r.get("code") != 0:
            code = r.get("code")
            msg = r.get("msg", "")
            hint = ""
            if code in (99991663, 99991664, 230003, 99991400):
                hint = "（可能原因：drive 文件权限未开通，请在飞书开放平台为应用申请 drive:drive:write 权限并审批）"
            raise RuntimeError(f"上传 md 到飞书云空间失败 code={code} msg={msg}{hint}")
        return r["data"]["file_token"]


async def _import_task(user_token: str, file_token: str, name: str) -> str:
    body = {
        "file_extension": "md", "file_token": file_token, "type": "docx",
        "file_name": name.removesuffix(".md"),
        "point": {"mount_type": 1, "mount_key": ""},
    }
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(
            f"{FEISHU_BASE}/drive/v1/import_tasks",
            headers={"Authorization": f"Bearer {user_token}"}, json=body,
        )
        r = resp.json()
        if r.get("code") != 0:
            code = r.get("code")
            msg = r.get("msg", "")
            raise RuntimeError(
                "创建飞书云文档导入任务失败 "
                f"code={code} msg={msg}；请确认应用已开通“查看、创建云文档导入任务”权限，"
                "且当前用户已退出后重新登录授权"
            )
        return r["data"]["ticket"]


async def _poll_import(user_token: str, ticket: str, timeout_seconds: int = 180) -> dict:
    deadline = asyncio.get_event_loop().time() + timeout_seconds
    async with httpx.AsyncClient(timeout=10) as client:
        while True:
            resp = await client.get(
                f"{FEISHU_BASE}/drive/v1/import_tasks/{ticket}",
                headers={"Authorization": f"Bearer {user_token}"},
            )
            r = resp.json()
            if r.get("code") != 0:
                code = r.get("code")
                msg = r.get("msg", "")
                raise RuntimeError(
                    "查询飞书云文档导入任务失败 "
                    f"code={code} msg={msg}；请确认应用已开通“查看、创建云文档导入任务”权限，"
                    "且当前用户已退出后重新登录授权"
                )
            task = r["data"]["result"]
            # 注意：job_status 0=成功、1/2=处理中、其他=错误（与直觉相反）
            status = task.get("job_status")
            if status in (1, 2):
                if asyncio.get_event_loop().time() > deadline:
                    raise RuntimeError("导入任务超时")
                await asyncio.sleep(1.5)
                continue
            if status == 0 and task.get("token"):
                return {"token": task["token"], "type": task.get("type", "docx"), "url": task.get("url")}
            raise RuntimeError(f"导入任务失败: status={status}, msg={task.get('job_error_msg')}")


async def create_doc_as_user(title: str, content: str, user_token: str) -> tuple[str, str]:
    """以登录用户身份导入 markdown → docx，返回 (url, doc_token)。文档归该用户所有。"""
    content, rich_text = _prepare_rich_import(content)
    fname = f"{title}.md"
    file_token = await _upload_md(user_token, fname, content.encode("utf-8"))
    ticket = await _import_task(user_token, file_token, fname)
    res = await _poll_import(user_token, ticket)
    doc_token = res["token"]
    if rich_text:
        await _restore_rich_import(doc_token, user_token, rich_text)
    doc_type = res.get("type") or "docx"
    url = res.get("url") or f"https://feishu.cn/{doc_type}/{doc_token}"
    return url, doc_token


# ── 报告飞书样式（best-effort）─────────────────────────────────
# 飞书 Docx v1 的块类型和颜色枚举。
_BT_TEXT = 2
_BT_HEADING2 = 4
_BT_BULLET = 12
_BT_ORDERED = 13
_BT_QUOTE = 15
_BT_CALLOUT = 19
_BT_DIVIDER = 22
_BT_TABLE = 31
_BT_QUOTE_CONTAINER = 34
_FONT_RED = 1
_FONT_ORANGE = 2
_FONT_BLUE = 5
_FONT_PURPLE = 6
_FONT_GRAY = 7
_REPORT_CALLOUT_STYLES = {
    "background": {"background_color": 7, "border_color": 7, "emoji_id": "clipboard"},
    "core": {"background_color": 6, "border_color": 6, "emoji_id": "pushpin"},
    "summary": {"background_color": 5, "border_color": 5, "emoji_id": "bookmark_tabs"},
    "player_case": {"background_color": 7, "border_color": 7, "emoji_id": "speech_balloon"},
}
_HEADING_KEYS = tuple(f"heading{i}" for i in range(1, 10))
_CORE_TITLE_RE = re.compile(r"^(?:[一二三四五六七八九十\d]+[、.．)）]\s*)?核心结论$")
_DETAIL_DIVIDER_TEXT = "以下为详细信息，各位可以按需查看"
_DETAIL_DIVIDER_RE = re.compile(rf"^(?:-{{3,}}\s*)?{_DETAIL_DIVIDER_TEXT}(?:\s*-{{3,}})?$")
_SAMPLE_NOTE_RE = re.compile(r"^本次调研共收集\s*\d+\s*份有效(?:回复|回答)")
_CASE_LABEL = "典型玩家案例"
_PRIORITY_COLORS = {"P0": _FONT_RED, "P1": _FONT_PURPLE, "P2": _FONT_GRAY}
_SUMMARY_TITLE_RE = re.compile(r"^(?:本节总结|本章总结|章节总结|本部分总结)\s*[:：]?$")
_LIST_KEYS = ("bullet", "ordered")
_TEXT_BLOCK_KEYS = (*_HEADING_KEYS, "text", *_LIST_KEYS, "quote")


def _text_element(content: str, **style) -> dict:
    run: dict = {"content": content}
    clean_style = {key: value for key, value in style.items() if value is not None}
    if clean_style:
        run["text_element_style"] = clean_style
    return {"text_run": run}


def _markdown_inline_elements(text: str, base_style: dict | None = None) -> list[dict]:
    """显式行内格式优先于卡片、标题等默认样式。"""
    base = base_style or {}
    return [
        _text_element(content, **{**base, **style})
        for content, style in inline_runs(str(text or ""))
    ] or [_text_element("", **base)]


_IMPORT_MARKER = re.compile(r"ReportRun[0-9a-f]{32}End")
_RICH_TAG = re.compile(r"</?(?:span|u|s|del|strike|i|em|b|strong)\b", re.I)
_BLOCK_PREFIX = re.compile(r"^[ \t]*(?:>[ \t]*)*(?:(?:#{1,6}|[-*+]|\d{1,9}[.)])[ \t]+)?")
_TABLE_RULE = re.compile(r"\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?")


def _prepare_rich_import(content: str, *, preserve_emphasis: bool = False) -> tuple[str, dict[str, list[dict]]]:
    """飞书原生导入负责块结构。用唯一标记区分内容相同但样式不同的段落和单元格。"""
    replacements = {}

    def protect(field: str, *, cell: bool = False) -> str:
        raw = field.strip()
        tags = _RICH_TAG.search(raw)
        if not tags and "~~" not in raw and "*" not in raw and "__" not in raw:
            return field
        text = re.sub(r"\\([\\|])", r"\1", raw) if cell else raw
        elements = _markdown_inline_elements(text)
        # 机器稿普通加粗沿用原生导入。手工版逐段恢复并核对每一种显式格式。
        if not tags and not any(
            style.get("italic") or style.get("strikethrough") or (preserve_emphasis and style.get("bold"))
            for style in (item["text_run"].get("text_element_style", {}) for item in elements)
        ):
            return field
        key = f"ReportRun{uuid.uuid4().hex}End"
        replacements[key] = elements
        return field.replace(raw, key, 1)

    def protect_row(body: str) -> str:
        cells = []
        start = 0
        for match in re.finditer(r"\\.|[|]", body):
            if match[0] == "|":
                cells.append(protect(body[start:match.start()], cell=True))
                start = match.end()
        cells.append(protect(body[start:], cell=True))
        return "|".join(cells)

    lines = content.splitlines(keepends=True)
    fence = ""
    in_table = False
    for i, line in enumerate(lines):
        prefix = _BLOCK_PREFIX.match(line)[0]
        body = line[len(prefix):]
        marker = re.match(r"(\x60{3,}|~{3,})(.*)", body)
        if fence or marker:
            if not fence:
                fence = marker[1]
            elif marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            in_table = False
            continue
        if not in_table and "|" in body and i + 1 < len(lines):
            rule = lines[i + 1].lstrip(" \t>").rstrip()
            in_table = "|" in rule and bool(_TABLE_RULE.fullmatch(rule))
        if "|" not in body:
            in_table = False
        # 原有整段斜体引用（包括自动添加的免责声明）已有原生导入和引用样式保障。
        if not preserve_emphasis and not in_table and ">" in prefix and re.fullmatch(r"\*[^*<~]+\*", body.strip()):
            continue
        lines[i] = prefix + (protect_row(body) if in_table else protect(body))
    return "".join(lines), replacements


def _element_slice(elements: list[dict], start: int, stop: int) -> list[dict]:
    """按文本偏移截取原元素，保留链接等样式，非文字元素各占一个位置。"""
    if stop <= start:
        return []
    result = []
    offset = 0
    for element in elements:
        run = element.get("text_run")
        text = run["content"] if run else "\ufffc"
        end = offset + len(text)
        if start <= offset and end <= stop:
            result.append(element)
        elif run and offset < stop and end > start:
            result.append({**element, "text_run": {
                **run, "content": text[max(start - offset, 0):stop - offset],
            }})
        offset = end
    return result


def _rich_import_updates(blocks: list[dict], replacements: dict[str, list[dict]]) -> list[dict]:
    """遍历全部块（含表格和嵌套列表），允许导入器合并行或把同一标记拆成多个元素。"""
    remaining = dict(replacements)
    updates = []
    for block in blocks:
        key = next((key for key in _TEXT_BLOCK_KEYS if key in block), None)
        if not key:
            continue
        elements = block[key].get("elements", [])
        text = "".join(e.get("text_run", {}).get("content", "\ufffc") for e in elements)
        cursor = 0
        restored = []
        for match in _IMPORT_MARKER.finditer(text):
            if match[0] not in replacements:
                continue
            if match[0] not in remaining:
                raise RuntimeError("飞书重复导入了带格式的文字，请重新导出。")
            restored.extend(_element_slice(elements, cursor, match.start()))
            restored.extend(remaining.pop(match[0]))
            cursor = match.end()
        if cursor:
            restored.extend(_element_slice(elements, cursor, len(text)))
            updates.append({"block_id": block["block_id"], "update_text_elements": {"elements": restored}})
    if remaining:
        raise RuntimeError("未能在飞书文档中定位全部带格式的文字，请重新导出。")
    return updates


def _rich_import_confirmed(blocks: list[dict], updates: list[dict]) -> bool:
    """按块 ID、字符和指定样式回读核对，允许飞书拆分或合并相邻的相同格式。"""
    by_id = {block["block_id"]: block for block in blocks}
    keys = ("bold", "italic", "underline", "strikethrough", "text_color", "background_color")

    def characters(elements):
        for element in elements:
            run = element.get("text_run", {})
            style = run.get("text_element_style", {})
            flags = {key: style[key] for key in keys if style.get(key)}
            for char in run.get("content", "\ufffc"):
                yield char, flags

    for update in updates:
        block = by_id.get(update["block_id"], {})
        key = next((key for key in _TEXT_BLOCK_KEYS if key in block), None)
        if not key:
            return False
        expected = characters(update["update_text_elements"]["elements"])
        actual = characters(block[key].get("elements", []))
        for char, style in expected:
            original, current = next(actual, (None, {}))
            if char != original or not style.items() <= current.items():
                return False
        if next(actual, None) is not None:
            return False
    return True


async def _restore_rich_import(doc_token: str, token: str, replacements: dict[str, list[dict]]) -> None:
    """手工格式必须写入成功后才能继续处理文档和转交所有权。"""
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"}
    runtime_log("飞书导出", "progress", f"正在恢复 {len(replacements)} 处文字格式")
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            blocks = await _list_doc_blocks(client, headers, doc_token)
            updates = _rich_import_updates(blocks, replacements)
            await _batch_report_updates(client, headers, doc_token, updates, "文字格式", required=True)
            if not _rich_import_confirmed(await _list_doc_blocks(client, headers, doc_token), updates):
                raise RuntimeError("飞书返回的正文或样式与写入内容不一致。")
    except Exception as exc:
        runtime_log("飞书导出", "error", "文字格式恢复失败，已停止导出", error_type=type(exc).__name__)
        raise RuntimeError("飞书文档的文字格式未能完整恢复，请重新导出。") from exc
    runtime_log("飞书导出", "success", f"已恢复 {len(replacements)} 处文字格式")


def _text_block(
    content: str,
    block_type: int = _BT_TEXT,
    *,
    element_style: dict | None = None,
    block_style: dict | None = None,
) -> dict:
    key = {
        _BT_TEXT: "text",
        _BT_BULLET: "bullet",
        _BT_ORDERED: "ordered",
        _BT_QUOTE: "quote",
    }.get(block_type, "text")
    return {
        "block_type": block_type,
        key: {
            "elements": _markdown_inline_elements(content, element_style),
            "style": dict(block_style or {}),
        },
    }


def _clean_core_group_title(title: str) -> str:
    clean = re.sub(
        r"^Part\s*\d+\s*[:：.、-]?\s*",
        "",
        str(title or "").strip(),
        flags=re.IGNORECASE,
    )
    clean = re.sub(r"\s*[:：]\s*关键发现\s*$", "", clean)
    return clean.strip() or str(title or "").strip()


def _is_sample_note(text: str) -> bool:
    return bool(_SAMPLE_NOTE_RE.match(text.strip().removeprefix(">").lstrip().lstrip("*").lstrip()))


def _color_leading_bold_runs(elements: list[dict], color: int = _FONT_PURPLE) -> list[dict]:
    length = 0
    for element in elements:
        run = element.get("text_run", {})
        if not run.get("text_element_style", {}).get("bold"):
            break
        length += len(run["content"])
    if not length:
        return elements
    return _style_text_elements(elements, {}, prefix_length=length, prefix_style={"text_color": color})


def _core_callout_children(lines: list[str], *, player_cases: bool = False) -> list[dict]:
    """用富文本子标题、引用和原生嵌套列表保留核心结论框内的阅读层级。"""
    children: list[dict] = []
    list_stack: list[tuple[int, dict]] = []
    for raw in lines:
        raw_text = str(raw or "").rstrip()
        text = raw_text.strip()
        if not text or text.startswith("<!--"):
            continue
        if text == "---" or re.match(r"^##\s+核心结论\s*$", text) or _is_sample_note(text):
            list_stack.clear()
            continue
        bullet = re.match(r"^[-+*•]\s+(.+)$", text)
        rich_ordered = re.fullmatch(r"\*\*\d+[.)、]\s*(.+?)\*\*(.*)", text)
        ordered = re.match(r"^\d+[.)、]\s*(.+)$", text)
        if bullet or ordered or rich_ordered:
            indent_width = len(raw_text) - len(raw_text.lstrip(" \t"))
            while list_stack and list_stack[-1][0] >= indent_width:
                list_stack.pop()
            if bullet:
                item = _text_block(bullet[1], _BT_BULLET)
            else:
                content = f"**{rich_ordered[1]}**{rich_ordered[2]}" if rich_ordered else ordered[1]
                item = _text_block(content, _BT_ORDERED)
                if not list_stack:
                    item["ordered"]["elements"] = _color_leading_bold_runs(item["ordered"]["elements"])
            if list_stack:
                list_stack[-1][1].setdefault("children", []).append(item)
            else:
                children.append(item)
            list_stack.append((indent_width, item))
            continue
        list_stack.clear()
        heading = re.match(r"^#{1,6}\s+(.+?)\s*$", text)
        if heading:
            title = heading.group(1).strip()
            if title == "总体判断":
                continue
            title = _clean_core_group_title(title)
            children.append(_text_block(
                title,
                element_style={"bold": True, "text_color": _FONT_PURPLE},
            ))
            continue
        if player_cases and text == f"**{_CASE_LABEL}**":
            children.append(_text_block(_CASE_LABEL, element_style={"bold": True, "text_color": _FONT_GRAY}))
            continue
        quote = re.match(r"^>\s*(.+)$", text)
        if quote:
            children.append(_text_block(quote.group(1), _BT_QUOTE))
            continue
        paragraph = _text_block(text)
        paragraph["text"]["elements"] = _color_leading_bold_runs(paragraph["text"]["elements"])
        children.append(paragraph)
    return children


def _block_text(block: dict) -> str:
    for key in _TEXT_BLOCK_KEYS:
        data = block.get(key)
        if isinstance(data, dict):
            return "".join(e.get("text_run", {}).get("content", "") for e in data.get("elements", []))
    return ""


def _heading_level(block: dict) -> int:
    for i, key in enumerate(_HEADING_KEYS, 1):
        if key in block:
            return i
    return 0


def _empty_heading(block: dict) -> bool:
    """Only discard blank headings, never embedded content or child blocks."""
    level = _heading_level(block)
    if not level or block.get("children") or _block_text(block).strip():
        return False
    return all(set(element) == {"text_run"} for element in block[f"heading{level}"].get("elements", []))


async def _list_doc_blocks(client: httpx.AsyncClient, headers: dict, doc_token: str) -> list[dict]:
    blocks = []
    page_token = ""
    while True:
        params = {"page_size": 500}
        if page_token:
            params["page_token"] = page_token
        resp = await client.get(
            f"{FEISHU_BASE}/docx/v1/documents/{doc_token}/blocks",
            headers=headers, params=params,
        )
        r = resp.json()
        if r.get("code") != 0:
            runtime_log("飞书导出", "warning", "读取文档块失败，相关样式或跳转设置已跳过",
                        code=r.get("code"))
            return []
        blocks.extend(r["data"]["items"])
        page_token = r["data"].get("page_token") or ""
        if not r["data"].get("has_more"):
            break
    return blocks


def _root_doc_blocks(blocks: list[dict], doc_token: str) -> list[dict]:
    by_id = {block["block_id"]: block for block in blocks}
    children = by_id.get(doc_token, {}).get("children")
    if children is not None and all(child in by_id for child in children):
        return [by_id[child] for child in children]
    root = [block for block in blocks if block.get("parent_id") == doc_token]
    return root or [block for block in blocks if block.get("block_id") != doc_token]


async def _doc_edit(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    headers: dict,
    payload: dict,
) -> dict:
    """执行飞书文档编辑并对官方限频错误做短暂退避。"""
    last: dict = {}
    for attempt in range(4):
        response = await client.request(method, url, headers=headers, json=payload)
        try:
            last = response.json()
        except Exception:
            last = {"code": response.status_code, "msg": response.text[:200]}
        if response.status_code != 429 and last.get("code") != 99991400:
            return last
        await asyncio.sleep(0.5 * (2 ** attempt))
    return last


def _link_text_elements(elements: list[dict], links: list[dict], targets: dict[str, str]) -> list[dict]:
    """Split only linked spans, preserving every character and existing style.

    Offsets are Python string offsets in the complete text, not API UTF-16
    indices: the API receives the resulting whole elements array.
    """
    if any(set(element) != {"text_run"} for element in elements):
        raise ValueError("navigation requires plain text runs")
    content = "".join(element["text_run"]["content"] for element in elements)
    spans = sorted(links, key=lambda link: link["start"])
    previous_end = 0
    for span in spans:
        if not 0 <= previous_end <= span["start"] < span["end"] <= len(content):
            raise ValueError("invalid or overlapping navigation span")
        if span["target"] not in targets:
            raise ValueError("missing navigation target")
        previous_end = span["end"]
    result = []
    offset = 0
    for element in elements:
        text = element["text_run"]["content"]
        end = offset + len(text)
        cuts = sorted({offset, end, *(pos for span in spans for pos in (span["start"], span["end"]) if offset < pos < end)})
        if not text:
            result.append(deepcopy(element))
        for start, stop in zip(cuts, cuts[1:]):
            piece = deepcopy(element)
            run = piece["text_run"]
            run["content"] = text[start - offset:stop - offset]
            for span in spans:
                if span["start"] <= start and stop <= span["end"]:
                    style = run.setdefault("text_element_style", {})
                    url = targets[span["target"]]
                    if style.get("link"):
                        if unquote(style["link"].get("url", "")) != unquote(url):
                            raise ValueError("navigation overlaps an existing link")
                    else:
                        style["link"] = {"url": url}
                    break
            result.append(piece)
        offset = end
    return result


def _partial_navigation_links(node: dict, elements: list[dict], targets: dict[str, str]) -> list[dict]:
    """Map planned spans to the original runs without changing imported whitespace."""
    text = "".join(element["text_run"]["content"] for element in elements)
    planned = node["text"]
    leading = len(text) - len(text.lstrip())
    offsets = None
    if text.strip() != planned:
        # The normalized index guarantees identical words. Only non-space
        # characters have unambiguous positions inside changed whitespace.
        offsets = dict(zip(
            (i for i, char in enumerate(planned) if not char.isspace()),
            (i for i, char in enumerate(text) if not char.isspace()),
            strict=True,
        ))

    existing = []
    offset = 0
    for element in elements:
        run = element["text_run"]
        end = offset + len(run["content"])
        link = run.get("text_element_style", {}).get("link")
        if link and end > offset:
            existing.append((offset, end, unquote(link.get("url", ""))))
        offset = end

    links = []
    previous_end = 0
    for link in sorted(node["links"], key=lambda item: item["start"]):
        start, end = link["start"], link["end"]
        url = targets.get(link["target"])
        if not url or not 0 <= start < end <= len(planned):
            continue
        if offsets is None:
            start, end = start + leading, end + leading
        elif start in offsets and end - 1 in offsets:
            start, end = offsets[start], offsets[end - 1] + 1
        else:
            continue
        if start < previous_end or any(
            left < end and start < right and other != unquote(url)
            for left, right, other in existing
        ):
            continue
        links.append(dict(link, start=start, end=end))
        previous_end = end
    return links


def _block_navigation_updates(blocks: list[dict], doc_token: str, doc_url: str, plan: dict) -> list[dict]:
    """Resolve strict evidence plans or independently verifiable chapter links.

    Section headings stay at the root even when the source text is in a callout.
    """
    partial = plan.get("allow_partial_resolution", False)
    base_url = urldefrag(doc_url)[0]
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"https", "http"} or not parsed.netloc:
        raise ValueError("invalid document URL")
    root = [block for block in blocks if block.get("parent_id") == doc_token]
    document = next((block for block in blocks if block.get("block_id") == doc_token), {})
    if document.get("children"):
        by_id = {block["block_id"]: block for block in root}
        if set(document["children"]) != set(by_id):
            raise ValueError("incomplete document blocks")
        root = [by_id[block_id] for block_id in document["children"]]
    if not root:
        raise ValueError("missing document blocks")
    headings = []
    section = -1
    candidates: dict[tuple, list[dict]] = {}
    root_sections = {}

    def index_block(block: dict, section: int, kinds: tuple[str, ...]):
        for kind in kinds:
            if kind in block:
                key = (section, kind, _block_text(block).strip())
                candidates.setdefault(key, []).append(block)

    body_kinds = ("text", "bullet", "ordered")
    for block in root:
        level = _heading_level(block)
        if level and _block_text(block).strip():
            heading_kind = f"heading{level}"
            headings.append({"kind": heading_kind, "text": _block_text(block).strip()})
            section += 1
            if level <= 6:
                index_block(block, section, (heading_kind,))
        index_block(block, section, body_kinds)
        root_sections[block["block_id"]] = section
    same_headings = headings == plan["headings"]
    if not same_headings and not partial:
        raise ValueError("document headings do not match navigation plan")
    if plan.get("include_nested"):
        in_table = set()
        for block in _report_body_blocks(blocks, doc_token):
            if partial and ("table" in block or block.get("block_type") == _BT_TABLE or block.get("parent_id") in in_table):
                in_table.add(block["block_id"])
                continue
            if block["block_id"] in root_sections:
                section = root_sections[block["block_id"]]
            else:
                index_block(block, section, body_kinds)
    by_text, by_normalized_text = {}, {}
    if partial:
        for (section, kind, text), group in candidates.items():
            if not same_headings:
                by_text.setdefault((kind, text), []).extend(group)
            normalized = (kind, " ".join(text.split()))
            by_normalized_text.setdefault(normalized, []).extend((section, block) for block in group)

    resolved = {}
    block_counts = Counter()
    key_counts = Counter(node["key"] for node in plan["nodes"])
    for node in plan["nodes"]:
        kind, text = node["kind"], node["text"]
        if same_headings:
            matches = candidates.get((node["section"], kind, text), [])
        else:
            matches = by_text.get((kind, text), [])
        if partial and not matches and node["links"]:
            normalized = by_normalized_text.get((kind, " ".join(text.split())), [])
            if len(normalized) == 1 and (not same_headings or normalized[0][0] == node["section"]):
                matches = [normalized[0][1]]
        if len(matches) != 1 or not matches[0].get("block_id"):
            if partial:
                continue
            raise ValueError("missing or ambiguous navigation block")
        block = matches[0]
        block_counts[block["block_id"]] += 1
        if key_counts[node["key"]] > 1 or block_counts[block["block_id"]] > 1:
            if partial:
                continue
            raise ValueError("duplicate navigation block")
        elements = block[kind].get("elements", [])
        if any(set(element) != {"text_run"} for element in elements):
            if partial:
                continue
            raise ValueError("unsupported navigation text elements")
        resolved[node["key"]] = block
    # Two plan nodes may collapse onto the same imported text. Neither wins.
    if partial:
        resolved = {key: block for key, block in resolved.items() if block_counts[block["block_id"]] == 1}
    targets = {}
    for node in plan["nodes"]:
        block = resolved.get(node["key"])
        # A heading can itself contain a link. Relax whitespace for sources only.
        if block and _block_text(block).strip() == node["text"]:
            targets[node["key"]] = quote(f"{base_url}#{quote(block['block_id'], safe='')}", safe="")
    updates = []
    planned = sum(len(node["links"]) for node in plan["nodes"])
    confirmed = 0
    for node in plan["nodes"]:
        if not node["links"] or node["key"] not in resolved:
            continue
        block = resolved[node["key"]]
        elements = block[node["kind"]]["elements"]
        if partial:
            links = _partial_navigation_links(node, elements, targets)
            if not links:
                continue
        else:
            # Imports may add surrounding whitespace to list paragraphs.
            text = _block_text(block)
            leading = len(text) - len(text.lstrip())
            links = [dict(link, start=link["start"] + leading, end=link["end"] + leading) for link in node["links"]]
        linked = _link_text_elements(elements, links, targets)
        confirmed += len(links)  # Includes equivalent links already present on replay.
        if linked != elements:
            updates.append({"block_id": block["block_id"], "update_text_elements": {"elements": linked}})
    if partial and confirmed < planned:
        if not confirmed:
            raise ValueError("no resolvable navigation links")
        runtime_log("飞书导出", "warning", f"已确认 {confirmed} 处章节跳转，另有 {planned - confirmed} 处无法确认，保留原文")
    return updates


async def apply_block_navigation(
    doc_token: str, doc_url: str, plan: dict, *, timeout_seconds: float = 90.0,
) -> bool:
    """Best-effort in-document links with a total budget, including rate limits.

    A failed/partial batch never removes text or blocks. A second invocation
    safely skips already linked elements and fills any remaining links.
    """
    try:
        async with asyncio.timeout(timeout_seconds):
            app_token = await _app_access_token()
            headers = {"Authorization": f"Bearer {app_token}", "Content-Type": "application/json; charset=utf-8"}
            async with httpx.AsyncClient(timeout=15) as client:
                blocks = await _list_doc_blocks(client, headers, doc_token)
                updates = _block_navigation_updates(blocks, doc_token, doc_url, plan)
                for offset in range(0, len(updates), 100):
                    result = await _doc_edit(
                        client, "PATCH",
                        f"{FEISHU_BASE}/docx/v1/documents/{doc_token}/blocks/batch_update",
                        headers, {"requests": updates[offset:offset + 100]},
                    )
                    if result.get("code") != 0:
                        runtime_log(
                            "飞书导出", "warning",
                            "部分文档内跳转链接未能更新",
                            code=result.get("code"),
                        )
                        return False
        return True
    except Exception as exc:
        # URL parsing and API clients can also raise ValueError with sensitive details.
        safe_reasons = {
            "invalid document URL", "incomplete document blocks", "missing document blocks",
            "document headings do not match navigation plan", "missing or ambiguous navigation block",
            "duplicate navigation block", "unsupported navigation text elements",
            "navigation requires plain text runs", "invalid or overlapping navigation span",
            "missing navigation target", "navigation overlaps an existing link", "no resolvable navigation links",
        }
        reason = str(exc) if type(exc) is ValueError and str(exc) in safe_reasons else None
        runtime_log(
            "飞书导出", "warning",
            "文档内跳转链接更新已跳过，正文内容不受影响",
            error=type(exc).__name__, reason=reason,
        )
        return False


class FeishuEventValidationError(ValueError):
    """An event failed authentication or structural validation."""


def decode_navigation_event(
    body: bytes, headers: dict, *, verification_token: str, encrypt_key: str,
    app_id: str, max_age_seconds: int, now: float | None = None,
) -> dict:
    """Validate Feishu's signed event envelope, without logging credentials.

    URL verification uses its secret token (and decryption when configured).
    Regular events additionally require signature, timestamp and application ID.
    """
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    try:
        if not verification_token or not encrypt_key or not app_id:
            raise ValueError("event verification not configured")
        payload = json.loads(body)
        if "encrypt" in payload:
            encrypted = base64.b64decode(payload["encrypt"], validate=True)
            if len(encrypted) < 32 or len(encrypted) % 16:
                raise ValueError("invalid encrypted event")
            decryptor = Cipher(
                algorithms.AES(hashlib.sha256(encrypt_key.encode()).digest()),
                modes.CBC(encrypted[:16]),
            ).decryptor()
            plaintext = decryptor.update(encrypted[16:]) + decryptor.finalize()
            unpadder = padding.PKCS7(128).unpadder()
            payload = json.loads(unpadder.update(plaintext) + unpadder.finalize())
        if not isinstance(payload, dict):
            raise ValueError("invalid event envelope")
        challenge = payload.get("type") == "url_verification"
        event_header = payload.get("header") or {}
        token = payload.get("token") if challenge else event_header.get("token")
        if not isinstance(token, str) or not hmac.compare_digest(token, verification_token):
            raise ValueError("invalid event token")
        if challenge:
            if not isinstance(payload.get("challenge"), str) or len(payload["challenge"]) > 1024:
                raise ValueError("invalid challenge")
            return payload
        supplied = {key.lower(): value for key, value in headers.items()}
        timestamp = supplied.get("x-lark-request-timestamp", "")
        nonce = supplied.get("x-lark-request-nonce", "")
        signature = supplied.get("x-lark-signature", "")
        current = time.time() if now is None else now
        if (not timestamp.isdecimal() or abs(current - int(timestamp)) > max_age_seconds
                or not nonce or len(nonce) > 256):
            raise ValueError("invalid event timestamp")
        digest = hashlib.sha256((timestamp + nonce + encrypt_key).encode() + body).hexdigest()
        if not hmac.compare_digest(digest, signature):
            raise ValueError("invalid event signature")
        if payload.get("schema") != "2.0" or event_header.get("app_id") != app_id:
            raise ValueError("invalid event application")
        return payload
    except Exception as exc:
        raise FeishuEventValidationError("invalid Feishu event") from None


class FeishuNavigationAPIError(RuntimeError):
    def __init__(self, operation: str, code: int | str, *, retryable: bool = True, retry_after: float = 0):
        super().__init__(f"{operation}:{code}")
        self.operation = operation
        self.code = code
        self.retryable = retryable
        self.updated_blocks = 0
        self.retry_after = retry_after


async def _navigation_request(client, method: str, path: str, *, headers: dict, params=None, payload=None) -> dict:
    """One attempt; the durable job controls the entire retry budget."""
    response = await client.request(
        method, f"{FEISHU_BASE}{path}", headers=headers, params=params, json=payload,
    )
    try:
        result = response.json()
    except ValueError:
        raise FeishuNavigationAPIError("response", response.status_code) from None
    if not isinstance(result, dict) or response.status_code >= 400 or result.get("code") != 0:
        code = result.get("code", response.status_code) if isinstance(result, dict) else response.status_code
        if type(code) is not int:
            code = "invalid_error_code"
        try:
            retry_after = max(0, float(response.headers.get("Retry-After", "0")))
        except ValueError:
            retry_after = 0
        raise FeishuNavigationAPIError(
            "request", code,
            retryable=response.status_code not in (401, 403) and code not in (99991663, 99991672, 99991679),
            retry_after=retry_after,
        )
    data = result.get("data", {})
    if not isinstance(data, dict):
        raise FeishuNavigationAPIError("response", "invalid_data", retryable=False)
    return data


async def send_navigation_notification(open_id: str, text: str, message_uuid: str, *, timeout: float) -> str:
    """One checked private-message attempt with a persisted, stable deduplication UUID."""
    if not re.fullmatch(r"ou_[A-Za-z0-9_-]{1,125}", open_id) or not re.fullmatch(r"[a-f0-9]{32}", message_uuid):
        raise ValueError("invalid notification recipient or id")
    async with asyncio.timeout(timeout):
        headers = {"Authorization": f"Bearer {await _app_access_token()}"}
        async with httpx.AsyncClient(timeout=timeout) as client:
            data = await _navigation_request(
                client, "POST", "/im/v1/messages", headers=headers,
                params={"receive_id_type": "open_id"},
                payload={"receive_id": open_id, "msg_type": "text", "uuid": message_uuid,
                         "content": json.dumps({"text": text}, ensure_ascii=False)},
            )
            if not isinstance(data.get("message_id"), str) or not data["message_id"]:
                raise FeishuNavigationAPIError("notification", "missing_message_id")
            return data["message_id"]


async def subscribe_navigation_events(doc_token: str) -> None:
    headers = {"Authorization": f"Bearer {await _app_access_token()}"}
    async with httpx.AsyncClient(timeout=15) as client:
        state = await _navigation_request(
            client, "GET", f"/drive/v1/files/{quote(doc_token, safe='')}/get_subscribe",
            headers=headers, params={"file_type": "docx"},
        )
        if state.get("is_subscribe") is True:
            return
        if state.get("is_subscribe") is not False:
            raise FeishuNavigationAPIError("subscription", "unknown_state", retryable=False)
        await _navigation_request(
            client, "POST", f"/drive/v1/files/{quote(doc_token, safe='')}/subscribe",
            headers=headers, params={"file_type": "docx"},
        )


async def resolve_navigation_wiki_url(doc_token: str, original_url: str) -> str | None:
    headers = {"Authorization": f"Bearer {await _app_access_token()}"}
    async with httpx.AsyncClient(timeout=15) as client:
        try:
            data = await _navigation_request(
                client, "GET", "/wiki/v2/spaces/get_node", headers=headers,
                params={"token": doc_token, "obj_type": "docx"},
            )
        except FeishuNavigationAPIError as exc:
            if exc.code == 131014:  # The document is not mounted in Wiki.
                return None
            raise
    node = data.get("node", {})
    node_token = node.get("node_token", "")
    if (node.get("obj_type") != "docx" or node.get("obj_token") != doc_token
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", node_token)):
        raise FeishuNavigationAPIError("wiki_identity", "mismatch", retryable=False)
    origin = urlsplit(original_url)
    return f"{origin.scheme}://{origin.netloc}/wiki/{node_token}"


async def get_navigation_snapshot(doc_token: str) -> dict:
    from app.core.config import FEISHU_NAVIGATION_MAX_BLOCKS

    headers = {"Authorization": f"Bearer {await _app_access_token()}"}
    path = f"/docx/v1/documents/{quote(doc_token, safe='')}"
    async with httpx.AsyncClient(timeout=15) as client:
        data = await _navigation_request(client, "GET", path, headers=headers)
        document = data.get("document", {})
        revision = document.get("revision_id")
        if document.get("document_id") != doc_token or type(revision) is not int or revision < 0:
            raise FeishuNavigationAPIError("document_identity", "mismatch", retryable=False)
        blocks, seen, page = [], set(), ""
        while True:
            params = {"page_size": 500, "document_revision_id": revision}
            if page:
                params["page_token"] = page
            data = await _navigation_request(client, "GET", f"{path}/blocks", headers=headers, params=params)
            items = data.get("items")
            if not isinstance(items, list):
                raise FeishuNavigationAPIError("blocks", "missing_items", retryable=False)
            blocks.extend(items)
            if len(blocks) > FEISHU_NAVIGATION_MAX_BLOCKS:
                raise FeishuNavigationAPIError("blocks", "limit", retryable=False)
            if not data.get("has_more"):
                return {"revision_id": revision, "blocks": blocks}
            page = data.get("page_token")
            if not isinstance(page, str) or not page or page in seen or not items:
                raise FeishuNavigationAPIError("blocks", "invalid_pagination", retryable=False)
            seen.add(page)


async def update_navigation_blocks(doc_token: str, revision: int, updates: list[dict]) -> int:
    """Update against the fetched version; never fall back to revision -1."""
    if type(revision) is not int or revision < 0:
        raise ValueError("missing navigation revision")
    headers = {"Authorization": f"Bearer {await _app_access_token()}"}
    count = 0
    async with httpx.AsyncClient(timeout=15) as client:
        for offset in range(0, len(updates), 100):
            batch = updates[offset:offset + 100]
            try:
                data = await _navigation_request(
                    client, "PATCH", f"/docx/v1/documents/{quote(doc_token, safe='')}/blocks/batch_update",
                    headers=headers, params={"document_revision_id": revision, "client_token": uuid.uuid4().hex},
                    payload={"requests": batch},
                )
                count += len(batch)
                next_revision = data.get("document_revision_id")
                if type(next_revision) is not int or next_revision <= revision:
                    raise FeishuNavigationAPIError("revision", "missing_next_revision")
                revision = next_revision
            except FeishuNavigationAPIError as exc:
                exc.updated_blocks = count
                raise
    return count


def _report_body_roots(blocks: list[dict], doc_token: str) -> list[dict]:
    roots = _root_doc_blocks(blocks, doc_token)
    end = next((i for i, block in enumerate(roots)
                if _heading_level(block) and _block_text(block).strip() == "原文附录"), len(roots))
    return roots[:end]


async def _replace_report_blocks(
    client, headers: dict, doc_token: str, index: int, originals: list[dict],
    *, children: list[dict] | None = None, descendants: list[dict] | None = None,
) -> bool:
    """Insert the complete replacement before deleting the original root blocks."""
    base = f"{FEISHU_BASE}/docx/v1/documents/{doc_token}/blocks/{doc_token}"
    if descendants:
        path = "descendant"
        payload = {"index": index, "children_id": [descendants[0]["block_id"]], "descendants": descendants}
        count = 1
    else:
        path = "children"
        payload = {"index": index, "children": children}
        count = len(children)
    result = await _doc_edit(client, "POST", f"{base}/{path}", headers, payload)
    if result.get("code") != 0:
        return False

    created = [block["block_id"] for block in result.get("data", {}).get("children", [])]
    if len(created) != count:
        return False
    delete_url = f"{base}/children/batch_delete"
    try:
        result = await _doc_edit(client, "DELETE", delete_url, headers, {
            "start_index": index + count, "end_index": index + count + len(originals),
        })
        if result.get("code") == 0:
            return True
    except httpx.HTTPError:
        # A timeout can mean the delete already succeeded. Verify before rolling back.
        pass

    original_ids = [block["block_id"] for block in originals]
    roots = _root_doc_blocks(await _list_doc_blocks(client, headers, doc_token), doc_token)
    ids = [block["block_id"] for block in roots]
    if created and not set(original_ids).intersection(ids) and all(block_id in ids for block_id in created):
        return True
    if ids[index:index + count + len(original_ids)] == created + original_ids:
        await _doc_edit(client, "DELETE", delete_url, headers, {"start_index": index, "end_index": index + count})
    return False


def _callout_descendants(kind: str, children: list[dict]) -> list[dict]:
    """Give the complete callout tree temporary IDs for one native create call."""
    descendants = []

    def add(block):
        block_id = f"report_{len(descendants)}"
        payload = {**block, "block_id": block_id}
        descendants.append(payload)
        payload["children"] = [add(child) for child in block.get("children", [])]
        return block_id

    add({"block_type": _BT_CALLOUT, "callout": _REPORT_CALLOUT_STYLES[kind], "children": children})
    return descendants


def _background_callout_children(blocks: list[dict], by_id: dict) -> list[dict]:
    children = []
    for block in blocks:
        if _empty_heading(block):
            continue
        key = next((key for key in ("text", "bullet", "ordered", "quote") if key in block), None)
        if not key:
            return []
        if block.get("children"):
            if key not in _LIST_KEYS:
                return []
            children.append(_summary_list_block(block, by_id))
            continue
        child = deepcopy(block[key])
        if _is_sample_note(_block_text(block)):
            child["elements"] = _style_text_elements(child["elements"], {"italic": True, "text_color": _FONT_GRAY})
        children.append({"block_type": block.get("block_type", _BT_TEXT), key: child})
    return children


async def _replace_section_with_callout(
    client: httpx.AsyncClient,
    headers: dict,
    doc_token: str,
    title: str,
    lines: list[str],
    occurrence: int = 1,
    *,
    kind: str = "core",
    player_cases: bool = False,
) -> bool | None:
    """Replace the section, or return None to keep an imported core table in place."""
    all_blocks = await _list_doc_blocks(client, headers, doc_token)
    blocks = _report_body_roots(all_blocks, doc_token)
    matches = [i for i, block in enumerate(blocks)
               if _heading_level(block) and _block_text(block).strip() == title]
    if len(matches) < occurrence:
        return False
    start = matches[occurrence - 1]
    level = _heading_level(blocks[start])
    end = next((i for i in range(start + 1, len(blocks))
                if (0 < _heading_level(blocks[i]) <= level and not _empty_heading(blocks[i]))
                or _DETAIL_DIVIDER_RE.fullmatch(_block_text(blocks[i]).strip())), len(blocks))
    index = start + 1
    if kind == "core":
        # A leading sample note stays outside the core card, even after an empty heading.
        for i in range(index, end):
            if _is_sample_note(_block_text(blocks[i])):
                index = i + 1
            elif not _empty_heading(blocks[i]):
                break
    originals = blocks[index:end]
    if not originals:
        return False
    if kind == "background":
        children = _background_callout_children(originals, {block["block_id"]: block for block in all_blocks})
    else:
        if any(block.get("block_type") == _BT_TABLE or "table" in block for block in originals):
            return None
        # Keep the Markdown import if the section contains a block we cannot rebuild.
        if any(not any(k in block for k in (*_TEXT_BLOCK_KEYS, "code", "divider", "quote_container"))
               for block in originals):
            return False
        children = _core_callout_children(lines, player_cases=player_cases)
    if not children:
        return False
    return await _replace_report_blocks(
        client, headers, doc_token, index, originals, descendants=_callout_descendants(kind, children),
    )


async def apply_callout_sections(doc_token: str, sections: list[dict]) -> bool:
    """Apply opening callouts independently while the imported body remains available."""
    if not sections:
        return False
    try:
        app_token = await _app_access_token()
        headers = {"Authorization": f"Bearer {app_token}",
                   "Content-Type": "application/json; charset=utf-8"}
        changed = False
        async with httpx.AsyncClient(timeout=15) as client:
            for section in reversed(sections):
                kind = section.get("kind", "core")
                label = "调研背景" if kind == "background" else "核心结论"
                try:
                    applied = await _replace_section_with_callout(
                        client, headers, doc_token, section.get("title", ""), section.get("lines", []),
                        max(1, int(section.get("occurrence") or 1)), kind=kind,
                        player_cases=bool(section.get("player_cases")),
                    )
                    if applied is None:
                        runtime_log("飞书导出", "info", "核心结论包含表格，保留为正文排版")
                        continue
                    changed = applied or changed
                    if applied:
                        continue
                    runtime_log("飞书导出", "warning", f"{label}卡片未能应用，已保留导入的正文")
                except Exception as exc:
                    runtime_log("飞书导出", "warning", f"{label}卡片设置失败，已保留导入的正文",
                                error_type=type(exc).__name__)
        return changed
    except Exception as exc:
        runtime_log("飞书导出", "warning", "无法设置报告开头的卡片，已保留导入的正文",
                    error_type=type(exc).__name__)
        return False


def _report_label(block: dict, label: str, color: int, *, bold: bool = True) -> dict:
    """重建卡片标签时只去掉外围空白和装饰线，保留文字原有格式。"""
    start = _block_text(block).index(label)
    elements = _element_slice(block["text"]["elements"], start, start + len(label))
    style = {"text_color": color}
    if bold:
        style["bold"] = True
    return {"block_type": _BT_TEXT, "text": {"elements": _style_text_elements(elements, style), "style": {}}}


async def _replace_report_divider(client: httpx.AsyncClient, headers: dict, doc_token: str) -> bool:
    blocks = _report_body_roots(await _list_doc_blocks(client, headers, doc_token), doc_token)
    for index, block in enumerate(blocks):
        if "text" not in block or not _DETAIL_DIVIDER_RE.fullmatch(_block_text(block).strip()):
            continue
        if index > 0 and index + 1 < len(blocks) and all(
            item.get("block_type") == _BT_DIVIDER for item in (blocks[index - 1], blocks[index + 1])
        ):
            return True
        divider = {"block_type": _BT_DIVIDER, "divider": {}}
        hint = _report_label(block, _DETAIL_DIVIDER_TEXT, _FONT_GRAY, bold=False)
        hint["text"]["style"]["align"] = 2
        if not await _replace_report_blocks(client, headers, doc_token, index, [block], children=[divider, hint, divider]):
            runtime_log("飞书导出", "warning", "详情分割线设置失败，文档仍可查看")
            return False
        return True
    return False


async def _ensure_core_bottom_divider(client, headers: dict, doc_token: str) -> bool:
    roots = _report_body_roots(await _list_doc_blocks(client, headers, doc_token), doc_token)
    for index, heading in enumerate(roots[:-2]):
        if _heading_level(heading) != 2 or not _CORE_TITLE_RE.fullmatch(_block_text(heading).strip()):
            continue
        next_index = index + 1
        while next_index < len(roots) and _is_sample_note(_block_text(roots[next_index])):
            next_index += 1
        if next_index + 1 >= len(roots) or roots[next_index].get("block_type") != _BT_CALLOUT:
            continue
        following = next_index + 1
        if roots[following].get("block_type") == _BT_DIVIDER:
            return True
        url = f"{FEISHU_BASE}/docx/v1/documents/{doc_token}/blocks/{doc_token}/children"
        result = await _doc_edit(client, "POST", url, headers, {
            "index": following, "children": [{"block_type": _BT_DIVIDER, "divider": {}}],
        })
        if result.get("code") != 0:
            runtime_log("飞书导出", "warning", "核心结论分割线设置失败，文档仍可查看")
            return False
        return True
    return True


def _summary_list_block(block: dict, by_id: dict) -> dict:
    key = next(key for key in _LIST_KEYS if key in block)
    return {
        "block_type": _BT_ORDERED if key == "ordered" else _BT_BULLET,
        key: block[key],
        "children": [_summary_list_block(by_id[child], by_id) for child in block.get("children", [])],
    }


async def _wrap_chapter_summaries_as_callout(client, headers: dict, doc_token: str) -> bool:
    all_blocks = await _list_doc_blocks(client, headers, doc_token)
    roots = _report_body_roots(all_blocks, doc_token)
    by_id = {block["block_id"]: block for block in all_blocks}
    ok = True
    for index in range(len(roots) - 2, -1, -1):
        block = roots[index]
        title = _block_text(block).strip()
        if "text" not in block or block.get("children") or not _SUMMARY_TITLE_RE.fullmatch(title):
            continue
        end = index + 1
        while end < len(roots) and any(key in roots[end] for key in _LIST_KEYS):
            end += 1
        if end == index + 1:
            continue
        try:
            children = [_report_label(block, title, _FONT_BLUE)]
            children.extend(_summary_list_block(item, by_id) for item in roots[index + 1:end])
            if await _replace_report_blocks(
                client, headers, doc_token, index, roots[index:end],
                descendants=_callout_descendants("summary", children),
            ):
                continue
            runtime_log("飞书导出", "warning", "有一处章节总结卡片设置失败，文档仍可查看")
        except Exception as exc:
            runtime_log("飞书导出", "warning", "有一处章节总结卡片设置失败，文档仍可查看",
                        error_type=type(exc).__name__)
        ok = False
    return ok


def _style_text_elements(
    elements: list[dict], style: dict, *, prefix_length: int | None = None, prefix_style: dict | None = None,
) -> list[dict]:
    """Apply styles to the existing runs, splitting only at the style boundary."""
    updated = []
    remaining = prefix_length or 0
    for element in elements:
        run = element.get("text_run")
        if not run:
            updated.append(element)
            continue
        content = run["content"]
        existing = run.get("text_element_style", {})
        # 手工色优先于语义着色，前景与底色彼此独立。零值代表未指定颜色。
        colors = {key: existing[key] for key in ("text_color", "background_color") if existing.get(key)}
        after_style = {**existing, **style, **colors}
        cut = min(len(content), remaining)
        if cut:
            updated.append({**element, "text_run": {**run, "content": content[:cut],
                            "text_element_style": {**after_style, **(prefix_style or {}), **colors}}})
            remaining -= cut
            if cut == len(content):
                continue
        after = {**run, "content": content[cut:]}
        if after_style:
            after["text_element_style"] = after_style
        updated.append({**element, "text_run": after})
    return updated


def _text_elements_update(block: dict, elements: list[dict], updated: list[dict]) -> dict | None:
    if updated != elements:
        return {"block_id": block["block_id"], "update_text_elements": {"elements": updated}}
    return None


async def _batch_report_updates(
    client, headers: dict, doc_token: str, requests: list[dict], label: str, *, required: bool = False,
) -> bool:
    url = f"{FEISHU_BASE}/docx/v1/documents/{doc_token}/blocks/batch_update"
    ok = True
    for offset in range(0, len(requests), 50):
        try:
            result = await _doc_edit(client, "PATCH", url, headers, {"requests": requests[offset:offset + 50]})
            if result.get("code") == 0:
                continue
            if required:
                raise RuntimeError(f"飞书未接受{label}请求，错误代码 {result.get('code')}")
            runtime_log("飞书导出", "warning", f"部分{label}设置未完成，文档仍可查看", code=result.get("code"))
        except Exception as exc:
            if required:
                raise
            runtime_log("飞书导出", "warning", f"部分{label}设置未完成，文档仍可查看",
                        error_type=type(exc).__name__)
        ok = False
    return ok


def _apply_semantic_text_styles(block: dict) -> dict | None:
    key = next((name for name in ("text", *_LIST_KEYS) if name in block), None)
    if not key:
        return None
    elements = block[key].get("elements", [])
    text = _block_text(block)
    stripped = text.lstrip()
    label = re.match(r"(观点|分析推断|提及情况|跨题提及情况|相关具体信息引用)\s*[:：]", stripped)
    if not label:
        priority = re.match(r"(P[0-2])\s*[｜|]", stripped)
        if not priority:
            return None
        updated = _style_text_elements(
            elements, {}, prefix_length=len(text) - len(stripped) + priority.end(),
            prefix_style={"bold": True, "text_color": _PRIORITY_COLORS[priority[1]]},
        )
        return _text_elements_update(block, elements, updated)
    role = label[1]
    if role == "观点":
        updated = _style_text_elements(elements, {"bold": True, "text_color": _FONT_PURPLE})
    elif role == "分析推断":
        heading_length = len(text.split("\n", 1)[0])
        bold_length = 0
        for element in elements:
            run = element.get("text_run", {})
            content = run.get("content", "")
            if content.strip() and not run.get("text_element_style", {}).get("bold"):
                break
            bold_length += len(content)
        if bold_length >= len(text) - len(stripped) + label.end():
            heading_length = min(heading_length, bold_length)
        updated = _style_text_elements(elements, {}, prefix_length=heading_length,
                                       prefix_style={"bold": True, "text_color": _FONT_ORANGE})
    elif role == "相关具体信息引用":
        updated = _style_text_elements(elements, {"text_color": _FONT_GRAY})
    elif key in _LIST_KEYS:
        updated = _style_text_elements(elements, {"text_color": _FONT_ORANGE},
                                       prefix_length=len(text) - len(stripped) + label.end(),
                                       prefix_style={"bold": True})
    else:
        return None
    return _text_elements_update(block, elements, updated)


def _report_text_style_updates(blocks: list[dict], doc_token: str) -> list[dict]:
    """Style the imported body in place, including nested quotes and unwrapped core conclusions."""
    updates = []
    context = {}
    in_core_section = False
    for block in blocks:
        parent = block.get("parent_id")
        in_core, in_quote, in_table = context.get(parent, (False, False, False))
        if parent == doc_token:
            level = _heading_level(block)
            text = _block_text(block).strip()
            if 0 < level <= 2 or _DETAIL_DIVIDER_RE.fullmatch(text):
                in_core_section = level == 2 and bool(_CORE_TITLE_RE.fullmatch(text))
            in_core = in_core_section
        in_core = in_core and block.get("block_type") != _BT_CALLOUT and "callout" not in block
        in_quote = in_quote or any(key in block for key in ("quote", "quote_container")) or (
            block.get("block_type") == _BT_QUOTE_CONTAINER
        )
        in_table = in_table or block.get("block_type") == _BT_TABLE or "table" in block
        context[block["block_id"]] = (in_core, in_quote, in_table)

        key = next((key for key in _TEXT_BLOCK_KEYS if key in block), None)
        if not key:
            continue
        elements = block[key].get("elements", [])
        runs = [element.get("text_run", {}) for element in elements]
        visible_runs = [run for run in runs if run.get("content", "").strip()]
        italic_note = (
            key in ("text", *_LIST_KEYS) and not in_table and bool(visible_runs) and all(runs)
            and all(run.get("text_element_style", {}).get("italic") for run in visible_runs)
        )
        if in_quote or italic_note:
            updated = _style_text_elements(elements, {"italic": True, "text_color": _FONT_GRAY})
        elif in_core and not in_table and key == "heading3":
            updated = _style_text_elements(elements, {"bold": True, "text_color": _FONT_PURPLE})
        elif request := _apply_semantic_text_styles(block):
            updates.append(request)
            continue
        elif in_core and not in_table and key in ("text", "ordered"):
            updated = _color_leading_bold_runs(elements)
        else:
            continue
        if request := _text_elements_update(block, elements, updated):
            updates.append(request)
    return updates


_REPORT_TABLE_WIDTHS = (
    (3, {"玩家id", "中文翻译"}, (136, 106, 518)),
    (4, {"问题类型", "待确认问题"}, (106, 213, 137, 304)),
    (5, {"子项", "均值"}, (304, 114, 114, 114, 114)),
    (3, {"频数", "占比"}, (426, 167, 167)),
)


def _report_body_blocks(blocks: list[dict], doc_token: str) -> list[dict]:
    roots = _report_body_roots(blocks, doc_token)
    by_id = {block["block_id"]: block for block in blocks}
    children = {}
    for block in blocks:
        children.setdefault(block.get("parent_id"), []).append(block)
    result = []

    def visit(block):
        result.append(block)
        for child in block.get("children") or ():
            if child in by_id:
                visit(by_id[child])
        if "children" not in block:
            for child in children.get(block["block_id"], []):
                visit(child)

    for block in roots:
        visit(block)
    return result


async def _apply_table_styles(client, headers: dict, doc_token: str, blocks: list[dict]) -> bool:
    by_id = {block["block_id"]: block for block in blocks}
    children = {}
    for block in blocks:
        children.setdefault(block.get("parent_id"), []).append(block)
    headers_to_enable, bold_updates, widths_by_column = [], [], {}

    def property_update(block_id, **properties):
        return {"block_id": block_id, "update_table_property": properties}

    for block in blocks:
        if block.get("block_type") != _BT_TABLE:
            continue
        table = block["table"]
        props = table.get("property", {})
        columns = props.get("column_size", 0)
        table_id = block["block_id"]
        if not props.get("header_row"):
            headers_to_enable.append(property_update(table_id, header_row=True))
        cells = table.get("cells") or block.get("children") or []
        cell_headers = []
        for cell_id in cells[:columns]:
            cell = by_id.get(cell_id, {})
            entries = [by_id[child] for child in cell.get("children", []) if child in by_id]
            cell_blocks = entries or children.get(cell_id, [])
            cell_headers.append(re.sub(r"\s+", "", "".join(_block_text(item) for item in cell_blocks)).casefold())
            for item in cell_blocks:
                key = next((key for key in _TEXT_BLOCK_KEYS if key in item), None)
                if key:
                    elements = item[key].get("elements", [])
                    update = _text_elements_update(item, elements, _style_text_elements(elements, {"bold": True}))
                    if update:
                        bold_updates.append(update)

        for count, expected, widths in _REPORT_TABLE_WIDTHS:
            if columns != count or not expected.issubset(cell_headers):
                continue
            existing = props.get("column_width") or []
            for column, width in enumerate(widths):
                if column >= len(existing) or existing[column] != width:
                    widths_by_column.setdefault(column, []).append(property_update(
                        table_id, column_index=column, column_width=width,
                    ))
            break

    ok = await _batch_report_updates(client, headers, doc_token, bold_updates, "表头加粗")
    ok = await _batch_report_updates(client, headers, doc_token, headers_to_enable, "表头高亮") and ok
    for requests in widths_by_column.values():
        ok = await _batch_report_updates(client, headers, doc_token, requests, "表格列宽") and ok
    return ok


def _case_blocks_match(blocks: list[dict], expected: list[dict]) -> bool:
    return len(blocks) == len(expected) and all(
        spec["kind"] in block and " ".join(_block_text(block).split()) == spec["plain"]
        for block, spec in zip(blocks, expected)
    )


def _player_case_children(originals: list[dict], by_id: dict) -> list[dict]:
    label = originals[0]
    if label.get("children") or any("text_run" not in element for element in label["text"].get("elements", [])):
        return []
    children = [_report_label(label, _CASE_LABEL, _FONT_GRAY)]
    for block in originals[1:]:
        if any(key in block for key in _LIST_KEYS):
            child = deepcopy(_summary_list_block(block, by_id))
        elif not block.get("children"):
            child = {"block_type": _BT_TEXT, "text": deepcopy(block["text"])}
        else:
            return []
        children.append(child)
    first = children[1]
    key = next(key for key in ("text", *_LIST_KEYS) if key in first)
    if player := re.match(r"^\s*R[0-9]+", _block_text(first), re.IGNORECASE):
        first[key]["elements"] = _style_text_elements(
            first[key]["elements"], {}, prefix_length=player.end(), prefix_style={"bold": True},
        )
    return children


async def _wrap_player_cases_as_callout(client, headers: dict, doc_token: str, case_specs: list[dict]) -> bool:
    """Replace exact imported case blocks from the end, leaving unmatched text in place."""
    started = time.monotonic()
    all_blocks = await _list_doc_blocks(client, headers, doc_token)
    roots = _report_body_roots(all_blocks, doc_token)
    by_id = {block["block_id"]: block for block in all_blocks}
    candidates = {}
    heading = ""
    for index, block in enumerate(roots):
        if 0 < _heading_level(block) <= 3:
            heading = " ".join(_block_text(block).split())
        elif ("text" in block and _block_text(block).strip() == _CASE_LABEL
              or block.get("callout", {}).get("emoji_id") == _REPORT_CALLOUT_STYLES["player_case"]["emoji_id"]):
            candidates.setdefault(heading, []).append(index)

    jobs = []
    confirmed = 0
    used = set()
    for spec in case_specs:
        expected = spec["blocks"]
        for index in candidates.get(spec["heading"], []):
            if index in used:
                continue
            root = roots[index]
            if "callout" in root:
                existing = [by_id.get(child, {}) for child in root.get("children", [])]
                if _case_blocks_match(existing, expected):
                    used.add(index)
                    confirmed += 1
                    break
                continue
            originals = roots[index:index + len(expected)]
            if _case_blocks_match(originals, expected):
                used.add(index)
                jobs.append((index, originals))
                break

    for index, originals in sorted(jobs, key=lambda job: job[0], reverse=True):
        try:
            children = _player_case_children(originals, by_id)
            if children and await _replace_report_blocks(
                client, headers, doc_token, index, originals,
                descendants=_callout_descendants("player_case", children),
            ):
                confirmed += 1
        except Exception as exc:
            runtime_log("飞书导出", "warning", "有一处典型玩家案例卡片设置失败，正文仍可查看",
                        error_type=type(exc).__name__)
    ok = confirmed == len(case_specs)
    runtime_log(
        "飞书导出", "success" if ok else "warning",
        f"典型玩家案例卡片已确认 {confirmed}/{len(case_specs)} 处" + ("" if ok else "，其余正文仍可查看"),
        elapsed_seconds=round(time.monotonic() - started, 3),
    )
    return ok


async def apply_report_styles(doc_token: str, *, player_case_specs: list[dict] | None = None) -> bool:
    """补齐 Markdown 导入无法直接表达的飞书报告样式。"""
    try:
        app_token = await _app_access_token()
        headers = {
            "Authorization": f"Bearer {app_token}",
            "Content-Type": "application/json; charset=utf-8",
        }
        async with httpx.AsyncClient(timeout=20) as client:
            ok = True
            steps = [
                ("详情分割线", _replace_report_divider, ()),
                ("核心结论分割线", _ensure_core_bottom_divider, ()),
                ("章节总结卡片", _wrap_chapter_summaries_as_callout, ()),
            ]
            if player_case_specs:
                steps.append(("典型玩家案例格式", _wrap_player_cases_as_callout, (player_case_specs,)))
            for label, apply, args in steps:
                try:
                    changed = await apply(client, headers, doc_token, *args)
                    if apply is not _replace_report_divider:
                        ok = changed and ok
                except Exception as exc:
                    ok = False
                    runtime_log("飞书导出", "warning", f"{label}设置失败，文档仍可查看",
                                error_type=type(exc).__name__)

            all_blocks = await _list_doc_blocks(client, headers, doc_token)
            blocks = _report_body_blocks(all_blocks, doc_token)
            try:
                text_updates = _report_text_style_updates(blocks, doc_token)
                ok = await _batch_report_updates(client, headers, doc_token, text_updates, "报告文字样式") and ok
            except Exception as exc:
                ok = False
                runtime_log("飞书导出", "warning", "报告正文颜色设置失败，文档仍可查看",
                            error_type=type(exc).__name__)
            try:
                return await _apply_table_styles(client, headers, doc_token, blocks) and ok
            except Exception as exc:
                runtime_log("飞书导出", "warning", "表格样式设置失败，文档仍可查看",
                            error_type=type(exc).__name__)
                return False
    except Exception as exc:
        runtime_log(
            "飞书导出", "warning",
            "报告样式应用失败，正文内容仍已保留",
            error_type=type(exc).__name__,
        )
        return False


async def apply_core_callout(doc_token: str, user_token: str, core_lines: list[str]) -> bool:
    """把「核心结论」做成飞书高亮块（callout）。best-effort：任何失败都吞掉返回 False，
    此时正文里已有普通的「## 核心结论」段落，不影响可用性。
    """
    if not core_lines:
        return False
    try:
        headers = {"Authorization": f"Bearer {user_token}",
                   "Content-Type": "application/json; charset=utf-8"}
        async with httpx.AsyncClient(timeout=15) as client:
            # 1. 列出文档块，定位「核心结论」heading2 及其后续块（到下一个 heading2 / 末尾）
            blocks = []
            page_token = ""
            while True:
                params = {"page_size": 500}
                if page_token:
                    params["page_token"] = page_token
                resp = await client.get(
                    f"{FEISHU_BASE}/docx/v1/documents/{doc_token}/blocks",
                    headers=headers, params=params,
                )
                r = resp.json()
                if r.get("code") != 0:
                    return False
                blocks.extend(r["data"]["items"])
                page_token = r["data"].get("page_token") or ""
                if not r["data"].get("has_more"):
                    break

            # 文档根块 id（page 块，通常 == doc_token）
            root_id = doc_token
            # 找核心结论 heading2
            start = -1
            for i, b in enumerate(blocks):
                if b.get("block_type") == _BT_HEADING2:
                    h = b.get("heading2", {})
                    txt = "".join(e.get("text_run", {}).get("content", "") for e in h.get("elements", []))
                    if txt.strip() == "核心结论":
                        start = i
                        break
            if start < 0:
                return False
            # 收集到下一个 heading2 之前
            end = len(blocks)
            for j in range(start + 1, len(blocks)):
                if blocks[j].get("block_type") == _BT_HEADING2:
                    end = j
                    break
            section = blocks[start:end]
            section_ids = [b["block_id"] for b in section]

            # 该段块在 root children 里的起止索引（导入文档通常是扁平结构）
            root_children = [b["block_id"] for b in blocks]
            try:
                insert_index = root_children.index(section_ids[0])
                last_index = root_children.index(section_ids[-1])
            except ValueError:
                return False
            # 仅当核心结论段在根层连续时才安全删除，否则只插不删（接受重复，绝不误删）
            contiguous = (last_index - insert_index + 1) == len(section_ids)

            # 2. 在核心结论位置插入一个 callout 块
            resp = await client.post(
                f"{FEISHU_BASE}/docx/v1/documents/{doc_token}/blocks/{root_id}/children",
                headers=headers,
                json={"index": insert_index, "children": [{"block_type": _BT_CALLOUT, "callout": {}}]},
            )
            r = resp.json()
            if r.get("code") != 0:
                return False
            callout_id = r["data"]["children"][0]["block_id"]

            # 3. 往 callout 里塞核心结论文本（标题 + 各要点）
            children = [_text_block("核心结论")]
            for ln in core_lines:
                s = ln.strip()
                if not s or s.startswith("#"):
                    continue
                if s.startswith(("- ", "* ", "•")):
                    children.append(_text_block(s.lstrip("-*• ").strip(), 12))
                else:
                    children.append(_text_block(s))
            await client.post(
                f"{FEISHU_BASE}/docx/v1/documents/{doc_token}/blocks/{callout_id}/children",
                headers=headers, json={"children": children},
            )

            # 4. 删除原普通核心结论段（callout 已插在前，原段整体后移 1）
            if contiguous:
                await client.request(
                    "DELETE",
                    f"{FEISHU_BASE}/docx/v1/documents/{doc_token}/blocks/{root_id}/children/batch_delete",
                    headers=headers,
                    json={"start_index": insert_index + 1, "end_index": last_index + 2},
                )
            return True
    except Exception:
        return False
