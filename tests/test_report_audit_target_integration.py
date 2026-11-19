"""Isolated business wiring: early durable body, exact-version updates, scope."""
import asyncio
from copy import deepcopy
import json
import multiprocessing
from pathlib import Path
import tempfile
import unittest
import runpy
from unittest.mock import AsyncMock, Mock, patch

# Whole-process isolation must precede app imports, including on Windows spawn.
from scripts.run_report_audit_offline_tests import ensure_offline_environment
ensure_offline_environment()

from fastapi import HTTPException

from app.core import config
from app.schemas.report_audit import TARGET_PROTOCOL
from app.services.report_postwrite_inputs import fingerprint
from app.services.report_versions import append_report_version, update_target_audit_version, resolve_report_version, update_report_version
from tests.test_report_audit_target_contracts import BODY, frozen_fixture, capabilities


def _concurrent_history_update(target, role, count, start):
    from app.storage import history
    import time
    history.HISTORY_FILE = target
    history.DATA_DIR = str(Path(target).parent)
    if not start.wait(timeout=10):
        raise RuntimeError("合成启动协调超时")
    for number in range(count):
        def change(rows):
            version = rows[0]["report_versions"][0]
            if role == "qa":
                version["qa_messages"].append({"role": "user", "content": f"合成追问{number}"})
            else:
                version["report_audit"]["revision"] += 1
            time.sleep(0.004)
        history.mutate_history(change)


class HistoryTransactions(unittest.TestCase):
    def test_two_process_QA_and_audit_transactions_preserve_both_and_body_versions(self):
        from app.storage import history
        initial = [{"id": "synthetic", "report_md": BODY, "report_versions": [{"version": 1,
            "report_md": BODY, "qa_messages": [], "report_audit": {"revision": 0}}]}]
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)/"history.json"
            target.write_text(json.dumps(initial, ensure_ascii=False), encoding="utf-8")
            ctx = multiprocessing.get_context("spawn")
            start = ctx.Event()
            children = [ctx.Process(target=_concurrent_history_update,
                args=(str(target), role, 12, start)) for role in ("qa", "audit")]
            try:
                for child in children:
                    child.start()
                start.set()
                for child in children:
                    child.join(timeout=15)
                    self.assertFalse(child.is_alive(), "合成保存进程未按时结束")
                    self.assertEqual(child.exitcode, 0)
            finally:
                for child in children:
                    if child.is_alive():
                        child.terminate()
                    child.join(timeout=3)
            with patch.object(history, "HISTORY_FILE", str(target)), \
                 patch.object(history, "DATA_DIR", folder):
                final = history._load_history()[0]
            self.assertTrue((Path(folder) / "report_history_locks").is_dir())
            self.assertEqual(final["report_md"], BODY)
            self.assertEqual(len(final["report_versions"]), 1)
            version = final["report_versions"][0]
            self.assertEqual(version["version"], 1)
            self.assertEqual(version["report_md"], BODY)
            self.assertEqual(len(version["qa_messages"]), 12)
            self.assertEqual(version["report_audit"]["revision"], 12)

    def test_nested_read_is_reentrant_callback_failure_keeps_old_file_and_releases_lock(self):
        from app.storage import history
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(history, "HISTORY_FILE", str(Path(folder)/"history.json")), \
             patch.object(history, "DATA_DIR", folder):
            history._save_history([{"id": "synthetic", "counter": 0}])
            target = Path(history.HISTORY_FILE); before = target.read_bytes()
            def failed(rows):
                self.assertEqual(history._load_history()[0]["counter"], 0)
                rows[0]["counter"] = 99
                raise ValueError("合成事务中止")
            with self.assertRaisesRegex(ValueError, "合成事务中止"):
                history.mutate_history(failed)
            self.assertEqual(target.read_bytes(), before)
            history.mutate_history(lambda rows: rows[0].update(counter=1))
            self.assertEqual(history._load_history()[0]["counter"], 1)

    def test_file_lock_failure_never_runs_mutation_or_claims_save(self):
        from app.storage import history
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(history, "HISTORY_FILE", str(Path(folder)/"history.json")), \
             patch.object(history, "DATA_DIR", folder):
            history._save_history([{"id": "synthetic"}])
            before = Path(history.HISTORY_FILE).read_bytes()
            callback = Mock()
            with patch.object(history, "acquire_exclusive_file_lock", side_effect=OSError("合成锁失败")):
                with self.assertRaisesRegex(OSError, "合成锁失败"):
                    history.mutate_history(callback)
            callback.assert_not_called()
            self.assertEqual(Path(history.HISTORY_FILE).read_bytes(), before)


class VersionIntegration(unittest.TestCase):
    def test_sample_preparation_deduplicates_and_never_marks_human_acceptance(self):
        launcher = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "accept_report_audit_target.py"))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            original = root / "original.json"
            report = {"report_md": BODY, "report_mode": "insight", "input_snapshot": frozen_fixture(), "version": 1}
            original.write_text(json.dumps([{"report_versions": [report, {**report, "version": 2}]}]), encoding="utf-8")
            before = original.read_bytes()
            manifest = launcher["prepare_history"](original, root / "prepared")
            self.assertEqual(original.read_bytes(), before)
            self.assertEqual(len(manifest["samples"]), 1)
            self.assertEqual(manifest["additional_reports_needed"], 4)
            self.assertFalse(manifest["human_answers_locked"])
            self.assertFalse(manifest["privacy_reviewed"])
            self.assertFalse(manifest["live_authorized"])

    def test_background_update_preserves_qa_and_other_versions(self):
        source = {}
        base = {"report_md": BODY, "input_snapshot": frozen_fixture(), "report_audit": {"protocol": TARGET_PROTOCOL},
                "report_mode": "insight", "qa_messages": []}
        first = append_report_version(source, base)
        second = append_report_version(source, {**base, "report_md": BODY + "\n\n第二版"}, kind="regenerate", base_version=1)
        update_report_version(source, 1, qa_messages=[{"role": "user", "content": "新追问"}])
        audit = {"protocol": TARGET_PROTOCOL, "job_id": "a" * 32, "revision": 4, "status": "ended"}
        update_target_audit_version(source, 1, audit, body_hash=fingerprint(BODY), job_id="a" * 32)
        current = resolve_report_version(source, 1)
        self.assertEqual(current["qa_messages"][0]["content"], "新追问")
        self.assertEqual(current["report_md"], BODY)
        self.assertEqual(resolve_report_version(source, 2), second)
        self.assertEqual(source["active_report_version"], 2)
        self.assertEqual(len(source["report_versions"]), 2)
        stale = {**audit, "revision": 3, "status": "partial"}
        update_target_audit_version(source, 1, stale, body_hash=fingerprint(BODY), job_id="a" * 32)
        self.assertEqual(resolve_report_version(source, 1)["report_audit"]["revision"], 4)

    def test_wrong_body_or_job_cannot_update_selected_version(self):
        source = {}
        append_report_version(source, {"report_md": BODY, "input_snapshot": frozen_fixture(),
            "report_audit": {"protocol": TARGET_PROTOCOL, "job_id": "a" * 32}, "report_mode": "insight"})
        before = deepcopy(source)
        for body_hash, job_id in (("wrong", "a" * 32), (fingerprint(BODY), "b" * 32)):
            with self.assertRaises(ValueError):
                update_target_audit_version(source, 1, {"protocol": TARGET_PROTOCOL}, body_hash=body_hash, job_id=job_id)
        self.assertEqual(source, before)


class OfflineWriterPreparation(unittest.IsolatedAsyncioTestCase):
    def prepare_files(self, root):
        from app.services.report_postwrite_pipeline import BoundedCaller
        policy = "现有写作要求，保持原文材料并独立成文。"
        effective = policy + "\n\n" + config.POSTWRITE_OPENING_REQUIREMENTS
        caller = BoundedCaller(max_calls=0, max_tokens=0, max_seconds=0)
        frozen = frozen_fixture()
        baseline = {"current": policy, "hash": fingerprint(policy), "version": 2}
        value = {"id": "S003", "frozen": frozen, "instruction": "", "model_calls": 0}
        plan = {"baseline": {"stored_prompt_hash": fingerprint(policy), "writer_prompt_hash": fingerprint(effective),
                    "opening_requirements_hash": fingerprint(config.POSTWRITE_OPENING_REQUIREMENTS),
                    "model": caller.model, "reasoning": caller.reasoning,
                    "max_output_tokens": caller.writer_output_tokens, "max_http_attempts": 1},
                "inputs": [{"sample": "S003", "file": "S003.json", "status": "not_started",
                            "packet_hash": fingerprint(frozen["postwrite_packet"])}],
                "maximum_upstream_writer_requests": 1, "c_a_supplement_b_calls_in_this_phase": 0}
        for name, item in (("plan.json", plan), ("baseline.json", baseline), ("S003.json", value)):
            (root / name).write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")
        return plan, baseline, value, effective

    async def test_offline_requests_equal_production_A_without_executing_or_inventing_usage(self):
        from app.services import report_postwrite_pipeline as pipeline
        launcher = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "accept_report_audit_target.py"))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            plan, baseline, value, policy = self.prepare_files(root)
            no_calls = AsyncMock(side_effect=AssertionError("离线准备不得调用模型"))
            with patch.object(pipeline, "collect_chat_completion", no_calls), \
                 patch("app.integrations.llm_client.collect_chat_completion", no_calls):
                manifest = launcher["prepare_writer_requests"](root / "plan.json", root / "baseline.json", root / "out")
            no_calls.assert_not_awaited()
            prepared = json.loads((root / "out/writer-requests/S003.json").read_text(encoding="utf-8"))
            seen = []
            async def capture(request, **kwargs):
                seen.append((deepcopy(request), kwargs))
                return "合成：仅核对生产请求，不是真实报告", config.LLM_POSTWRITE_MODEL
            state = await pipeline.write_target_body(value["frozen"], prompts={"writer": policy}, collect=capture)
            self.assertTrue(state["draft"])
            self.assertEqual(len(seen), 1)
            self.assertEqual(prepared["messages"], seen[0][0])
            self.assertEqual(prepared["writer_request_hash"], fingerprint(seen[0][0]))
            self.assertEqual(prepared["parameters"]["model"], seen[0][1]["models"][0])
            self.assertEqual(prepared["parameters"]["max_output_tokens"], seen[0][1]["max_tokens"])
            self.assertEqual(prepared["parameters"]["reasoning"], seen[0][1]["reasoning_effort"])
            self.assertEqual(seen[0][1]["max_http_attempts"], 1)
            self.assertFalse(manifest["live_authorized"])
            self.assertEqual(manifest["generation_requests"], 0)
            self.assertIsNone(prepared["actual_usage"])
            self.assertIsNone(prepared["elapsed_seconds"])
            self.assertNotIn("draft", prepared)
            self.assertNotIn("LLM_API_KEY", json.dumps(manifest))

    async def test_offline_plan_rejects_changed_prompt_model_or_packet_before_writing_requests(self):
        launcher = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "accept_report_audit_target.py"))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for kind in ("prompt", "model", "packet"):
                plan, baseline, value, _ = self.prepare_files(root)
                if kind == "prompt":
                    baseline["current"] += "改写"
                    (root / "baseline.json").write_text(json.dumps(baseline), encoding="utf-8")
                elif kind == "model":
                    plan["baseline"]["model"] = "different-model"
                    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
                else:
                    plan["inputs"][0]["packet_hash"] = "0" * 64
                    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
                with self.assertRaises(ValueError):
                    launcher["prepare_writer_requests"](root / "plan.json", root / "baseline.json", root / kind)
                self.assertFalse((root / kind / "writer-requests").exists())

    async def test_registration_workload_calibration_never_enters_first_A_request(self):
        from tests.test_report_audit_target_contracts import capabilities
        launcher = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "accept_report_audit_target.py"))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _, _, value, _ = self.prepare_files(root)
            before = deepcopy(value)
            prepared = []
            no_calls = AsyncMock(side_effect=AssertionError("离线A请求对照不得调用模型"))
            for limit in (20, 2, None):
                candidate = json.loads(capabilities())
                if limit is None:
                    candidate["registration"].pop("max_owner_fragments")
                else:
                    candidate["registration"]["max_owner_fragments"] = limit
                output = root / str(limit)
                with patch.object(config, "REPORT_AUDIT_CAPABILITIES", json.dumps(candidate)), \
                     patch("app.services.report_postwrite_pipeline.collect_chat_completion", no_calls), \
                     patch("app.integrations.llm_client.collect_chat_completion", no_calls):
                    launcher["prepare_writer_requests"](root / "plan.json", root / "baseline.json", output)
                request = json.loads((output / "writer-requests/S003.json").read_text(encoding="utf-8"))
                prepared.append({key: request[key] for key in ("messages", "parameters", "writer_request_hash")})
            self.assertEqual(prepared[0], prepared[1])
            self.assertEqual(prepared[1], prepared[2])
            self.assertEqual(value, before)
            no_calls.assert_not_awaited()

    async def test_offline_plan_rejects_previous_call_or_path_escape_without_resetting_it(self):
        launcher = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "accept_report_audit_target.py"))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            plan, baseline, value, _ = self.prepare_files(root)
            value["model_calls"] = 1
            (root / "S003.json").write_text(json.dumps(value), encoding="utf-8")
            before = (root / "S003.json").read_bytes()
            with self.assertRaisesRegex(ValueError, "已有调用"):
                launcher["prepare_writer_requests"](root / "plan.json", root / "baseline.json", root / "out")
            self.assertEqual((root / "S003.json").read_bytes(), before)
            plan["inputs"][0]["file"] = "../outside.json"
            (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "计划目录"):
                launcher["prepare_writer_requests"](root / "plan.json", root / "baseline.json", root / "out")
            self.assertFalse((root / "out/writer-requests").exists())


class SaveBeforeAudit(unittest.IsolatedAsyncioTestCase):
    async def test_catalog_body_is_readable_before_automatic_background_dispatch_and_resume(self):
        import time
        import uuid
        from app.services import survey_service as service, report_audit_jobs as jobs, report_history
        from app.services import report_audit_capabilities as capacity
        from app.storage import history as history_storage
        from app.storage.report_audit_jobs import JobStore
        from app.storage.report_postwrite_runs import RunStore
        from app.schemas.report_audit import AuditActionRequest
        from tests.test_report_audit_catalog_capabilities import catalog_fixture, strategy_fixture
        from tests.test_report_audit_target_contracts import registration_fixture
        session = {"mode": "standard", "report_mode": "insight", "owner_key": "local:anonymous"}
        catalog = catalog_fixture()
        events, calls = [], []
        async def writer(*args, **kwargs):
            return {"draft": BODY, "calls": [], "usage": {"requests": 0, "usage_complete": True}}
        def save_session(sid, value):
            session.clear(); session.update(deepcopy(value))
        def save_history(sid, value):
            history_storage._save_history([{**deepcopy(value), "id": sid}])
        async def collect(messages, **options):
            calls.append(deepcopy(messages))
            self.assertEqual(options["max_http_attempts"], 1)
            call_id = uuid.uuid4().hex
            await options["on_attempt_event"]({"status": "started", "call_id": call_id, "protocol": "messages"})
            payload = json.loads(messages[1]["content"])
            result = registration_fixture() if "owner_fragments" in payload else {"results": [
                {"task_id": task["task_id"], "task_snapshot_hash": task["task_snapshot_hash"],
                 "execution_status": "completed", "verdict": "supported", "risk": "none", "reason": "合成原答支持",
                 "source_refs": task["allowed_source_refs"], "precision": task["precision"], "citation_issues": []}
                for task in payload["tasks"]]}
            await options["on_attempt_event"]({"status": "completed", "call_id": call_id, "protocol": "messages",
                "finish_reason": "end_turn", "usage_complete": True,
                "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}})
            return json.dumps(result), options["models"][0]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); store = JobStore(root / "jobs")
            native_run = jobs.run_job
            done = asyncio.Event()
            async def execute(identifier, **kwargs):
                await native_run(identifier, **kwargs, collect=collect, get_key=lambda _: "synthetic-key")
                done.set()
            with patch.object(config, "FEISHU_LOGIN_REQUIRED", False), \
                 patch.object(config, "REPORT_AUDIT_CAPACITY_SOURCE", "catalog"), \
                 patch.object(config, "REPORT_AUDIT_CAPABILITIES", json.dumps(strategy_fixture())), \
                 patch.object(capacity.catalog_storage, "read_document", side_effect=lambda: deepcopy(catalog)), \
                 patch.object(history_storage, "HISTORY_FILE", str(root / "history.json")), \
                 patch.object(history_storage, "DATA_DIR", str(root)), \
                 patch.object(jobs, "JobStore", return_value=store), patch.object(jobs, "_LIVE", {}), \
                 patch.object(jobs, "require_background_llm_api_key", return_value="synthetic-key"), \
                 patch.object(service, "require_session_access", side_effect=lambda *args, **kwargs: deepcopy(session)), \
                 patch.object(service, "save_session", side_effect=save_session), \
                 patch.object(service, "save_to_history", side_effect=save_history), \
                 patch.object(service, "_get_prompt_text", return_value="合成提示词"), \
                 patch.object(service, "PostwriteRunStore", side_effect=lambda: RunStore(root / "runs")), \
                 patch("app.services.report_postwrite_pipeline.write_target_body", side_effect=writer), \
                 patch.object(report_history, "recover_pending_target_audits", new=AsyncMock()), \
                 patch("app.integrations.llm_client._request_once", new=AsyncMock(side_effect=AssertionError("禁止真实模型传输"))) as transport:
                async for raw in service._target_postwrite_save_and_start("a" * 32, login=None,
                        frozen=frozen_fixture(), prompts={"writer": "合成写作"}, instruction="", base=None,
                        target_id="", started=time.perf_counter()):
                    event = json.loads(raw.removeprefix("data: ").strip()); events.append(event)
                    if event["type"] == "report_done":
                        self.assertEqual(calls, [])
                        self.assertEqual(list(store.records()), [])
                        self.assertEqual(resolve_report_version(history_storage._load_history()[0])["report_md"], BODY)
                self.assertEqual(events[-1]["type"], "report_audit_attached", events)
                identifier = events[-1]["report_audit"]["job_id"]
                frozen_routes = deepcopy(store.read(identifier)["routes"])
                # A directory refresh between C creation and B admission must not
                # replace task capacity evidence or increase its input envelope.
                catalog["last_success_at"] = "2026-11-19T10:00:00+00:00"
                for entry in catalog["models"].values():
                    entry["last_seen_at"] = catalog["last_success_at"]
                    entry["interface"]["context"]["max_input_tokens"] = 2000000
                stopped = jobs.stop_job(identifier, None, store=store)
                self.assertEqual(stopped["status"], "cancelled")
                jobs.continue_job(identifier, None, AuditActionRequest(version=1, idempotency_key="catalog-resume"), store=store)
                # No direct run_job call by the test: the real coordinator picks up the queued job.
                with patch.object(jobs, "run_job", side_effect=execute):
                    async with jobs.audit_jobs_lifespan(None):
                        await asyncio.wait_for(done.wait(), timeout=5)
                final = store.read(identifier)
                self.assertEqual(final["state"], "ended", final.get("reason"))
                self.assertEqual(len(calls), 2)
                self.assertEqual(final["routes"], frozen_routes)
                self.assertTrue(final["tasks"])
                for task in final["tasks"].values():
                    self.assertEqual(task["snapshot"]["route"], frozen_routes["meaning"])
                archived = history_storage._load_history()[0]
                self.assertEqual(len(archived["report_versions"]), 1)
                self.assertEqual(resolve_report_version(archived)["report_md"], BODY)
                transport.assert_not_awaited()

    async def test_observation_permission_loss_emits_terminal_reason_without_reconnect_loop(self):
        from app.services import survey_service as service
        request = type("Observation", (), {"is_disconnected": AsyncMock(return_value=False)})()
        with patch.object(service, "_current_login", new=AsyncMock(return_value=None)), \
             patch("app.services.report_audit_jobs.authorize_job", side_effect=HTTPException(403, "不可访问")):
            events = [json.loads(event.removeprefix("data: ").strip()) async for event in service.watch_target_audit("a" * 32, request)]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["type"], "audit_observation_error")
        self.assertEqual(events[0]["http_status"], 403)

    def test_target_scope_excludes_every_other_entrance_and_legacy_retry(self):
        from app.services.survey_service import _use_target_audit
        entrance = {"mode": "standard", "analysis_mode": "qualitative", "report_mode": "insight"}
        with patch.object(config, "REPORT_AUDIT_TARGET_ENABLED", True):
            self.assertTrue(_use_target_audit(entrance))
            self.assertFalse(_use_target_audit(entrance, retry_failed=True))
            for override in ({"mode": "comment"}, {"mode": "interview"}, {"mode": "quantitative"},
                             {"mode": "crosstab"}, {"analysis_mode": "quantitative"},
                             {"analysis_mode": None}, {"report_mode": "quick"}):
                self.assertFalse(_use_target_audit({**entrance, **override}), override)
        with patch.object(config, "REPORT_AUDIT_TARGET_ENABLED", False):
            self.assertFalse(_use_target_audit(entrance))

    async def test_formal_body_is_saved_even_when_job_creation_fails(self):
        from app.services import survey_service as service
        saved, history, created = {}, {}, []
        async def writer(*args, **kwargs):
            return {"draft": BODY, "calls": [], "usage": {"requests": 1, "usage_complete": False}}
        def save_session(sid, value):
            saved.update(deepcopy(value))
        def save_history(sid, value):
            history.update(deepcopy(value))
        def fail_job(version, **kwargs):
            created.append(True)
            self.assertEqual(resolve_report_version(history)["report_md"], BODY)
            self.assertEqual(resolve_report_version(saved)["report_md"], BODY)
            raise OSError("synthetic storage failure")
        with tempfile.TemporaryDirectory() as folder, \
             patch("app.services.report_postwrite_pipeline.write_target_body", side_effect=writer), \
             patch.object(service, "require_session_access", return_value={"report_mode": "insight"}), \
             patch.object(service, "save_session", side_effect=save_session), \
             patch.object(service, "save_to_history", side_effect=save_history), \
             patch.object(service, "_get_prompt_text", return_value="隔离提示词"), \
             patch.object(service, "PostwriteRunStore", side_effect=lambda: __import__("app.storage.report_postwrite_runs", fromlist=["RunStore"]).RunStore(folder)), \
             patch("app.services.report_audit_jobs.create_job", side_effect=fail_job):
            events = []
            async for event in service._target_postwrite_save_and_start(
                    "a" * 32, login=None, frozen=frozen_fixture(), prompts={"writer": "原样"}, instruction="", base=None,
                    target_id="", started=__import__("time").perf_counter()):
                value = json.loads(event.removeprefix("data: ").strip())
                events.append(value)
                if value["type"] == "report_done":
                    self.assertEqual(created, [], "正文必须先展示，不能等待任务创建或比较校验")
        done = next(event for event in events if event["type"] == "report_done")
        self.assertEqual(done["report_md"], BODY)
        self.assertEqual(done["report_audit"]["status"], "registration_pending")
        self.assertEqual(len(history["report_versions"]), 1)
        self.assertEqual(events[-1]["type"], "report_audit_attachment_failed")
        self.assertEqual(len(created), 1)


class HistoryBinding(unittest.TestCase):
    def test_saved_body_log_does_not_misreport_normal_pending_audit_as_failure(self):
        from app.services import report_runtime_logging as logs
        progress = logs.SurveyProgressLog("synthetic")
        with patch.object(progress, "emit") as emit:
            progress.observe('data: ' + json.dumps({"type": "report_done", "report_status": "partial", "audit_attachment_pending": True, "version": 1}) + '\n\n')
        self.assertTrue(progress.ended)
        args = emit.call_args.args
        self.assertEqual(args[0], "success")
        self.assertIn("正在准备独立核验", args[1])
        self.assertNotIn("补全操作", args[1])

    def test_comparison_evidence_stays_bound_to_same_body_and_input(self):
        from app.services.report_postwrite_inputs import check_comparisons
        source = {}
        frozen = frozen_fixture()
        append_report_version(source, {"report_md": BODY, "input_snapshot": frozen, "report_mode": "insight",
            "report_audit": {"protocol": TARGET_PROTOCOL, "job_id": "a" * 32}})
        comparison = check_comparisons(frozen, BODY)
        audit = {"protocol": TARGET_PROTOCOL, "job_id": "a" * 32, "revision": 1, "status": "queued", "comparison_validation": comparison}
        updated = update_target_audit_version(source, 1, audit, body_hash=fingerprint(BODY), job_id="a" * 32)
        self.assertEqual(updated["comparison_validation"], comparison)
        wrong = deepcopy(audit)
        wrong["comparison_validation"]["input_fingerprint"] = "another-input"
        with self.assertRaisesRegex(ValueError, "素材不一致"):
            update_target_audit_version(source, 1, wrong, body_hash=fingerprint(BODY), job_id="a" * 32)

    def test_pending_body_session_reads_authoritative_history_after_job_recovery(self):
        from app.services.report_history import postwrite_session_version_source
        session = {"owner_key": "local:anonymous"}
        append_report_version(session, {"report_md": BODY, "input_snapshot": frozen_fixture(), "report_mode": "insight",
            "report_audit": {"protocol": TARGET_PROTOCOL, "writer_run_id": "saved-writer"}})
        history = deepcopy(session)
        history["id"] = "same"
        update_target_audit_version(history, 1, {"protocol": TARGET_PROTOCOL, "job_id": "a" * 32, "revision": 1, "status": "queued"},
            body_hash=fingerprint(BODY), job_id="a" * 32)
        restored = postwrite_session_version_source("same", session, history_loader=lambda: [history])
        self.assertEqual(resolve_report_version(restored)["report_audit"]["job_id"], "a" * 32)
        self.assertEqual(resolve_report_version(session)["report_audit"].get("job_id"), None)

    def test_removed_version_owner_or_changed_snapshot_cannot_read_or_dispatch_detached_job(self):
        from app.services.report_history import require_target_audit_binding
        job = {"id": "a" * 32, "protocol": TARGET_PROTOCOL, "owner_key": "local:anonymous",
               "locator": {"history_id": "test", "version": 1}, "body_hash": fingerprint(BODY), "frozen": frozen_fixture()}
        entry = {"id": "test", "owner_key": "local:anonymous"}
        append_report_version(entry, {"report_md": BODY, "input_snapshot": frozen_fixture(), "report_mode": "insight",
            "report_audit": {"protocol": TARGET_PROTOCOL, "job_id": job["id"]}})
        with patch.object(config, "FEISHU_LOGIN_REQUIRED", False):
            bound = require_target_audit_binding(job, None, history_loader=lambda: [entry])
            self.assertEqual(bound["report_md"], BODY)
            for entries in ([], [{**entry, "owner_key": "another-owner"}]):
                with self.assertRaises(HTTPException) as missing:
                    require_target_audit_binding(job, None, history_loader=lambda: entries)
                self.assertEqual(missing.exception.status_code, 404)
            altered = deepcopy(entry)
            altered["report_versions"][0]["report_md"] = "被替换的正文"
            with self.assertRaises(HTTPException) as changed:
                require_target_audit_binding(job, None, history_loader=lambda: [altered])
            self.assertEqual(changed.exception.status_code, 409)
