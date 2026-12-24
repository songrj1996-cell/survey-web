"""应用入口装配:创建 FastAPI、中间件、静态资源、登录门控、挂载各业务 router。

所有路由均在 app/routers/* 里定义,由本文件 include。
"""
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.core.config import (
    COOKIE_NAME,
    FEISHU_LOGIN_REQUIRED,
    GOOGLE_FORMS_API_BASE,
    GOOGLE_FORMS_CONNECT_TIMEOUT,
    GOOGLE_FORMS_QUALITATIVE_ENABLED,
    GOOGLE_FORMS_READ_TIMEOUT,
    GOOGLE_FORMS_SERVICE_ACCOUNT_ENABLED,
    GOOGLE_FORMS_SERVICE_ACCOUNT_FILE,
    INTERVIEW_V2_ENABLED,
    RESEARCH_ASSET_STORAGE_DIR,
)
from app.core.security import _forbidden_response, _is_public_path, _safe_next_path, _unauthorized_response
from app.core.runtime_logging import configure_runtime_logging
from app.services.auth import _current_login, _login_allowed
from app.services.feishu_navigation_auto_update import navigation_lifespan
from app.services.llm_model_catalog_sync import catalog_sync_lifespan
from app.services.group_task_runner import group_workflow_lifespan
from app.services.group_operations import operations_lifespan
from app.services.request_logging import RequestLoggingContextMiddleware
from app.storage.sessions import _sweep_old_sessions


configure_runtime_logging()


@asynccontextmanager
async def app_lifespan(app_instance):
    # 兼容 `python -m uvicorn` 与 `python server.py`：后者会在导入本模块后
    # 重新配置 Uvicorn logger，因此应用真正启动时再配置一次。
    configure_runtime_logging()
    async with (navigation_lifespan(app_instance), group_workflow_lifespan(app_instance),
                catalog_sync_lifespan(app_instance), operations_lifespan()):
        yield


app = FastAPI(title="调研分析平台", lifespan=app_lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
_sweep_old_sessions()  # 启动时清理过期 session 文件

static_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")
app.mount("/static", StaticFiles(directory=static_dir), name="static")


@app.get("/")
async def index():
    return FileResponse(os.path.join(static_dir, "index.html"))


@app.get("/favicon.ico")
async def favicon():
    return FileResponse(os.path.join(static_dir, "web-icon.jpg"), media_type="image/jpeg")


@app.get("/login")
async def login_page(request: Request, next: str = "/"):
    safe_next = _safe_next_path(next)
    login = await _current_login(request)
    if login and _login_allowed(login):
        return RedirectResponse(safe_next)
    return FileResponse(os.path.join(static_dir, "login.html"))


@app.middleware("http")
async def feishu_auth_middleware(request: Request, call_next):
    if not FEISHU_LOGIN_REQUIRED or _is_public_path(request.url.path):
        return await call_next(request)

    login = await _current_login(request)
    if not login:
        resp = _unauthorized_response(request)
        resp.delete_cookie(COOKIE_NAME)
        return resp
    if not _login_allowed(login):
        return _forbidden_response(request, login)
    return await call_next(request)


# 必须最后注册，确保未登录或无权限请求也先绑定操作人，再进入登录门控。
app.add_middleware(RequestLoggingContextMiddleware)


# ── 业务路由 ────────────────────────────────────────────────
from app.routers import (
    admin,
    annotate,
    comment_analysis,
    crosstab,
    export,
    feishu,
    history,
    interview,
    profile,
    reward_roster,
    settings_api,
    survey,
    group_tasks,
    group_operations,
    roster_sources,
    reward_batches,
)

app.include_router(group_tasks.router)
app.include_router(group_operations.router)
app.include_router(roster_sources.router)
app.include_router(reward_batches.router)

if GOOGLE_FORMS_QUALITATIVE_ENABLED:
    if not GOOGLE_FORMS_SERVICE_ACCOUNT_ENABLED:
        raise RuntimeError("已启用 Google Forms 定性入口，但未启用服务账号连接")
    if GOOGLE_FORMS_SERVICE_ACCOUNT_FILE is None:
        raise RuntimeError("已启用 Google Forms 定性入口，但未配置凭据文件")

    from app.integrations.google_forms_service_account_client import (
        GoogleFormsServiceAccountClient,
    )
    from app.routers.questionnaire_source_runtime import (
        create_questionnaire_source_runtime_router,
    )
    from app.services.questionnaire_source_runtime import (
        create_questionnaire_source_runtime,
    )

    _google_forms_client = GoogleFormsServiceAccountClient(
        GOOGLE_FORMS_SERVICE_ACCOUNT_FILE,
        forms_api_base=GOOGLE_FORMS_API_BASE,
        connect_timeout=GOOGLE_FORMS_CONNECT_TIMEOUT,
        read_timeout=GOOGLE_FORMS_READ_TIMEOUT,
    )
    _questionnaire_source_runtime = create_questionnaire_source_runtime(
        RESEARCH_ASSET_STORAGE_DIR,
        google_forms_client=_google_forms_client,
    )
    app.include_router(
        create_questionnaire_source_runtime_router(_questionnaire_source_runtime)
    )

app.include_router(survey.router)
app.include_router(settings_api.router)
app.include_router(admin.router)
app.include_router(feishu.router)
app.include_router(history.router)
app.include_router(crosstab.router)
app.include_router(export.router)
app.include_router(comment_analysis.router)
app.include_router(annotate.router)
app.include_router(interview.router)
app.include_router(profile.router)
app.include_router(reward_roster.router)

if INTERVIEW_V2_ENABLED:
    from app.routers import interview_v2

    app.include_router(interview_v2.router)
