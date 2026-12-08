"""Detached report job routes with real isolated stores and synthetic engines."""

import asyncio
import json
import tempfile
import time
import unittest
import uuid
from contextlib import ExitStack, asynccontextmanager
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, HTTPException

from app.core import config, security
from app.core.llm_context import current_llm_api_key
from app.core.responses import sse_event
from app.core.runtime_logging import current_runtime_operator
from app.routers import history, survey
from app.services import auth, feature_access, report_jobs
from app.services import report_history, report_versions, survey_service
from app.services.report_postwrite_inputs import freeze_inputs
from app.storage import history as history_storage
from app.storage import report_jobs as job_storage
from app.storage import sessions

OWNER = {"email": "writer@example.test", "name": "合成报告作者", "token": "synthetic-login-token-value"}
OTHER = {"email": "other@example.test", "name": "其他账号"}
COOKIE = "synthetic-session-cookie-value"
KEY = "synthetic-model-key-value"


class ReportBackgroundJobsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.temp = Path(self.patches.enter_context(tempfile.TemporaryDirectory(prefix="report-jobs-")))
        self.history_path = self.temp / "history.json"
        for module, name, value in (
            (job_storage, "DATA_DIR", str(self.temp)),
            (history_storage, "HISTORY_FILE", str(self.history_path)),
            (sessions, "_SESSION_DIR", self.temp / "sessions"),
            (config, "FEISHU_LOGIN_REQUIRED", True),
            (security, "FEISHU_LOGIN_REQUIRED", True),
            (report_jobs, "_ACTIVE_JOB_TASKS", {}),
            (report_jobs, "_JOB_SUBSCRIBERS", {}),
        ):
            self.patches.enter_context(patch.object(module, name, value))

        def resolve_login(request):
            cookie = request.cookies.get(config.COOKIE_NAME, "")
            return cookie, {COOKIE: OWNER, "other": OTHER, "readonly": OTHER}.get(cookie)

        self.patches.enter_context(patch.object(auth, "_request_login_candidate", side_effect=resolve_login))
        self.patches.enter_context(patch.object(feature_access, "_get_user_permission_levels", return_value={"survey": "use"}))
        self.patches.enter_context(patch.object(report_jobs, "require_background_llm_api_key", return_value=KEY))
        self.patches.enter_context(patch.object(survey, "require_request_llm_api_key", new=AsyncMock(return_value=KEY)))
        self.patches.enter_context(patch.object(survey, "audit_log", new=AsyncMock()))
        self.patches.enter_context(patch.object(history, "audit_log", new=AsyncMock()))
        self.patches.enter_context(patch("app.services.llm_credentials.start_llm_usage_task", return_value=None))
        self.validate_real_report = survey_service.validate_report_ready
        self.real_report_stream = survey_service.report_stream
        self.validate_report = self.patches.enter_context(
            patch.object(survey_service, "validate_report_ready", return_value=False)
        )
        self.patches.enter_context(patch.object(survey, "validate_report_ready", return_value=False))
        self.gate = asyncio.Event()
        self.request_login = None
        self.engine_options = []
        self.patches.enter_context(patch.object(survey_service, "report_stream", new=self.report_engine))
        # The legacy route imported the same callable by name.
        self.patches.enter_context(patch.object(survey, "report_stream", new=self.report_engine))
        self.patches.enter_context(patch.object(survey_service, "partial_report_rerun_stream", new=self.partial_engine))
        self.patches.enter_context(patch.object(history, "partial_report_rerun_stream", new=self.partial_engine))
        self.app = FastAPI()
        self.app.include_router(survey.router)
        self.app.include_router(history.router)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://survey.test")
        self.client.cookies.set(config.COOKIE_NAME, COOKIE)

    async def asyncTearDown(self):
        recorded = list(report_jobs._ACTIVE_JOB_TASKS.values())
        self.gate.set()
        if recorded:
            await asyncio.gather(*(active.task for active in recorded), return_exceptions=True)
        await self.client.aclose()

    def make_session(self, mode="insight"):
        sid = sessions.new_session()
        sessions.save_session(sid, {
            "owner_key": "email:" + OWNER["email"], "filename": "合成问卷.xlsx",
            "mode": "standard", "report_mode": mode, "rows": [["题目"], ["回答"]],
            "plan": {"parts": []}, "stats_md": "合成统计",
            "confirmed_columns": [{"name": "题目", "role": "open_text", "column_indexes": [0]}],
        })
        return sid

    def archive(self, sid, *, title="合成报告", base_version=None):
        sess = sessions.get_session(sid)
        snapshot = {"title": title, "report_md": f"# {title}\n\n合成正文。", "report_mode": sess["report_mode"]}
        if sess["report_mode"] == "quick":
            snapshot["input_snapshot"] = freeze_inputs(sess)
        version = report_versions.append_report_version(
            sess, snapshot,
            kind="regenerate" if base_version else "initial", base_version=base_version,
        )
        sessions.save_session(sid, sess)
        report_history.save_to_history(sid, sess)
        return version

    async def report_engine(self, sid, request, **options):
        self.request_login = await auth._current_login(request)
        self.engine_options.append(options)
        if isinstance(request, auth._BackgroundJobRequest):
            self.assertFalse(await request.is_disconnected())
            self.assertEqual(current_llm_api_key(), KEY)
            self.assertEqual(current_runtime_operator(), OWNER["name"])
            self.assertNotIn("token", self.request_login)
        yield sse_event({"type": "analysis_progress", "phase": "writing", "status": "active", "message": "正在写合成报告"})
        yield sse_event({"type": "chunk", "content": "进度预览\u2028" + KEY[:10]})
        yield sse_event({"type": "chunk", "content": KEY[10:] + f" / {COOKIE} / {OWNER['token']}"})
        yield sse_event({"type": "report_llm_status", "report_llm_usage": {"token": OWNER["token"], "totals": {"total_tokens": 8}}})
        await self.gate.wait()
        source = sessions.get_session(sid)
        target = source.get("rerun_target_history_id") or sid
        base_version = options.get("base_version") if options.get("generation_kind") == "regenerate" else source.get("rerun_base_version")
        if source.get("postwrite_history_rerun"):
            def persist(items):
                entry = next(item for item in items if item["id"] == target)
                base = report_versions.resolve_report_version(entry, base_version)
                return report_versions.append_report_version(
                    entry, {**base, "report_md": "# 合成历史重生成"},
                    kind="regenerate", base_version=base_version, instruction=options["instruction"],
                )
            version = history_storage.mutate_history(persist)
        else:
            version = self.archive(target, base_version=base_version)
        yield sse_event({"type": "report_done", "history_id": target, **version})

    async def partial_engine(self, hid, request, *, base_version, **options):
        yield sse_event({"type": "partial_rerun_progress", "phase": "validate", "phase_index": 1, "phase_total": 5})
        await self.gate.wait()
        version = self.archive(hid, title="合成报告的局部新版本", base_version=base_version)
        yield sse_event({"type": "partial_rerun_done", "history_id": hid, **version})

    async def start(self, sid, **options):
        return await self.client.post("/api/report-jobs/start", json={"session_id": sid, **options})

    async def start_partial(self, sid):
        return await self.client.post("/api/report-jobs/partial-rerun", json={
            "history_id": sid, "base_version": 1, "target_type": "part", "target_key": "1",
        })

    async def job_result(self, job_id):
        active = report_jobs._ACTIVE_JOB_TASKS.get(job_id)
        if active:
            await asyncio.wait_for(asyncio.shield(active.task), 3)
        response = await self.client.get(f"/api/report-jobs/{job_id}")
        self.assertEqual(response.status_code, 200)
        return response.json()

    async def disconnect_after_snapshot(self, job_id):
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "method": "GET",
            "scheme": "http", "path": f"/api/report-jobs/{job_id}/events", "query_string": b"",
            "headers": [(b"cookie", f"{config.COOKIE_NAME}={COOKIE}".encode())],
            "server": ("survey.test", 80), "client": ("192.0.2.1", 12345),
        }
        disconnected = asyncio.Event()
        frames = []

        async def receive():
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.body":
                frames.append(json.loads(message["body"].decode().split("data:", 1)[1]))
                disconnected.set()
                await asyncio.sleep(0)

        await asyncio.wait_for(self.app(scope, receive, send), 3)
        self.assertEqual(frames[0]["type"], "job_snapshot")
        self.assertEqual(frames[0]["job"]["job_id"], job_id)
        self.assertEqual(report_jobs._JOB_SUBSCRIBERS, {})
        return frames

    async def test_subscription_disconnect_keeps_engine_running_and_credentials_private(self):
        sid = self.make_session()
        start = await self.start(sid)
        self.assertEqual(start.status_code, 202, start.text)
        job_id = start.json()["job_id"]
        frames = await self.disconnect_after_snapshot(job_id)
        running = (await self.client.get(f"/api/report-jobs/{job_id}")).json()
        self.assertEqual(running["status"], "running")
        self.assertIn("进度预览\u2028", running["preview_md"])
        self.assertEqual(running["llm_usage"]["totals"]["total_tokens"], 8)
        summaries = (await self.client.get("/api/report-jobs")).json()
        self.assertTrue(summaries)
        self.assertNotIn("preview_md", summaries[0])
        self.assertNotIn("llm_usage", summaries[0])
        self.gate.set()
        completed = await self.job_result(job_id)
        self.assertEqual(completed["status"], "completed", completed)
        self.assertEqual(completed["result_history_id"], sid)
        self.assertEqual(completed["result_report_no"], "R-001")
        self.assertEqual(completed["result_version"], 1)
        self.assertEqual(json.loads(self.history_path.read_text(encoding="utf-8"))[0]["id"], sid)
        finished_sse = await self.client.get(f"/api/report-jobs/{job_id}/events")
        store_data = "".join(path.read_text(encoding="utf-8") for path in (self.temp / "report_jobs").glob("*.json"))
        for prohibited in (KEY, COOKIE, OWNER["token"]):
            self.assertNotIn(prohibited, json.dumps([start.json(), frames, running, completed, summaries]))
            self.assertNotIn(prohibited, finished_sse.text)
            self.assertNotIn(prohibited, store_data)
        self.assertIsNone(await auth._current_login(auth._BackgroundJobRequest(None, "")))
        self.assertEqual(current_llm_api_key(), "")

    async def test_cancel_works_before_engine_start_and_while_engine_is_running(self):
        first = (await self.start(self.make_session())).json()
        second = (await self.start_partial_with_base()).json()
        for job in (first, second):
            jid = job["job_id"]
            cancelled = await self.client.post(f"/api/report-jobs/{jid}/cancel")
            self.assertEqual(cancelled.status_code, 200, cancelled.text)
            self.assertEqual((await self.job_result(jid))["status"], "cancelled")
        self.assertEqual(len(history_storage._load_history()), 1)
        self.assertEqual(report_versions.resolve_report_version(history_storage._load_history()[0])["version"], 1)

    async def start_partial_with_base(self):
        sid = self.make_session()
        self.archive(sid)
        return await self.start_partial(sid)

    async def test_cancel_returns_terminal_snapshot_if_job_finishes_during_lookup(self):
        started = await self.start(self.make_session())
        job_id = started.json()["job_id"]
        running = job_storage.load_report_job(job_id)
        self.gate.set()
        completed = await self.job_result(job_id)
        self.assertEqual(completed["status"], "completed")
        self.assertNotIn(job_id, report_jobs._ACTIVE_JOB_TASKS)
        with patch.object(report_jobs, "_get_owned_record", side_effect=[
            running, job_storage.load_report_job(job_id),
        ]):
            response = await self.client.post(f"/api/report-jobs/{job_id}/cancel")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "completed")

    async def test_partial_rerun_appends_a_version_and_preserves_base(self):
        sid = self.make_session("statistics")
        base = self.archive(sid)
        started = await self.start_partial(sid)
        self.assertEqual(started.status_code, 202, started.text)
        job_id = started.json()["job_id"]
        self.gate.set()
        result = await self.job_result(job_id)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["result_version"], 2)
        archived = history_storage._load_history()[0]
        self.assertEqual(report_versions.resolve_report_version(archived, 1)["report_md"], base["report_md"])
        self.assertEqual(report_versions.resolve_report_version(archived, 2)["base_version"], 1)

    async def test_per_owner_limit_and_duplicate_session_or_history(self):
        sid = self.make_session()
        history_id = self.make_session("statistics")
        self.archive(history_id)
        self.assertEqual((await self.start(sid)).status_code, 202)
        self.assertEqual((await self.start(sid)).status_code, 409)
        self.assertEqual((await self.start_partial(history_id)).status_code, 202)
        duplicate = await self.start(history_id, history_id=history_id, generation_kind="regenerate", base_version=1)
        self.assertEqual(duplicate.status_code, 409)
        self.assertIn("查看现有任务", duplicate.text)
        third = await self.start(self.make_session())
        self.assertEqual(third.status_code, 409)
        self.assertIn("当前已有 2 份报告在后台生成", third.text)

    async def test_non_owner_cannot_access_job_or_its_source(self):
        sid = self.make_session()
        job_id = (await self.start(sid)).json()["job_id"]
        self.client.cookies.set(config.COOKIE_NAME, "other")
        for method, suffix in (
            ("GET", ""), ("GET", "/events"), ("POST", "/cancel"), ("DELETE", ""),
        ):
            response = await self.client.request(method, f"/api/report-jobs/{job_id}{suffix}")
            self.assertEqual(response.status_code, 404)
        self.assertEqual((await self.client.get("/api/report-jobs")).json(), [])
        self.assertEqual((await self.start(sid)).status_code, 404)
        with patch.object(feature_access, "_get_user_permission_levels", return_value={}):
            self.assertEqual((await self.client.get(f"/api/report-jobs/{job_id}")).status_code, 404)
            self.assertEqual((await self.start(self.make_session())).status_code, 403)

    async def test_orphan_recovery_and_seven_day_cleanup(self):
        old_id, orphan_id, foreign_id = (uuid.uuid4().hex for _ in range(3))
        now = time.time()
        for jid, overrides in (
            (old_id, {"status": "failed", "finished_at": now - 8 * 86400}),
            (orphan_id, {}),
            (foreign_id, {"_owner_key": "email:" + OTHER["email"]}),
        ):
            job_storage.save_report_job({
                "job_id": jid, "status": "running", "boot_id": report_jobs.SERVER_BOOT_ID,
                "_owner_key": "email:" + OWNER["email"], "type": "report", "started_at": now - 8 * 86400,
                "report_mode": "insight", "title": "合成恢复测试", "session_id": "", "target_history_id": "",
                **overrides,
            })
        with patch.object(report_jobs, "SERVER_BOOT_ID", "new-process-boot"):
            result = (await self.client.get("/api/report-jobs")).json()
        self.assertEqual([(job["job_id"], job["status"]) for job in result], [(orphan_id, "interrupted")])
        self.assertIn("服务已重启", result[0]["error"])
        self.assertIsNone(job_storage.load_report_job(old_id))
        self.assertEqual(job_storage.load_report_job(foreign_id)["status"], "interrupted")
        removed = await self.client.delete("/api/report-jobs/" + orphan_id)
        self.assertEqual(removed.status_code, 204)
        self.assertEqual((await self.client.get("/api/report-jobs")).json(), [])

    async def test_legacy_stream_endpoints_keep_original_events(self):
        sid = self.make_session()
        self.gate.set()
        initial = await self.client.get(f"/api/report/{sid}")
        self.assertEqual(initial.status_code, 200, initial.text)
        self.assertIn('"type": "report_done"', initial.text)
        version = await self.client.post(f"/api/report/{sid}/versions", json={"base_version": 1})
        partial = await self.client.post(f"/api/history/{sid}/partial-rerun", json={
            "base_version": 1, "target_type": "part", "target_key": "1",
        })
        for response, end_type in ((initial, "report_done"), (version, "report_done"), (partial, "partial_rerun_done")):
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIn("text/event-stream", response.headers["content-type"])
            self.assertIn(f'"type": "{end_type}"', response.text)

    async def test_all_modes_and_version_generation_reuse_existing_dispatch(self):
        self.gate.set()
        for mode in ("quick", "insight", "statistics"):
            sid = self.make_session(mode)
            job = (await self.start(sid)).json()
            self.assertEqual(job["report_mode"], mode)
            self.assertEqual((await self.job_result(job["job_id"]))["result_version"], 1)

        repeat = self.make_session("statistics")
        duplicate = sessions.get_session(repeat)
        duplicate.update(rerun_target_history_id=sid, rerun_base_version=1)
        sessions.save_session(repeat, duplicate)
        job = (await self.start(repeat, instruction="重跑", base_version=1)).json()
        self.assertEqual((await self.job_result(job["job_id"]))["result_history_id"], sid)
        regenerated = (await self.start(sid, generation_kind="regenerate", base_version=1)).json()
        self.assertEqual((await self.job_result(regenerated["job_id"]))["result_version"], 3)
        self.assertEqual(self.engine_options[-1], {
            "generation_kind": "regenerate", "base_version": 1, "instruction": "", "resume": False,
            "checkpoint_job_id": regenerated["job_id"],
        })

    async def test_interrupted_synthesis_keeps_disk_checkpoint_and_retry_reuses_stages(self):
        await self._run_interrupted_synthesis(change_plan=False)

    async def test_plan_change_invalidates_checkpoint_before_retry(self):
        await self._run_interrupted_synthesis(change_plan=True)

    async def _run_interrupted_synthesis(self, *, change_plan):
        sid = self.make_session()
        source = sessions.get_session(sid)
        source["plan"] = {
            "columns": [{"index": 0, "name": "题目", "role": "open_text"}],
            "parts": [{"name": "体验", "column_indexes": [0]}],
        }
        source["confirmed_columns"][0]["index"] = 0
        sessions.save_session(sid, source)
        synthesis_started = asyncio.Event()
        hold_synthesis = asyncio.Event()
        calls = {"themes": 0, "synthesis": 0}
        writer_checkpoints = []

        async def themes(*args, **kwargs):
            calls["themes"] += 1
            yield "diagnostics", {"0": {"status": "ok"}}
            yield "analysis_metrics", {"scope_count": 1}
            yield "result", {0: {"col_name": "题目", "total": 1, "themes": []}}

        async def synthesis(clustered, *args, **kwargs):
            self.assertIn(0, clustered)
            calls["synthesis"] += 1
            synthesis_started.set()
            await hold_synthesis.wait()
            yield "diagnostics", {"status": "completed"}
            yield "result", []

        @asynccontextmanager
        async def model_scope(*args, **kwargs):
            yield {"configuration_sha256": "synthetic-model-config"}

        async def writer(messages, query, **kwargs):
            writer_checkpoints.append(sessions.get_session(sid)["report_checkpoints"])
            return "# 合成报告\n\n## 行动建议\n\n核对合成反馈。", "mock-writer"

        with (
            patch.object(survey_service, "report_stream", new=self.real_report_stream),
            patch.object(survey_service, "model_operation_scope", new=model_scope),
            patch.object(survey_service, "audit_log", new=AsyncMock()),
            patch.object(survey_service, "_batch_qualitative_analysis", new=themes),
            patch.object(survey_service, "build_report_viewpoint_stats", new=synthesis),
            patch.object(survey_service, "compute_survey_stats", wraps=survey_service.compute_survey_stats) as stats,
            patch.object(survey_service, "_direct_writer_round", new=writer),
            patch.object(
                survey_service, "build_report_charts",
                new=partial(survey_service.build_report_charts, use_llm=False),
            ),
        ):
            started = await self.start(sid)
            self.assertEqual(started.status_code, 202, started.text)
            job_id = started.json()["job_id"]
            await asyncio.wait_for(synthesis_started.wait(), 3)
            active = report_jobs._ACTIVE_JOB_TASKS[job_id]
            active.task.cancel()  # A service shutdown, distinct from a user's stop request.
            stopped = await self.job_result(job_id)
            self.assertEqual(stopped["status"], "interrupted", stopped)
            self.assertTrue(stopped["can_resume"])
            self.assertEqual(stopped["checkpoint_phase"], "themes")
            checkpoint = sessions.get_session(sid)["report_checkpoints"]
            self.assertEqual(list(checkpoint["stages"]), ["stats", "themes"])
            self.assertIn("stats_blocks", checkpoint["stages"]["stats"])
            self.assertIn("scale_distributions", checkpoint["stages"]["stats"])
            self.assertEqual(checkpoint["stages"]["themes"]["open_text_cluster_metrics"], {"scope_count": 1})

            if change_plan:
                edited = sessions.get_session(sid)
                edited["plan"]["parts"][0]["name"] = "调整后的体验章节"
                sessions.save_session(sid, edited)
            hold_synthesis.set()
            retried = await self.client.post(f"/api/report-jobs/{job_id}/retry", json={"resume": True})
            self.assertEqual(retried.status_code, 202, retried.text)
            self.assertEqual(retried.json()["job_id"], job_id)
            done = await self.job_result(job_id)
            self.assertEqual(done["status"], "completed", done)
            self.assertEqual(done["result_version"], 1)
            self.assertEqual(done["phase_details"]["stats"]["reused"], not change_plan)
            self.assertEqual(done["phase_details"]["themes"].get("reused", False), not change_plan)
            self.assertEqual(calls, {"themes": 2 if change_plan else 1, "synthesis": 2})
            self.assertEqual(stats.await_count, 2 if change_plan else 1)
            self.assertIn("viewpoint_diagnostics", writer_checkpoints[0]["stages"]["synthesis"])
            self.assertEqual(writer_checkpoints[0]["signature"] != checkpoint["signature"], change_plan)
            self.assertNotIn("report_checkpoints", sessions.get_session(sid))

    async def test_restart_and_abandon_clear_only_the_owned_attempt(self):
        for action in ("restart", "abandon"):
            sid = self.make_session()
            started = await self.start(sid)
            job_id = started.json()["job_id"]
            session = sessions.get_session(sid)
            session["selected_question_keys"] = ["0"]
            session["report_checkpoints"] = {"job_id": job_id, "stages": {"stats": {}}}
            sessions.save_session(sid, session)
            await self.client.post(f"/api/report-jobs/{job_id}/cancel")
            stopped = await self.job_result(job_id)
            self.assertEqual(stopped["status"], "cancelled")
            self.assertTrue(stopped["can_resume"])
            if action == "restart":
                response = await self.client.post(f"/api/report-jobs/{job_id}/restart")
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["session_id"], sid)
                self.assertEqual(response.json()["selected_question_keys"], ["0"])
                self.assertNotIn("plan", sessions.get_session(sid))
                self.assertFalse((await self.job_result(job_id))["can_resume"])
                self.assertNotIn(job_id, [job["job_id"] for job in (await self.client.get("/api/report-jobs")).json()])
            else:
                response = await self.client.delete(f"/api/report-jobs/{job_id}")
                self.assertEqual(response.status_code, 204, response.text)
                self.assertIsNone(job_storage.load_report_job(job_id))
            result = sessions.get_session(sid)
            self.assertNotIn("report_checkpoints", result)
            self.assertEqual(result["rows"], session["rows"])

    async def test_credential_gate_does_not_leave_a_running_record(self):
        with patch.object(report_jobs, "require_background_llm_api_key", side_effect=HTTPException(428, "请先配置密钥")):
            response = await self.start(self.make_session())
        self.assertEqual(response.status_code, 428)
        self.assertEqual(job_storage.list_report_jobs(), [])

    async def test_statistics_uses_owner_key_when_server_default_key_is_empty(self):
        self.gate.set()
        self.validate_report.side_effect = self.validate_real_report
        with (
            patch.object(survey_service, "LLM_API_KEY", ""),
            patch.object(survey_service, "has_task_model", return_value=True),
        ):
            started = await self.start(self.make_session("statistics"))
            self.assertEqual(started.status_code, 202, started.text)
            result = await self.job_result(started.json()["job_id"])
        self.assertEqual(result["status"], "completed", result)

    async def test_history_regeneration_works_after_original_session_has_expired(self):
        hid = self.make_session("quick")
        original = self.archive(hid)
        sessions._session_path(hid).unlink()
        self.gate.set()
        response = await self.start(hid, generation_kind="regenerate", history_id=hid, base_version=1, instruction="新一版")
        self.assertEqual(response.status_code, 202, response.text)
        summary = response.json()
        self.assertNotEqual(summary["session_id"], hid)
        result = await self.job_result(summary["job_id"])
        self.assertEqual((result["result_history_id"], result["result_version"]), (hid, 2), result)
        archived = history_storage._load_history()[0]
        self.assertEqual(report_versions.resolve_report_version(archived, 1)["report_md"], original["report_md"])
        self.assertEqual(report_versions.resolve_report_version(archived, 2)["instruction"], "新一版")

    async def test_failed_terminal_write_is_retried_without_losing_archived_result(self):
        start = await self.start(self.make_session())
        job_id = start.json()["job_id"]
        save = report_jobs.save_report_job
        terminal_write_failed = False

        def fail_first_terminal_write(record):
            nonlocal terminal_write_failed
            if record["status"] == "completed" and not terminal_write_failed:
                terminal_write_failed = True
                raise PermissionError("temporary file conflict")
            return save(record)

        with patch.object(report_jobs, "save_report_job", side_effect=fail_first_terminal_write):
            self.gate.set()
            completed = await self.job_result(job_id)
        self.assertTrue(terminal_write_failed)
        self.assertEqual(job_storage.load_report_job(job_id)["status"], "completed")
        self.assertEqual(completed["result_version"], 1)
        self.assertNotIn(job_id, report_jobs._ACTIVE_JOB_TASKS)
