"""Synthetic checks for task-level model cost tracking, with isolated storage."""
import csv
import io
import json
from contextlib import ExitStack
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.core import config, security
from app.core.feature_permissions import feature_catalog, permission_levels
from app.core.llm_context import current_llm_attempt_observer
from app.routers import admin, profile, survey
from app.services import auth, llm_cost, llm_credentials, llm_usage, report_versions, survey_service
from app.services import report_source_translation
from app.storage import llm_model_catalog_sync, llm_usage as usage_storage, sessions
from tests.test_report_versions import postwrite_completion_fixture


MEMBER = {"email": "synthetic-member@offline.invalid", "open_id": "synthetic-owner-id", "name": "合成普通用户"}
ADMIN = {"email": "synthetic-admin@offline.invalid", "open_id": "synthetic-admin-id", "name": "合成管理员"}
REPORT_ID = "1" * 32
OTHER_REPORT_ID = "2" * 32
TITLE = "私有合成问卷标题<img src=x onerror=alert(1)>"
ROLES = {"member": MEMBER, "admin": ADMIN}


def write_prices(path, entries):
    models = {}
    for model, price in entries.items():
        manual, interface = price if isinstance(price, tuple) else (None, price)
        models[model] = {"manual_price": manual, "interface": {"average_price": interface}}
    path.write_text(json.dumps({"models": models}), encoding="utf-8")


def attempt(model="primary", tokens=100_000, *, call_id="attempt", fallback=False,
            complete=True, alias="", task_key="survey.report", status="completed"):
    return {
        "status": status, "call_id": call_id, "model": model, "response_model": alias,
        "model_task_key": task_key, "fallback": fallback, "usage_complete": complete,
        "usage": None if tokens is None else {"input_tokens": tokens - 1, "output_tokens": 1, "total_tokens": tokens},
    }


def setup_routes(folder, stack):
    async def login(request: Request):
        return ROLES.get(request.headers.get("x-fixture-role") or request.cookies.get("fixture_role"))

    for module in (auth, profile, survey, llm_credentials):
        stack.enter_context(patch.object(module, "_current_login", login))
    for key in ("FEISHU_ADMIN_EMAILS", "FEISHU_ALLOWED_EMAILS"):
        stack.enter_context(patch.object(security, key, {ADMIN["email"]} if key == "FEISHU_ADMIN_EMAILS" else set()))
    for module in (config, auth, security):
        stack.enter_context(patch.object(module, "FEISHU_LOGIN_REQUIRED", True))
    whitelist = [{**MEMBER, "perms": ["survey", "audit", "usage_cost"], "enabled": True}]
    stack.enter_context(patch.object(auth, "_load_whitelist", lambda: whitelist))
    folder = Path(folder)
    session_folder = folder / "sessions"
    session_folder.mkdir()
    stack.enter_context(patch.object(sessions, "_SESSION_DIR", session_folder))
    for report_id, owner in ((REPORT_ID, MEMBER), (OTHER_REPORT_ID, ADMIN)):
        sessions.save_session(report_id, {**security._owner_from_login(owner), "mode": "standard", "title": TITLE})
    app = FastAPI()
    for router in (admin, profile, survey):
        app.include_router(router.router)
    return app


async def add_record(login, action, events, *, reference=REPORT_ID, history="", status="completed"):
    recorder = llm_usage.start_llm_usage_task(
        login, category="survey", action=action, title=TITLE, reference_id=reference, history_id=history,
    )
    for event in events:
        await recorder.on_attempt_event(event)
    recorder.finish(status)
    return recorder


class LlmCostTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        folder = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir=config.DATA_DIR)))
        self.catalog = folder / "prices.json"
        self.usage_file = folder / "usage.json"
        self.stack.enter_context(patch.object(config, "LLM_MODEL_CATALOG_SYNC_FILE", str(self.catalog)))
        self.stack.enter_context(patch.object(config, "LLM_PRICE_CURRENCY", "USD"))
        self.stack.enter_context(patch.object(config, "LLM_PRICE_UNIT_TOKENS", 1_000_000))
        self.stack.enter_context(patch.object(usage_storage, "USER_LLM_USAGE_FILE", str(self.usage_file)))
        self.app = setup_routes(folder, self.stack)
        write_prices(self.catalog, {"primary": (8, 9), "backup": 2, "alias-price": 3})

    async def test_decimal_prices_alias_and_fallback(self):
        self.assertEqual(llm_cost.calculate_cost(10, 10.0, 1_000_000), 0.0001)
        self.assertEqual(llm_cost.calculate_cost(9_876_543, 8.1, 1_000_000), 79.999998)
        first = attempt(tokens=100_000, alias="alias-price")
        second = attempt("backup", 200_000, call_id="retry", fallback=True)
        third = attempt("unknown-request", 100_000, call_id="alias", alias="alias-price")
        await add_record(MEMBER, "报告生成", [first, first, second, third])
        record = llm_usage.get_user_llm_usage(MEMBER, period="all")["records"][0]
        rows = record["model_usage_breakdown"]
        self.assertEqual([(row["estimated_cost_usd"], row["fallback"]) for row in rows],
                         [(0.8, False), (0.4, True), (0.3, False)])
        self.assertEqual(rows[0]["price_source"], "manual")
        self.assertEqual(rows[0]["call_count"], 1)
        self.assertEqual(record["cost_summary"]["estimated_cost_usd"], 1.5)

    async def test_background_report_and_partial_rerun_costs_are_report_production(self):
        await add_record(MEMBER, "后台生成报告", [attempt()])
        await add_record(MEMBER, "后台局部重做报告", [attempt()], reference="", history=REPORT_ID)
        await add_record(ADMIN, "后台生成报告", [attempt()])
        summary = llm_usage.get_report_related_usage_summary(MEMBER, history_id=REPORT_ID)
        self.assertEqual(summary["estimated_cost_usd"], 1.6)
        self.assertEqual(summary["buckets"]["generation"]["task_count"], 2)
        actions = llm_usage.get_admin_llm_cost_overview(period="all")["by_action"]
        self.assertTrue({"后台生成报告", "后台局部重做报告"} <= {item["action"] for item in actions})

    async def test_usage_response_resolves_stage_labels_without_rewriting_records(self):
        await add_record(MEMBER, "报告生成", [
            attempt(), attempt(call_id="unknown", task_key="old.custom_stage"),
            attempt(call_id="no-key", task_key=""),
        ])
        before = self.usage_file.read_bytes()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(self.app), base_url="http://fixture.test") as client:
            response = await client.get("/api/profile/llm-usage", headers={"x-fixture-role": "member"})
        rows = response.json()["records"][0]["model_usage_breakdown"]
        self.assertEqual([(row["model_task_key"], row["model_task_label"]) for row in rows],
                         [("survey.report", "报告写作"), ("old.custom_stage", ""), ("", "")])
        self.assertNotIn(b"model_task_label", before)
        self.assertEqual(self.usage_file.read_bytes(), before)

    async def test_price_cache_and_freezing(self):
        with patch.object(llm_model_catalog_sync, "read_document", wraps=llm_model_catalog_sync.read_document) as read:
            await add_record(MEMBER, "报告生成", [attempt(), attempt(call_id="retry")])
            self.assertEqual(read.call_count, 1)
            write_prices(self.catalog, {"primary": 105})
            record = llm_usage.get_user_llm_usage(MEMBER, period="all")["records"][0]
            self.assertEqual(read.call_count, 2)
        self.assertEqual(record["cost_summary"]["estimated_cost_usd"], 1.6)
        self.assertEqual(record["model_usage_breakdown"][0]["unit_price_usd"], 8)

    async def test_partial_missing_and_budget_statistics(self):
        await add_record(MEMBER, "报告生成", [attempt(tokens=100_000)])
        await add_record(ADMIN, "报告生成", [attempt(tokens=300_000)])
        await add_record(MEMBER, "报告生成", [attempt(tokens=500_000, complete=False)])
        await add_record(MEMBER, "报告生成", [attempt(tokens=500_000)], status="failed")
        await add_record(MEMBER, "报告生成", [attempt("unknown", 20)])
        result = llm_usage.get_user_llm_usage(MEMBER, period="all")["records"]
        self.assertEqual(result[0]["cost_summary"]["cost_status"], "price_missing")
        self.assertIsNone(result[0]["cost_summary"]["estimated_cost_usd"])
        self.assertEqual(result[2]["cost_summary"]["cost_status"], "partial")
        self.assertTrue(result[2]["cost_summary"]["cost_incomplete"])
        distribution = llm_usage.get_admin_llm_cost_overview(period="all")["by_action"][0]
        self.assertEqual((distribution["count"], distribution["complete_count"]), (5, 2))
        self.assertEqual((distribution["avg_usd"], distribution["p50_usd"], distribution["p90_usd"]), (1.6, 1.6, 2.24))

    async def test_unusable_catalog_and_open_attempt(self):
        self.catalog.unlink()
        await add_record(MEMBER, "报告追问", [attempt()])
        self.catalog.write_text("{broken", encoding="utf-8")
        await add_record(MEMBER, "报告追问", [attempt()])
        write_prices(self.catalog, {"primary": 8})
        await add_record(MEMBER, "报告追问", [attempt(status="started", tokens=None)])
        records = llm_usage.get_user_llm_usage(MEMBER, period="all")["records"]
        self.assertEqual([item["cost_summary"]["cost_status"] for item in records],
                         ["partial", "price_missing", "price_missing"])
        self.assertEqual(records[0]["usage_missing_call_count"], 1)
        self.assertTrue(all(item["cost_summary"]["estimated_cost_usd"] is None for item in records))

    async def test_legacy_queries_preserve_bytes_and_group_by_history(self):
        owner = llm_usage._owner_id(MEMBER)
        legacy = {"action": "题型识别", "category": "survey", "reference_id": REPORT_ID,
                  "total_tokens": 100_000, "call_count": 1, "status": "completed"}
        single = {**legacy, "id": "old-single", "models_used": ["primary"]}
        multiple = {**legacy, "id": "old-multi", "models_used": ["primary", "backup"]}
        secondary = "3" * 32
        await add_record(MEMBER, "继续核验", [attempt()], reference=secondary, history=REPORT_ID)
        await add_record(MEMBER, "报告追问", [attempt()], reference=secondary, history=secondary)
        usage_storage.mutate_llm_usage(lambda owners: owners[owner].extend([single, multiple]))
        before = self.usage_file.read_bytes()
        data = llm_usage.get_user_llm_usage(MEMBER, period="all", group_by="report")
        group, = data["report_groups"]
        self.assertEqual(group["task_count"], 4)
        self.assertEqual(group["records"][-2]["cost_summary"]["cost_status"], "legacy_single")
        self.assertEqual(group["records"][-2]["cost_summary"]["estimated_cost_usd"], 0.8)
        self.assertEqual(group["records"][-1]["cost_summary"]["cost_status"], "legacy_multi")
        self.assertIsNone(group["records"][-1]["cost_summary"]["estimated_cost_usd"])
        report = llm_usage.get_report_related_usage_summary(MEMBER, history_id=REPORT_ID)
        self.assertEqual(report["buckets"]["prep"]["task_count"], 2)
        self.assertEqual(report["buckets"]["qa"]["task_count"], 1)
        self.assertEqual(self.usage_file.read_bytes(), before)

    async def test_permissions_privacy_report_and_csv(self):
        await add_record(ADMIN, "报告生成", [attempt()], reference=OTHER_REPORT_ID)
        await add_record(MEMBER, "报告生成", [attempt()])
        await add_record(MEMBER, "=HYPERLINK(1)", [attempt()])
        self.assertEqual(permission_levels({"perms": ["usage_cost"]}), {})
        base = "/api/admin/llm-cost-overview"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(self.app), base_url="http://fixture.test") as client:
            for headers in ({}, {"x-fixture-role": "member"}):
                denied = await client.get("/api/admin/users", headers=headers)
                self.assertEqual(denied.status_code, 403)
                for url in (base, base + "/export.csv"):
                    self.assertEqual((await client.get(url, headers=headers)).status_code, denied.status_code)
            with patch.object(config, "FEISHU_LOGIN_REQUIRED", False):
                self.assertEqual((await client.get(base)).json()["summary"]["total_tasks"], 3)
                self.assertEqual((await client.get(base + "/export.csv")).status_code, 200)
                self.assertEqual((await client.get("/api/admin/users")).status_code, 403)
            headers = {"x-fixture-role": "admin"}
            response = await client.get(base, headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["summary"]["active_user_count"], 2)
            exported = await client.get(base + "/export.csv", headers=headers)
            self.assertTrue(exported.content.startswith(b"\xef\xbb\xbf"))
            self.assertEqual(exported.headers["content-type"], "text/csv; charset=utf-8")
            self.assertEqual(len(list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))), 2)
            for private in (TITLE, MEMBER["email"], MEMBER["name"], MEMBER["open_id"], "owner_id",
                            llm_usage._owner_id(MEMBER), "HYPERLINK"):
                self.assertNotIn(private, response.text)
                self.assertNotIn(private, exported.text)
            self.assertEqual((await client.get(f"/api/report/{OTHER_REPORT_ID}/usage-summary",
                                               headers={"x-fixture-role": "member"})).status_code, 404)
            self.assertEqual((await client.get(f"/api/report/{REPORT_ID}/usage-summary", headers=headers)).json()["task_count"], 0)
            related = await client.get(f"/api/report/{REPORT_ID}/usage-summary", headers={"x-fixture-role": "member"})
            self.assertEqual(related.json()["buckets"]["generation"]["estimated_cost_usd"], 0.8)
        for prefix in "=+-@":
            self.assertEqual(llm_usage._csv_cell(" \t" + prefix + "attribute"), "' \t" + prefix + "attribute")

    async def test_source_translation_uses_task_recorder(self):
        async def translated(items, **kwargs):
            await current_llm_attempt_observer()(attempt(tokens=50))
            return [{"response_id": "source-1", "translation": "合成译文"}]

        snapshot = {"input_snapshot": {"source_questions": [{"question_key": "q", "question": "合成问题", "sources": [
            {"response_id": "source-1", "text": "sample"},
        ]}]}}
        with (patch.object(survey, "require_request_llm_api_key", AsyncMock(return_value="offline")),
              patch.object(survey_service, "_report_source_snapshot", return_value=snapshot),
              patch.object(report_source_translation, "translate_report_source_items", side_effect=translated)):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(self.app), base_url="http://fixture.test") as client:
                result = await client.post(f"/api/report/{REPORT_ID}/sources/translate",
                                           headers={"x-fixture-role": "member"},
                                           json={"version": 1, "response_ids": ["source-1"]})
        self.assertEqual(result.status_code, 200, result.text)
        related = llm_usage.get_report_related_usage_summary(MEMBER, session_id=REPORT_ID)
        self.assertEqual(related["buckets"]["translate"]["estimated_cost_usd"], 0.0004)
        self.assertEqual(llm_usage.get_user_llm_usage(MEMBER)["records"][0]["action"], "证据翻译")

    async def test_resume_merges_frozen_cost_without_repricing_or_double_counting(self):
        entry, base, result = postwrite_completion_fixture()
        initial = survey_service._ReportLLMUsageTracker(quick=True)
        resumed = survey_service._ReportLLMUsageTracker(quick=True)
        first = initial.callback("writing")
        first(attempt(status="started"))
        first(attempt())
        original = initial.snapshot()
        report_versions.update_report_version(entry, base["version"], report_llm_usage=original)
        base = report_versions.resolve_report_version(entry, base["version"])
        self.assertEqual(original["phases"]["writing"]["estimated_cost_usd"], 0.8)
        write_prices(self.catalog, {"primary": 10})
        audit = resumed.callback("audit")
        audit(attempt(status="started"))
        audit(attempt())
        result["report_llm_usage"] = resumed.snapshot()
        updated = report_versions.complete_postwrite_audit_version(entry, result, expected_base=base)
        usage = updated["report_llm_usage"]
        self.assertEqual(usage["phases"]["audit"]["estimated_cost_usd"], 1.0)
        self.assertEqual(usage["totals"]["estimated_cost_usd"], 1.8)
        self.assertIsNone(usage["totals"]["model_usage"]["primary"]["unit_price_usd"])
        self.assertEqual(usage["totals"]["call_count"], 2)
        with self.assertRaises(ValueError):
            report_versions.complete_postwrite_audit_version(entry, result, expected_base=base)


async def make_browser_app(marked_path: Path):
    """Exercise the actual pages and cost routes with generated data and identity."""
    folder = Path(config.DATA_DIR)
    stack = ExitStack()
    app = setup_routes(folder, stack)
    app.state.fixture_patches = stack
    write_prices(Path(config.LLM_MODEL_CATALOG_SYNC_FILE), {"primary": 8, "backup": 2})
    await add_record(MEMBER, "报告生成", [attempt(), attempt("backup", 100_000, call_id="fallback", fallback=True)],
                     history=REPORT_ID)
    await add_record(MEMBER, "报告生成", [attempt(tokens=300_000)], history=REPORT_ID)
    await add_record(MEMBER, "继续核验", [attempt(complete=False)], history=REPORT_ID)
    await add_record(MEMBER, "方案规划", [attempt("unpriced", 100_000)])
    await add_record(MEMBER, "报告追问", [attempt(tokens=20)])
    await add_record(MEMBER, "证据翻译", [attempt(tokens=10)])
    usage_storage.mutate_llm_usage(lambda owners: owners[llm_usage._owner_id(MEMBER)].extend([
        {"id": "legacy-single", "category": "survey", "action": "题型识别", "reference_id": REPORT_ID,
         "status": "completed", "models_used": ["primary"], "total_tokens": 30, "call_count": 1},
        {"id": "legacy-multi", "category": "survey", "action": "方案调整", "reference_id": REPORT_ID,
         "status": "completed", "models_used": ["primary", "backup"], "total_tokens": 100, "call_count": 2},
    ]))
    project = Path(__file__).resolve().parents[1]
    app.mount("/static", StaticFiles(directory=project / "static"), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index():
        html = (project / "static/index.html").read_text(encoding="utf-8")
        html = "\n".join(line for line in html.splitlines() if "fonts.googleapis.com" not in line
                         and "fonts.gstatic.com" not in line)
        return html.replace("https://cdn.jsdelivr.net/npm/marked@12.0.0/marked.min.js", "/fixture/marked.js")

    @app.get("/fixture/marked.js")
    async def marked():
        from fastapi.responses import FileResponse
        return FileResponse(marked_path, media_type="text/javascript")

    @app.get("/api/feishu/me")
    async def identity(request: Request):
        login = await auth._current_login(request)
        levels = auth._get_user_permission_levels(login)
        return {**(login or {}), "logged_in": bool(login), "is_admin": security._is_admin(login),
                "login_required": config.FEISHU_LOGIN_REQUIRED,
                "feature_catalog": feature_catalog(), "permission_levels": levels, "perms": list(levels)}

    @app.post("/fixture/no-login")
    async def enable_no_login():
        config.FEISHU_LOGIN_REQUIRED = auth.FEISHU_LOGIN_REQUIRED = security.FEISHU_LOGIN_REQUIRED = False
        return {"ok": True}

    @app.get("/api/history")
    async def history():
        return {"history": []}

    @app.get("/api/ui-texts")
    async def ui_texts():
        return {}

    @app.get("/api/upload-guide")
    async def upload_guide():
        return {}

    @app.get("/api/questionnaire-sources/capabilities")
    @app.get("/api/interview/capabilities")
    async def unrelated_capabilities():
        return {"enabled": False}

    return app
