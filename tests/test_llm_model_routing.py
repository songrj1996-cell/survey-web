"""Offline stage routing tests. Transport is fake; no credentials or network."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app.core import config
from app.core.llm_context import bind_llm_api_key, bind_llm_model_snapshot, current_llm_model_budget
from app.core.llm_model_registry import environment_defaults, fingerprint
from app.integrations import llm_client
from app.schemas.group_tasks import TaskRules
from app.services import annotate_workflow, group_tasks
from app.services import llm_model_settings as settings
from app.storage import audit_store, group_workflow, prompts
from tests.test_llm_client import _FakeClient, _FakeResponse, _sse


def snapshot(version=1, primary="test-primary", backup="test-backup"):
    configuration = environment_defaults()
    configuration["models"] = [
        {"id": name, "name": name, "efforts": ["default", "low", "high"],
         "context_tokens": 100000, "max_output_tokens": 12000,
         "verified": True, "verification_note": "synthetic fixture"}
        for name in (primary, backup)
    ]
    for task in configuration["tasks"].values():
        task.update(primary={"model": primary, "reasoning": "high", "max_tokens": 4096},
                    fallbacks=[{"model": backup, "reasoning": "low", "max_tokens": 2048}],
                    timeout_seconds=5, max_http_attempts=3)
    return {"version": version, "revision": "a" * 64, "configuration": configuration,
            "configuration_sha256": fingerprint(configuration)}


class HeaderTranslationRoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings_path = root / "models.json"
        self.enterContext(patch.multiple(config,
            LLM_MODEL_SETTINGS_FILE=str(self.settings_path),
            LLM_MODEL_CATALOG_SYNC_FILE=str(root / "catalog.json"),
            GROUP_WORKFLOW_DATA_DIR=root / "workflow",
            FEISHU_LOGIN_REQUIRED=False,
        ))
        self.enterContext(patch.object(prompts, "PROMPTS_FILE", str(root / "prompts.json")))
        self.enterContext(patch.object(audit_store, "AUDIT_LOG_FILE", str(root / "audit.json")))
        self.enterContext(patch.multiple(annotate_workflow,
            LLM_ANNOTATE_TRANSLATION_MODEL="legacy-translation",
            LLM_ANNOTATE_TRANSLATION_FALLBACK_MODELS=(),
        ))
        self.write_published_settings(snapshot())

    def write_published_settings(self, saved):
        self.settings_path.write_text(json.dumps({
            "schema_version": 1,
            "current": {
                "version": saved["version"],
                "configuration": saved["configuration"],
                "created_at": "2026-01-01T00:00:00Z",
                "actor_name": "Synthetic admin",
                "note": "",
            },
            "history": [],
        }), encoding="utf-8")

    async def test_group_upload_header_repairs_keep_the_initial_published_snapshot(self):
        task = group_tasks.create_task(TaskRules(
            name="合成反馈", payout_date="2026-01-01", base_reward=100, excellent_reward=100,
            allow_repeat=True, requires_count=False, ai_detect=False,
        ), None)
        task = group_tasks.upload_feedback(
            task["id"], task["version"], "feedback.csv", b"Player ID,Feedback\n123,Great\n", None,
        )
        self.assertTrue(task["header_translation_warning"])

        def reply(_messages, **options):
            if collector.await_count == 1:
                self.write_published_settings(snapshot(2, "new-primary", "new-backup"))
                item = {"id": "__headers__", "key": "col_0", "translation": "玩家编号"}
            else:
                item = {"id": "__headers__", "key": "col_1", "translation": "反馈"}
            return json.dumps([item]), options["models"][0]

        collector = AsyncMock(side_effect=reply)
        with patch.object(annotate_workflow, "collect_chat_completion", collector):
            result = await group_tasks.translate_upload_headers(task["id"], task["version"], None)

        self.assertEqual([call.kwargs["models"] for call in collector.await_args_list],
                         [("test-primary",), ("test-primary",)])
        self.assertEqual([call.kwargs["model_config_version"] for call in collector.await_args_list], [1, 1])
        saved = group_workflow.read("tasks", task["id"])
        for record in (result, saved):
            self.assertEqual(record["headers"], ["Player ID", "Feedback"])
            self.assertEqual(record["headers_zh"], ["玩家编号", "反馈"])
            self.assertEqual(record["header_translation_warning"], "")

    async def test_direct_header_translation_uses_published_chain_and_budget(self):
        def reply(_messages, **options):
            budget = current_llm_model_budget()
            self.assertIsNotNone(budget)
            self.assertEqual((budget["key"], budget["remaining"]), ("annotate.translation", 3))
            model, = options["models"]
            if model == "test-primary":
                raise RuntimeError("Synthetic primary model failure")
            output = json.dumps([{"id": "__headers__", "key": "col_0", "translation": "反馈"}])
            return output, model

        collector = AsyncMock(side_effect=reply)
        with patch.object(annotate_workflow, "collect_chat_completion", collector):
            translated, warning = await annotate_workflow._translate_headers(["Feedback", "中文列"])

        self.assertEqual(translated, ["反馈", "中文列"])
        self.assertEqual(warning, "")
        self.assertEqual([call.kwargs["models"] for call in collector.await_args_list],
                         [("test-primary",), ("test-backup",)])
        self.assertEqual([call.kwargs["model_config_version"] for call in collector.await_args_list], [1, 1])


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.network = patch.object(httpx.AsyncHTTPTransport, "handle_async_request",
                                    side_effect=AssertionError("network is forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)

    async def test_all_stages_use_their_own_candidate_parameters(self):
        saved = snapshot()
        collect = AsyncMock(return_value=("synthetic", "test-primary"))
        tasks = saved["configuration"]["tasks"]
        self.assertEqual(len(tasks), 45)
        self.assertIn("group_operations.announcement_translation", tasks)
        expected_tokens = {key: 4096 + index for index, key in enumerate(tasks)}
        for key, tokens in expected_tokens.items():
            tasks[key]["primary"]["max_tokens"] = tokens
        saved["configuration_sha256"] = fingerprint(saved["configuration"])
        with bind_llm_model_snapshot(saved):
            for key, tokens in expected_tokens.items():
                await settings.call_model(collect, key, [{"role": "user", "content": "fixture"}],
                                          models=("old-model",), max_tokens=9999)
                options = collect.call_args.kwargs
                self.assertEqual(options["models"], ("test-primary", "test-backup"))
                self.assertEqual(options["model_task_key"], key)
                self.assertEqual(options["model_config_version"], 1)
                self.assertEqual(options["max_tokens"], tokens)
                self.assertEqual(options["reasoning_effort"], "high")
                self.assertEqual(options["candidate_settings"][1]["reasoning"], "low")


    def test_survey_flows_select_their_own_keys(self):
        kinds = ("plan", "report", "qa", "evidence_translation", "extract", "merge", "classify")
        insight = ("survey.plan", "survey.report", "survey.qa", "evidence.translation",
                   "insight.extract", "insight.merge", "insight.classify")
        quick = ("quick.plan", "quick.report", "quick.qa", "quick.evidence_translation", *insight[4:])
        quant = tuple(f"quant.{kind}" for kind in kinds)
        for source, keys in [
            ({"report_mode": "quick"}, quick),
            ({"report_mode": "insight"}, insight),
            ({"mode": "standard"}, insight),
            ({"report_mode": "statistics"}, quant),
            ({"report_focus": "statistics"}, quant),
            ({"analysis_mode": "quantitative"}, quant),
            *[({"mode": mode}, quant) for mode in ("quantitative", "quant", "crosstab")],
        ]:
            with self.subTest(source=source):
                self.assertEqual(tuple(settings.business_model_key(kind, source) for kind in kinds), keys)
        for business, expected in (("quick", quick), ("statistics", quant), ("quantitative", quant), ("standard", insight)):
            with self.subTest(business=business), bind_llm_model_snapshot({**snapshot(), "business": business}):
                self.assertEqual(tuple(settings.business_model_key(kind) for kind in kinds), expected)

    async def test_unpublished_defaults_leave_existing_collector_contract_unchanged(self):
        saved = snapshot(0)
        options = {"models": ("legacy",), "max_tokens": 5555,
                   "reasoning_effort": None, "max_http_attempts": 1}
        collect = AsyncMock(return_value=("done", "legacy"))
        with bind_llm_model_snapshot(saved):
            await settings.call_model(collect, "survey.report", [], **options)
        self.assertEqual(collect.call_args.kwargs, options)

    async def test_selected_backup_gets_its_own_options(self):
        collect = AsyncMock(return_value=("done", "test-backup"))
        with bind_llm_model_snapshot(snapshot()):
            await settings.call_model(collect, "annotate.quality", [], selected_model="test-backup")
            self.assertEqual(collect.call_args.kwargs["models"], ("test-backup",))
            self.assertEqual(collect.call_args.kwargs["max_tokens"], 2048)
            self.assertEqual(collect.call_args.kwargs["reasoning_effort"], "low")
            with self.assertRaisesRegex(ValueError, "冻结配置"):
                await settings.call_model(collect, "annotate.quality", [], selected_model="absent")

    async def test_transport_fallback_sends_each_models_own_effort_and_output(self):
        client = _FakeClient([
            _FakeResponse(503, body=b"temporary failure"),
            _FakeResponse(lines=[_sse({"type": "response.output_text.delta", "delta": "ok"}),
                                 _sse({"type": "response.completed", "response": {"status": "completed"}})]),
        ])
        events = []
        with bind_llm_model_snapshot(snapshot()), \
             patch.object(llm_client.httpx, "AsyncClient", return_value=client), \
             patch.object(llm_client, "LLM_API_BASE", "https://synthetic.invalid"), \
             patch.object(llm_client, "LLM_REPORT_MAX_ATTEMPTS", 1):
            result = await settings.call_model(llm_client.collect_chat_completion, "survey.report", [],
                                               api_key="fixture-key", on_attempt_event=events.append)
        self.assertEqual(result, ("ok", "test-backup"))
        self.assertEqual([c["json"]["max_output_tokens"] for c in client.calls], [4096, 2048])
        self.assertEqual([c["json"]["reasoning"]["effort"] for c in client.calls], ["high", "low"])
        starts = [e for e in events if e["status"] == "started"]
        self.assertEqual([e["reasoning_effort"] for e in starts], ["high", "low"])
        self.assertEqual([e["capacity_estimate"]["model"] for e in starts], ["test-primary", "test-backup"])
        self.assertEqual([e["capacity_estimate"]["output_reserved"] for e in starts], [4096, 2048])
        self.assertTrue(all(e["model_config_version"] == 1 for e in events))

    async def test_capacity_advice_does_not_extend_http_budget(self):
        saved = snapshot()
        saved["configuration"]["models"][1]["context_tokens"] = 1024
        saved["configuration"]["tasks"]["survey.report"]["max_http_attempts"] = 1
        saved["configuration_sha256"] = fingerprint(saved["configuration"])
        client = _FakeClient([_FakeResponse(503, body=b"synthetic failure")])
        events = []
        with bind_llm_model_snapshot(saved), patch.object(llm_client.httpx, "AsyncClient", return_value=client), \
             patch.object(llm_client, "LLM_API_BASE", "https://synthetic.invalid"), \
             patch.object(llm_client, "LLM_REPORT_MAX_ATTEMPTS", 1):
            with self.assertRaisesRegex(RuntimeError, "budget exhausted"):
                await settings.call_model(llm_client.collect_chat_completion, "survey.report", [],
                                          api_key="fixture-key", on_attempt_event=events.append)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual([e["model"] for e in events], ["test-primary", "test-primary"])

    async def test_backup_capacity_logs_are_advisory_private_and_deduplicated(self):
        from app.core.llm_model_registry import estimate_candidate_capacity
        from app.services import report_runtime_logging as logs
        for context, phrase in [(None, "暂时无法估算"), (5500, "预估接近上限"), (4096, "预估达到或超出上限")]:
            with self.subTest(context=context):
                capacity = estimate_candidate_capacity([{"role": "user", "content": "合成材料" * 100}],
                    model="test-backup", context_tokens=context, output_tokens=2048)
                capacity.update(message="PRIVATE_MATERIAL", impact="PRIVATE_KEY", extra="PRIVATE_VENDOR")
                base = {"model": "test-backup", "model_config_version": 1, "model_task_key": "insight.writer",
                        "max_output_tokens": 2048, "reasoning_effort": "low", "protocol": "responses",
                        "capacity_estimate": capacity, "attempt_kind": "model_fallback"}
                state = {}
                with bind_llm_model_snapshot(snapshot()), patch.object(logs, "runtime_log") as logger:
                    for call in ("one", "two"):
                        logs.log_model_attempt({**base, "call_id": call, "status": "started"}, state=state)
                        logs.log_model_attempt({**base, "call_id": call, "status": "completed", "usage_complete": True}, state=state)
                warnings = [c for c in logger.call_args_list if "备用模型容量" in c.args[2]]
                self.assertEqual(len(warnings), 1)
                self.assertIn(phrase, warnings[0].args[2])
                self.assertIn("不代表模型服务已拒绝", warnings[0].args[2])
                self.assertIn("不阻断写作", warnings[0].args[2])
                self.assertNotIn("PRIVATE", str(logger.call_args_list))
                self.assertEqual(warnings[0].kwargs["输出预留"], 2048)

    async def test_schema_repairs_share_one_physical_http_budget(self):
        saved = snapshot()
        saved["configuration"]["tasks"]["survey.report"]["max_http_attempts"] = 2
        saved["configuration_sha256"] = fingerprint(saved["configuration"])
        client = _FakeClient([_FakeResponse(lines=[
            _sse({"type": "response.output_text.delta", "delta": "bad-json"}),
            _sse({"type": "response.completed", "response": {"status": "completed"}}),
        ]) for _ in range(2)])
        with bind_llm_model_snapshot(saved), settings.model_attempt_budget("survey.report"), \
             patch.object(llm_client.httpx, "AsyncClient", return_value=client), \
             patch.object(llm_client, "LLM_API_BASE", "https://synthetic.invalid"):
            for _ in range(2):
                await settings.call_model(llm_client.collect_chat_completion, "survey.report", [], api_key="fixture")
            with self.assertRaisesRegex(RuntimeError, "真实请求上限"):
                await settings.call_model(llm_client.collect_chat_completion, "survey.report", [], api_key="fixture")
        self.assertEqual(len(client.calls), 2)

    async def test_chat_protocol_honors_managed_effort_and_preserves_legacy_payload(self):
        clients = []
        for version in (0, 1):
            client = _FakeClient([_FakeResponse(lines=[
                _sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}),
                "data: [DONE]",
            ])])
            with bind_llm_model_snapshot(snapshot(version)), \
                 patch.object(llm_client.httpx, "AsyncClient", return_value=client), \
                 patch.object(llm_client, "LLM_API_BASE", "https://synthetic.invalid"), \
                 patch.object(llm_client, "_protocol_order", return_value=("chat",)):
                await settings.call_model(llm_client.collect_chat_completion, "survey.report", [],
                    models=("test-primary",), max_tokens=4096, reasoning_effort="high", api_key="fixture")
            clients.append(client)
        self.assertNotIn("reasoning_effort", clients[0].calls[0]["json"])
        self.assertEqual(clients[1].calls[0]["json"]["reasoning_effort"], "high")

    async def test_capability_failure_sends_no_http_request(self):
        saved = snapshot()
        saved["configuration"]["tasks"]["survey.report"]["primary"]["max_tokens"] = 13000
        saved["configuration_sha256"] = fingerprint(saved["configuration"])
        collect = AsyncMock()
        with self.assertRaisesRegex(ValueError, "快照校验"):
            async with settings.model_operation_scope(saved):
                await settings.call_model(collect, "survey.report", [])
        collect.assert_not_awaited()

    async def test_comment_and_annotation_helpers_select_separate_stages(self):
        from app.services import comment_pipeline, annotate_workflow
        collect = AsyncMock(side_effect=RuntimeError("synthetic upstream failure"))
        with bind_llm_model_snapshot(snapshot()), \
             patch.object(comment_pipeline, "collect_chat_completion", collect):
            with self.assertRaises(RuntimeError):
                await comment_pipeline._comment_json_call(task="评论主题提取", system_prompt="fixture",
                    query="fixture", models=("old",), reasoning_effort="default", max_tokens=9999,
                    validate=lambda value: None)
        self.assertEqual({c.kwargs["model_task_key"] for c in collect.await_args_list}, {"comment.extract"})
        collect = AsyncMock(return_value=("[]", "test-primary"))
        with bind_llm_model_snapshot(snapshot()), \
             patch.object(annotate_workflow, "collect_chat_completion", collect):
            await annotate_workflow._collect_annotate_json(task="translation-fixture", system_prompt="fixture",
                user_prompt="fixture", models=("old",), reasoning_effort="default", max_tokens=9999,
                parser=lambda value: ([{"text": "translated"}], ""))
        self.assertEqual(collect.call_args.kwargs["model_task_key"], "annotate.translation")

    async def test_postwrite_stages_route_without_changing_full_input(self):
        from app.services.report_postwrite_pipeline import BoundedCaller
        request = [{"role": "user", "content": "all original evidence"}]
        collect = AsyncMock(return_value=("synthetic", "test-primary"))
        with bind_llm_model_snapshot(snapshot()):
            caller = BoundedCaller(collect=collect, max_calls=0, max_tokens=0, max_seconds=0, call_seconds=0)
            for stage, key in (("writer", "insight.writer"), ("registry", "insight.registry"),
                               ("meaning:abc", "insight.meaning"), ("quantity:abc", "insight.quantity")):
                await caller.call(stage, request)
                self.assertEqual(collect.call_args.args[0], request)
                self.assertEqual(collect.call_args.kwargs["model_task_key"], key)

    async def test_quick_fallback_reserves_a_request_across_retries_and_compatibility(self):
        from app.services.report_postwrite_pipeline import BoundedCaller
        request = [{"role": "user", "content": "synthetic full input"}]
        for stage, key, limit, failures in (
            ("writer", "insight.writer", 2, [_FakeResponse(503)]),
            ("registry", "insight.registry", None, [_FakeResponse(429)]),
            ("meaning:1", "insight.meaning", 2, [_FakeResponse(404)]),
            ("quantity:1", "insight.quantity", 3,
             [_FakeResponse(404), _FakeResponse(400, body=b"unknown parameter stream_options")]),
            ("writer", "insight.writer", None, [_FakeResponse(stream_error=httpx.ReadTimeout("fixture"))]),
        ):
            saved = snapshot()
            saved["configuration"]["tasks"][key]["max_http_attempts"] = limit
            saved["configuration_sha256"] = fingerprint(saved["configuration"])
            client = _FakeClient([*failures, _FakeResponse(lines=[
                _sse({"type": "response.output_text.delta", "delta": "complete"}),
                _sse({"type": "response.completed", "response": {"status": "completed"}}),
            ])])
            events = []
            with self.subTest(stage=stage, limit=limit), bind_llm_api_key("fixture"), \
                 bind_llm_model_snapshot(settings.validate_model_snapshot(saved)), \
                 patch.object(llm_client.httpx, "AsyncClient", return_value=client), \
                 patch.multiple(llm_client, LLM_API_BASE="https://synthetic.invalid",
                                LLM_REPORT_MAX_ATTEMPTS=3, _model_cooldowns={}), \
                 patch.object(llm_client.asyncio, "sleep", side_effect=AssertionError("unexpected retry wait")):
                caller = BoundedCaller(on_event=events.append)
                self.assertEqual(await caller.call(stage, request), "complete")
                starts = [event for event in events if event["status"] == "started"]
                self.assertEqual([e["model"] for e in starts], ["test-primary"] * len(failures) + ["test-backup"])
                self.assertEqual({e["model_task_key"] for e in starts}, {key})
                self.assertEqual(len({e["request_id"] for e in starts}), 1)
                self.assertEqual(starts[-1]["attempt_kind"], "model_fallback")
                self.assertEqual(caller.ledger[0]["actual_model"], "test-backup")
                self.assertEqual(client.calls[-1]["json"]["input"], request)
                self.assertEqual(client.calls[-1]["json"]["max_output_tokens"], 2048)
                self.assertEqual(client.calls[-1]["json"]["reasoning"]["effort"], "low")

    async def test_quick_fallback_order_stops_at_success_or_explicit_limit(self):
        from app.services.report_postwrite_pipeline import BoundedCaller
        chain = ["test-primary", "test-backup", "second-backup", "last-backup"]
        for limit, first_success in ((4, 1), (None, 3), (4, 4), (2, None)):
            saved = snapshot()
            cfg = saved["configuration"]
            task = cfg["tasks"]["insight.writer"]
            task["max_http_attempts"] = limit
            for model in chain[2:]:
                cfg["models"].append({**cfg["models"][1], "id": model, "name": model})
                task["fallbacks"].append({**task["fallbacks"][0], "model": model})
            saved["configuration_sha256"] = fingerprint(cfg)
            expected = first_success or limit
            responses = [_FakeResponse(503) for _ in range(expected)]
            cooldowns = {}
            if first_success:
                responses[-1] = _FakeResponse(lines=[
                    _sse({"type": "response.output_text.delta", "delta": "ok"}),
                    _sse({"type": "response.completed", "response": {"status": "completed"}}),
                ])
            else:
                responses[-1] = _FakeResponse(403)
                cooldowns[chain[limit]] = float("inf")
            client = _FakeClient(responses)
            with self.subTest(limit=limit, first_success=first_success), bind_llm_api_key("fixture"), \
                 bind_llm_model_snapshot(settings.validate_model_snapshot(saved)), \
                 patch.object(llm_client.httpx, "AsyncClient", return_value=client), \
                 patch.multiple(llm_client, LLM_API_BASE="https://synthetic.invalid",
                                LLM_REPORT_MAX_ATTEMPTS=3, _model_cooldowns=cooldowns), \
                 patch.object(llm_client.asyncio, "sleep", side_effect=AssertionError("unexpected wait")):
                caller = BoundedCaller()
                if first_success:
                    self.assertEqual(await caller.call("writer", []), "ok")
                else:
                    with self.assertRaises(RuntimeError):
                        await caller.call("writer", [])
                self.assertEqual([call["json"]["model"] for call in client.calls], chain[:expected])
                self.assertEqual(caller.reserved, (2048 + 4096) * (limit or len(chain)))

    async def test_quick_failure_reports_last_model_not_previous_truncation(self):
        from app.services.report_postwrite_pipeline import BoundedCaller
        client = _FakeClient([_FakeResponse(lines=[
            _sse({"type": "response.incomplete", "response": {
                "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}}),
        ]), _FakeResponse(403, body=b"PRIVATE")])
        with bind_llm_model_snapshot(snapshot()), bind_llm_api_key("fixture"), \
             patch.object(llm_client, "LLM_API_BASE", "https://synthetic.invalid"), \
             patch.object(llm_client.httpx, "AsyncClient", return_value=client):
            caller = BoundedCaller()
            with self.assertRaises(RuntimeError):
                await caller.call("registry", [])
        failure = caller.ledger[0]["failure"]
        self.assertEqual(failure["model"], "test-backup")
        self.assertEqual(failure["output_cap"], 2048)
        self.assertEqual(failure["error_category"], "authentication_error")
        self.assertIsNone(failure["finish_reason"])
        self.assertIn("尝试 2 次", failure["message"])
        self.assertNotIn("PRIVATE", str(caller.ledger))

    async def test_postwrite_backup_success_keeps_unknown_primary_usage_reserved(self):
        from app.services.report_postwrite_pipeline import BoundedCaller
        async def collect(messages, **options):
            event = options["on_attempt_event"]
            await event({"status": "failed", "model": "test-primary", "finish_reason": "length",
                         "usage": {"input_tokens": 100, "output_tokens": 4096}, "usage_complete": False})
            await event({"status": "completed", "model": "test-backup", "finish_reason": "stop",
                         "usage": {"input_tokens": 100, "output_tokens": 100}, "usage_complete": True})
            return "complete backup draft", "test-backup"
        with bind_llm_model_snapshot(snapshot()):
            caller = BoundedCaller(collect=collect, max_calls=0, max_tokens=0, max_seconds=0, call_seconds=0)
            output = await caller.call("writer", [{"role": "user", "content": "all sources"}])
        self.assertEqual(output, "complete backup draft")
        self.assertEqual(caller.ledger[0]["actual_model"], "test-backup")
        self.assertFalse(caller.ledger[0]["usage_complete"])
        self.assertEqual(caller.ledger[0]["usage"]["total_tokens"], 4396)
        self.assertGreaterEqual(caller.ledger[0]["charged_or_reserved_tokens"], 4096 * 3)

    async def test_timeout_cancels_collector_and_does_not_fall_back_silently(self):
        stopped = asyncio.Event()
        async def slow(*args, **kwargs):
            try:
                await asyncio.sleep(5)
            finally:
                stopped.set()
        saved = snapshot()
        with bind_llm_model_snapshot(saved), patch.object(settings.asyncio, "timeout", wraps=asyncio.timeout) as timeout:
            with self.assertRaises(TimeoutError):
                async with asyncio.timeout(.01):
                    await settings.call_model(slow, "survey.report", [])
        self.assertTrue(stopped.is_set())

    async def test_usage_audit_keeps_frozen_parameters_fallback_and_unknown_cost(self):
        import io
        import json
        from contextlib import redirect_stdout
        from pathlib import Path
        import tempfile
        from app.core import config
        from app.services import llm_usage
        from app.storage import llm_usage as storage
        login = {"name": "离线验收员", "email": "audit@example.test"}
        with tempfile.TemporaryDirectory(dir=config.DATA_DIR) as directory, \
             patch.object(storage, "USER_LLM_USAGE_FILE", str(Path(directory) / "usage.json")), \
             bind_llm_model_snapshot(snapshot(1)), redirect_stdout(io.StringIO()):
            recorder = llm_usage.start_llm_usage_task(login, category="comment", action="合成审计")
            base = {"model_config_version": 1, "model_task_key": "comment.extract",
                    "model": "test-backup", "reasoning_effort": "low", "max_output_tokens": 2048,
                    "protocol": "responses", "fallback": False, "error": "PRIVATE_VENDOR_BODY",
                    "messages": "PRIVATE_QUESTION", "api_key": "PRIVATE_KEY"}
            for call, status in (("first", "failed"), ("second", "completed")):
                await recorder.on_attempt_event({**base, "call_id": call, "status": "started"})
                terminal = {**base, "call_id": call, "status": status, "elapsed_seconds": .25,
                            "usage": None if status == "failed" else {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
                            "usage_complete": status == "completed", "response_model": "actual-backup"}
                await recorder.on_attempt_event(terminal)
                await recorder.on_attempt_event(terminal)
            recorder.finish("completed")
            public = llm_usage.get_user_llm_usage(login, period="all")
            stored = json.loads((Path(directory) / "usage.json").read_text(encoding="utf-8"))
        record = public["records"][0]
        self.assertEqual(record["call_count"], 2)
        self.assertEqual(record["usage_missing_call_count"], 1)
        self.assertEqual(record["total_tokens"], 15)
        self.assertEqual(record["fallback_models_used"], ["test-backup", "actual-backup"])
        parameters = record["model_settings_used"][0]
        self.assertTrue(parameters["fallback"])
        self.assertEqual(parameters["model_config_version"], 1)
        self.assertEqual(parameters["model_task_key"], "comment.extract")
        self.assertEqual(parameters["reasoning_effort"], "low")
        self.assertEqual(parameters["max_output_tokens"], 2048)
        self.assertEqual(parameters["http_attempts"], 2)
        self.assertEqual(parameters["failed_attempts"], 1)
        self.assertEqual(parameters["completed_attempts"], 1)
        self.assertEqual(parameters["elapsed_seconds"], .5)
        self.assertEqual(parameters["response_models"], ["actual-backup"])
        self.assertNotIn("PRIVATE", json.dumps(stored))
        self.assertNotIn(login["email"], json.dumps(stored))

    async def test_model_logs_name_timezone_failures_retry_and_no_private_material(self):
        import io
        from contextlib import redirect_stdout
        from app.core.runtime_logging import bind_runtime_operator, reset_runtime_operator
        from app.services import report_runtime_logging as logs
        output, state = io.StringIO(), {}
        operator = bind_runtime_operator("离线验收员")
        try:
            with bind_llm_model_snapshot(snapshot(1)), redirect_stdout(output):
                base = {"model_config_version": 1, "model_task_key": "survey.report", "model": "test-primary",
                        "reasoning_effort": "high", "max_output_tokens": 4096, "protocol": "responses",
                        "api_key": "PRIVATE_KEY", "error": "PRIVATE_VENDOR_ERROR", "messages": "PRIVATE_MATERIAL"}
                logs.log_model_attempt({**base, "call_id": "a", "status": "started"}, state=state)
                failure = {**base, "call_id": "a", "status": "failed", "http_status": 401,
                           "error_category": "authentication_error", "usage_complete": False}
                logs.log_model_attempt(failure, state=state)
                logs.log_model_attempt(failure, state=state)
                logs.log_model_attempt({**base, "call_id": "b", "status": "started", "attempt_kind": "retry"}, state=state)
                logs.log_model_attempt({**base, "model": "test-backup", "call_id": "c", "status": "started",
                                       "reasoning_effort": "low", "max_output_tokens": 2048}, state=state)
        finally:
            reset_runtime_operator(operator)
        text = output.getvalue()
        for phrase in ("操作人：离线验收员", "配置版本：v1", "推理程度：high", "推理程度：low", "备用模型",
                       "正在重试", "HTTP 状态：401", "用量未知或不完整"):
            self.assertIn(phrase, text)
        self.assertEqual(text.count("本次模型请求未完成"), 1)
        self.assertNotIn("PRIVATE", text)
        self.assertNotIn("@", text)
        self.assertRegex(text, r"\d{4}-\d\d-\d\d .*?[+-]\d\d:\d\d")

    async def test_normal_batch_logs_are_summarized_but_failures_are_retained(self):
        import io
        from contextlib import redirect_stdout
        from app.services import report_runtime_logging as logs
        output, state = io.StringIO(), {}
        with bind_llm_model_snapshot(snapshot(1)), redirect_stdout(output):
            for i in range(100):
                base = {"model": "test-primary", "model_task_key": "annotate.quality", "model_config_version": 1,
                        "reasoning_effort": "high", "max_output_tokens": 4096, "protocol": "responses", "call_id": str(i)}
                logs.log_model_attempt({**base, "status": "started"}, state=state)
                logs.log_model_attempt({**base, "status": "completed", "usage_complete": True}, state=state)
            for i in range(3):
                logs.log_model_attempt({**base, "call_id": "failed-" + str(i), "status": "failed",
                                        "error_category": "rate_limited", "http_status": 429}, state=state)
        text = output.getvalue()
        self.assertEqual(text.count("本环节开始请求模型"), 1)
        self.assertEqual(text.count("本次模型请求已返回"), 1)
        self.assertEqual(text.count("HTTP 状态：429"), 3)

    async def test_survey_logging_preserves_stream_bytes_and_parent_observer(self):
        import io
        from contextlib import redirect_stdout
        from app.core.llm_context import bind_llm_attempt_observer, current_llm_attempt_observer
        from app.services import report_runtime_logging as logs
        parent = AsyncMock()
        chunk = 'data: {"type": "chunk", "content": "PRIVATE_REPORT"}\n\n'
        @logs.log_survey_stream("report")
        async def source(session_id):
            observer = current_llm_attempt_observer()
            await observer({"call_id": "a", "status": "started", "model": "test-primary"})
            await observer({"call_id": "a", "status": "completed", "model": "test-primary", "usage_complete": True})
            yield chunk
        output = io.StringIO()
        with bind_llm_attempt_observer(parent), redirect_stdout(output):
            result = [item async for item in source("synthetic")]
        self.assertEqual(result, [chunk])
        self.assertEqual(parent.await_count, 2)
        self.assertNotIn("PRIVATE", output.getvalue())
        self.assertIsNone(current_llm_attempt_observer())
        with bind_llm_attempt_observer(parent), patch.object(logs, "runtime_log", side_effect=OSError("synthetic log failure")):
            failed_log_result = [item async for item in source("synthetic")]
        self.assertEqual(failed_log_result, [chunk])
        self.assertEqual(parent.await_count, 4)

    async def test_legacy_usage_metadata_is_not_filled_from_current_task(self):
        from app.services import llm_usage
        old = {"model": "old-model", "model_config_version": None, "model_task_key": None,
               "http_attempts": 1, "response_models": [], "elapsed_seconds": 0}
        with bind_llm_model_snapshot(snapshot(2)):
            public = llm_usage._public_record({"model_settings_used": [old]})
        self.assertIsNone(public["model_settings_used"][0]["model_config_version"])
        self.assertEqual(llm_usage._public_record({})["model_settings_used"], [])


if __name__ == "__main__":
    unittest.main()
