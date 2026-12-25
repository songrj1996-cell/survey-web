"""Synthetic frozen answers only. Never start the app or read a session."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, HTTPException
import httpx


def snapshot():
    return {"report_mode": "quick", "input_snapshot": {
        "report_engine": "postwrite-v1",
        "postwrite_packet": {"questions": [
            {"key": "1", "type": "open_text"},
            {"key": "2", "type": "single_choice", "definition": {
                "role": "single_choice", "column_indexes": [2], "options": ["A", "Other"],
                "other_text": {"enabled": True}}},
        ]},
        "confirmed_columns": [{"column_indexes": [3], "role": "scale"}],
        "source_questions": [
            {"question_key": "1", "question": "活动体验", "sources": [
                {"response_id": "q1/r14", "source_id": "P00014", "text": "奖励到账慢",
                 "ids": {"账号": "00014", "空白": " "}, "profile": {"段位": "金"}},
                {"response_id": "q1/r27", "source_id": "P00027", "text": "还不错",
                 "ids": {"账号": "00027"}, "profile": {"段位": "银"}},
            ]},
            {"question_key": "2", "question": "偏好", "sources": [
                {"response_id": "q2/r14", "source_id": "P00014", "text": "Other: Trail",
                 "ids": {"账号": "", "区服": "S1"}, "profile": {"地区": "甲", "空白": None}},
                {"response_id": "q2/r27", "source_id": "P00027", "text": "A"},
            ]},
            {"question_key": "3", "question": "评分", "sources": [
                {"response_id": "q3/r14", "text": "5"},
            ]},
        ],
    }}


class QuickModeSourcesTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        # config creates DATA_DIR on first import, even for pure services.
        directory = tempfile.TemporaryDirectory(prefix="quick-sources-")
        cls.addClassCleanup(directory.cleanup)
        with patch.dict("os.environ", DATA_DIR=directory.name), patch("dotenv.load_dotenv"):
            from app.core import config
            from app.routers import survey
            from app.services import report_modes, survey_service
            from app.storage import prompts
        root = Path(directory.name)
        cls.enterClassContext(patch.multiple(
            config, REPORT_SOURCE_TRANSLATIONS_DIR=root / "translations",
            LLM_MODEL_SETTINGS_FILE=str(root / "models.json"), LLM_MODEL_CATALOG_SYNC_FILE=str(root / "catalog.json"),
        ))
        cls.enterClassContext(patch.object(prompts, "PROMPTS_FILE", str(root / "prompts.json")))
        cls.router = survey
        cls.modes = report_modes
        cls.service = survey_service

    async def test_read_only_history_dossier_reuses_html_translations_for_the_same_owner_and_version(self):
        from app.core import config, security
        from app.core.llm_model_registry import environment_defaults
        from app.services import export_html, feature_access, history_service
        from app.services import report_source_translation as translation
        from app.storage import prompts

        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="quick-history-")))
        cache, models, prompt_file = root / "translations", root / "models.json", root / "prompts.json"
        self.enterContext(patch.dict("os.environ", DATA_DIR=str(root)))
        self.enterContext(patch.multiple(
            config, REPORT_SOURCE_TRANSLATIONS_DIR=cache, LLM_MODEL_SETTINGS_FILE=str(models),
            LLM_MODEL_CATALOG_SYNC_FILE=str(root / "catalog.json"), FEISHU_LOGIN_REQUIRED=True,
        ))
        self.enterContext(patch.object(prompts, "PROMPTS_FILE", str(prompt_file)))
        # A published quick-translation model must also be selected on a plain dossier GET.
        configuration = environment_defaults()
        configuration["models"].append({"id": "synthetic-translator", "name": "合成模型", "efforts": ["default"]})
        configuration["tasks"]["quick.evidence_translation"].update(
            primary={"model": "synthetic-translator", "reasoning": "default", "max_tokens": 4096}, fallbacks=[])
        models.write_text(json.dumps({"schema_version": 1, "history": [], "current": {
            "version": 3, "configuration": configuration, "created_at": "2026-12-01", "actor_name": "合成管理员",
            "note": "", "restored_from": None,
        }}), encoding="utf-8")
        prompt_file.write_text(json.dumps({"report_source_translation_system": {"current": "合成翻译提示"}}),
                               encoding="utf-8")
        report = dict(snapshot(), owner_key="email:owner@example.test", version=2, report_md="# 反馈 R14")
        history = {"id": "archive", "mode": "standard", "owner_key": report["owner_key"],
                   "report_md": report["report_md"], "active_report_version": 2,
                   "report_versions": [dict(report, version=1, kind="initial"), dict(report, kind="regenerate")]}
        before = deepcopy(history)
        login = {"email": "reader@example.test"}
        self.enterContext(patch.multiple(security, FEISHU_LOGIN_REQUIRED=True, FEISHU_ADMIN_EMAILS={login["email"]}))
        for module in (feature_access, history_service):
            self.enterContext(patch.object(module, "_get_user_permission_levels", return_value={"survey": "view"}))
        self.enterContext(patch.object(history_service, "_load_history_with_report_numbers", return_value=[history]))

        def read(version=None):
            return self.service.get_report_player_dossier(
                "unrelated-session", history_id="archive", player="R14", version=version, login=login)

        with patch.object(translation, "collect_chat_completion", new_callable=AsyncMock) as collect:
            original = read()
            self.assertFalse(cache.exists())
            collect.assert_not_called()
            collect.return_value = json.dumps({"schema_version": 1, "translations": [{
                "response_id": "q2/r14", "question_key": "2", "offset": 0, "end_offset": len("Other: Trail"),
                "translation_zh": "其他：小径",
            }]})
            with patch.object(export_html, "runtime_log"):
                players = export_html._dossiers(report, {"R14": "R14"})
                failed = await export_html._fill_translations(players, report, "archive", "合成报告", None)
                self.assertEqual(failed, 0)
            collect.assert_awaited_once()
            self.assertEqual(collect.await_args.kwargs["models"], ("synthetic-translator",))
            collect.reset_mock()
            with patch.object(translation, "save_source_translation") as save:
                player = read()
                expected = deepcopy(original)
                expected["open_answers"][1]["translation_zh"] = "其他：小径"
                self.assertEqual(player, expected)
                self.assertEqual(player["open_answers"][1]["text"], "Other: Trail")
                self.assertEqual(read(1), original)
                self.assertEqual(history, before)
                history["owner_key"] = "email:other@example.test"
                self.assertEqual(read(), original)
                save.assert_not_called()
                collect.assert_not_called()

    def test_dossier_default_chinese_and_read_only_frontend_contract(self):
        static = Path(__file__).resolve().parents[1] / "static"
        js = (static / "js/features/report-sources.js").read_text(encoding="utf-8")
        css = (static / "report-sources.css").read_text(encoding="utf-8")
        card = js.split("function answerCard(", 1)[1].split("return card;", 1)[0]
        text = js.split("function translatedText(", 1)[1].split("return card;", 1)[0]
        refresh = js.split("function refreshTranslations()", 1)[1].split("if (bulkButton)", 1)[0]
        # Readers receive the same text and disclosure, independently of the optional action button.
        self.assertIn("allowTranslation && item.response_id", card)
        self.assertLess(text.index("rememberTranslation("), text.index("if (canEdit())"))
        self.assertIn("translations.set(item.response_id, {text: item.translation_zh})", js)
        self.assertIn("element('details', 'orig-toggle')", text)
        self.assertIn("element('summary', '', '查看外语原文')", text)
        self.assertIn("element('p', 'orig-text', text)", text)
        self.assertIn("const body = card.querySelector('.source-text')", refresh)
        self.assertIn("result?.text || card.querySelector('.orig-text').textContent", refresh)
        self.assertLess(refresh.index("body.textContent = displayed"), refresh.index("if (!action) return"))
        self.assertIn("card.querySelector('.orig-toggle').hidden = !result?.text", refresh)
        self.assertNotIn("译文 · ", js)
        self.assertIn("if (canEdit() && bulkIds.length)", js)
        self.assertIn("details.append(answerCard(item))", js)
        toggle = css.split(".source-pane details.orig-toggle {", 1)[1].split("}", 1)[0]
        for rule in ("padding: 0", "border: 0", "background: none"):
            self.assertIn(rule, toggle)
        self.assertIn(".orig-toggle summary", css)
        self.assertIn(".source-pane .orig-text", css)

    def test_dossier_merges_only_matching_player_and_splits_other_from_normal_choices(self):
        report = snapshot()
        original = deepcopy(report)
        for ref in ("R14", "r14", "P00014", "14"):
            with self.subTest(ref=ref):
                player = self.modes.report_player_dossier(report, ref)
                self.assertTrue(player["found"])
                self.assertEqual((player["player_label"], player["source_id"], player["source_row"]),
                                 ("R14", "P00014", 14))
                self.assertEqual(player["ids"], {"账号": "00014", "区服": "S1"})
                self.assertEqual(player["profile"], {"段位": "金", "地区": "甲"})
                self.assertEqual(player["open_answers"], [
                    {"response_id": "q1/r14", "question_key": "1", "question": "活动体验",
                     "question_type": "open_text", "text": "奖励到账慢", "attachments": []},
                    {"response_id": "q2/r14", "question_key": "2", "question": "偏好",
                     "question_type": "single_choice", "text": "Other: Trail", "attachments": []},
                ])
                self.assertEqual(player["objective_answers"], [
                    {"response_id": "q3/r14", "question_key": "3", "question": "评分",
                     "question_type": "scale", "text": "5"},
                ])
        other = self.modes.report_player_dossier(report, "R27")
        self.assertEqual([a["text"] for a in other["objective_answers"]], ["A"])
        self.assertEqual(report, original)

    def test_missing_player_never_reads_other_versions_or_packet_answers(self):
        report = snapshot()
        report["report_versions"] = [snapshot()]
        frozen = report["input_snapshot"]
        frozen["source_questions"] = []
        frozen["postwrite_packet"]["source_units"] = [{"player": "P00014", "original": "unused"}]
        self.assertFalse(self.modes.report_player_dossier(report, "R14")["found"])
        for ref in ("", "R", "-14", "q1/r14", "R14x"):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                self.modes.report_player_dossier(report, ref)

    def test_postwrite_p_references_resolve_exactly_to_their_frozen_players(self):
        report = snapshot()
        report["input_snapshot"]["source_questions"] = [{
            "question_key": "1", "question": "合成体验", "question_type": "open_text",
            "sources": [
                {"response_id": f"q1/r{n}", "source_id": f"P{n:05d}", "text": f"合成回答{n}"}
                for n in (65, 97, 169, 151)
            ],
        }]
        original = deepcopy(report)
        for n in (65, 97, 169, 151):
            for ref in (f"P{n:05d}", f"P{n}", f"R{n}"):
                with self.subTest(ref=ref):
                    player = self.modes.report_player_dossier(report, ref)
                    self.assertTrue(player["found"])
                    self.assertEqual(player["player_label"], f"R{n}")
                    self.assertEqual(player["source_id"], f"P{n:05d}")
                    self.assertEqual([item["text"] for item in player["open_answers"]], [f"合成回答{n}"])
        self.assertEqual(report, original)

    def test_page_search_by_player_text_and_question_with_version_wide_count(self):
        report = snapshot()
        for ref in ("R14", "r14", "P00014", "14"):
            with self.subTest(ref=ref):
                page = self.modes.report_source_page(report, player=ref)
                self.assertEqual((page["total"], page["player_count"]), (3, 2))
                self.assertEqual({i["player_label"] for i in page["items"]}, {"R14"})
                self.assertEqual([i["question_type"] for i in page["items"]],
                                 ["open_text", "single_choice", "scale"])
        for query, total in (("R14", 3), ("P00014", 3), ("到账", 1), ("偏好", 2), ("trail", 1)):
            with self.subTest(query=query):
                page = self.modes.report_source_page(report, q=query, limit=1)
                self.assertEqual((page["total"], page["player_count"], len(page["items"])), (total, 2, 1))
        page = self.modes.report_source_page(report, player="14", question_key="2", q="偏好")
        self.assertEqual([i["response_id"] for i in page["items"]], ["q2/r14"])
        page = self.modes.report_source_page(report, q="R14", offset=2, limit=1)
        self.assertEqual([i["response_id"] for i in page["items"]], ["q3/r14"])

    def test_legacy_source_without_player_or_question_type_does_not_invent_them(self):
        report = {"input_snapshot": {"source_questions": [
            {"question_key": "old", "question": "旧题目", "sources": [
                {"response_id": "legacy", "text": "历史原文"},
            ]},
        ]}}
        item = self.modes.report_source_page(report)["items"][0]
        self.assertEqual((item["player_label"], item["question_type"]), ("", ""))

    def test_numeric_keyword_is_text_and_player_filter_is_exact(self):
        report = snapshot()
        rows = report["input_snapshot"]["source_questions"][0]["sources"]
        rows.append({"response_id": "q1/r5", "source_id": "P00005", "text": "好玩"})
        rows.append({"response_id": "q1/r140", "source_id": "P00140", "text": "好玩"})
        self.assertEqual(self.modes.report_source_page(report, q="5")["total"], 1)
        self.assertEqual(self.modes.report_source_page(report, q="R14")["total"], 3)
        self.assertEqual(self.modes.report_source_page(report, player="5")["items"][0]["text"], "好玩")
        self.assertEqual(self.modes.report_source_page(report, player="14")["total"], 3)

    def test_services_forward_selected_version_and_access_context(self):
        context = {"version": 3, "history_id": "history", "login": {"name": "synthetic"}}
        with patch.object(self.service, "_report_source_snapshot", return_value=snapshot()) as resolve:
            result = self.service.get_report_player_dossier("session", player="14", **context)
            resolve.assert_called_once_with("session", **context)
            self.assertEqual(result["player_label"], "R14")
            page = self.service.get_report_sources("session", player="R27", **context)
            self.assertEqual(page["total"], 2)
        with patch.object(self.service, "_report_source_snapshot", side_effect=HTTPException(403)):
            with self.assertRaises(HTTPException) as caught:
                self.service.get_report_player_dossier("session", player="14", **context)
            self.assertEqual(caught.exception.status_code, 403)

    def test_service_rejects_invalid_and_missing_references(self):
        with patch.object(self.service, "_report_source_snapshot", return_value=snapshot()):
            for ref, status in (("bad", 400), ("R99", 404)):
                with self.subTest(ref=ref):
                    with self.assertRaises(HTTPException) as caught:
                        self.service.get_report_player_dossier("session", player=ref)
                    self.assertEqual(caught.exception.status_code, status)
                    if status == 404:
                        self.assertIn("当前版本未找到该玩家的冻结原文", caught.exception.detail)

    async def test_unpublished_player_translation_keeps_environment_fallbacks(self):
        from app.core import config
        from app.services import report_source_translation as translation

        directory = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="quick-translation-")))
        self.enterContext(patch.multiple(
            config, LLM_MODEL_SETTINGS_FILE=str(directory / "models.json"),
            LLM_MODEL_CATALOG_SYNC_FILE=str(directory / "catalog.json"),
            REPORT_SOURCE_TRANSLATIONS_DIR=directory / "translations",
            LLM_QUICK_REPORT_MODEL="synthetic-primary",
            LLM_QUICK_REPORT_FALLBACK_MODELS=["synthetic-backup"],
            LLM_QUICK_REPORT_REASONING="medium", REPORT_SOURCE_TRANSLATION_MAX_TOKENS=4096,
        ))
        response = json.dumps({"schema_version": 1, "translations": [{
            "response_id": "q2/r14", "question_key": "2", "offset": 0,
            "end_offset": len("Other: Trail"), "translation_zh": "其他：小径",
        }]})
        with (
            patch.object(self.service, "_report_source_snapshot", return_value=snapshot()),
            patch.object(translation, "_get_prompt_text", return_value="合成翻译提示"),
            patch.object(translation, "collect_chat_completion", new=AsyncMock(return_value=response)) as collect,
            patch.object(translation, "translate_report_source_items",
                         wraps=translation.translate_report_source_items) as translate,
        ):
            result = await self.service.translate_report_sources("session", version=1, response_ids=["q2/r14"])
            player = self.service.get_report_player_dossier("session", player="R14")
            self.assertEqual(player["open_answers"][1]["translation_zh"], "其他：小径")
            self.assertEqual(player["open_answers"][1]["text"], "Other: Trail")
            other = self.service.get_report_player_dossier("session", player="R14", version=2)
            self.assertNotIn("translation_zh", other["open_answers"][1])
        self.assertEqual(result["items"][0]["translation_zh"], "其他：小径")
        self.assertEqual(translate.await_args.kwargs["task_key"], "quick.evidence_translation")
        collect.assert_awaited_once()
        options = collect.await_args.kwargs
        self.assertEqual(options["models"], ("synthetic-primary", "synthetic-backup"))
        self.assertEqual(options["reasoning_effort"], "medium")
        self.assertEqual(options["max_tokens"], 4096)
        self.assertFalse((directory / "models.json").exists())

    def test_full_dossier_translation_sources_are_stable_and_exclude_account_ids(self):
        report = snapshot()
        questions = report["input_snapshot"]["source_questions"]
        questions[0]["question"] = "Event feedback"
        questions[0]["sources"][0].update(
            profile={"Region": "Europe", "年龄": "25", "备注": "中文 mixed"},
            ids={"Account ID": "never-send-this-account"})
        questions[1]["sources"][0]["profile"] = {"Region": "conflicting later value"}
        questions[2].update(question="Rating experience")
        questions[2]["sources"][0]["text"] = "Very good"
        before = deepcopy(report)
        player = self.modes.report_player_dossier(report, "P00014")
        bindings = self.modes.dossier_translation_bindings(player)
        sources = {item["response_id"]: item for item, _, _ in bindings}
        self.assertEqual(sources, {item["response_id"]: item for item, _, _ in
                                  self.modes.dossier_translation_bindings(
                                      self.modes.report_player_dossier(report, "R14"))})
        allowed = self.modes.frozen_dossier_translation_sources(report)
        for ref, source in sources.items():
            self.assertEqual(allowed[ref], source)
        self.assertEqual(player["profile"]["Region"], "Europe")
        self.assertEqual(sources["question/1"]["text"], "Event feedback")
        self.assertEqual(sources["q3/r14"]["text"], "Very good")
        self.assertEqual(player["objective_answers"][0]["question_response_id"], "question/3")
        self.assertTrue(any(ref.startswith("profile/R14/v/") for ref in sources))
        self.assertTrue(any(ref.startswith("profile_key/") for ref in sources))
        payload = json.dumps(list(sources.values()))
        for excluded in ("never-send-this-account", "Account ID", "conflicting later value"):
            self.assertNotIn(excluded, payload)
        self.assertFalse(any(item["text"] == "25" for item in sources.values()))
        self.assertEqual(report, before)

    async def test_full_dossier_endpoint_cache_and_export_share_authoritative_sources(self):
        from app.core import config
        from app.services import export_html, report_source_translation as translation
        from app.storage import prompts

        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="full-dossier-")))
        self.enterContext(patch.multiple(
            config, REPORT_SOURCE_TRANSLATIONS_DIR=root / "cache",
            LLM_MODEL_SETTINGS_FILE=str(root / "models.json"),
            LLM_MODEL_CATALOG_SYNC_FILE=str(root / "catalog.json")))
        self.enterContext(patch.object(prompts, "PROMPTS_FILE", str(root / "prompts.json")))
        report = dict(snapshot(), version=2, owner_key="synthetic-owner", report_md="# 反馈 P00014")
        questions = report["input_snapshot"]["source_questions"]
        questions[0].update(question="Event feedback")
        questions[0]["sources"][0].update(text="Late rewards", profile={"Region": "Europe"},
                                              ids={"Account ID": "keep-account-verbatim"})
        questions[2].update(question="Rating experience")
        questions[2]["sources"][0]["text"] = "Very good"
        before = deepcopy(report)
        sent = []

        async def collect(messages, **kwargs):
            fragments = json.loads(messages[1]["content"])["sources"]
            sent.extend(fragments)
            return json.dumps({"schema_version": 1, "translations": [
                {**item, "translation_zh": "中文译文：" + item["response_id"]} for item in fragments
            ]}), "synthetic-model"

        with (
            patch.object(self.service, "_report_source_snapshot", return_value=report),
            patch.object(translation, "_get_prompt_text", return_value="合成翻译"),
            patch.object(translation, "collect_chat_completion", side_effect=collect) as model,
            patch.object(export_html, "runtime_log"),
        ):
            uncached = self.service.get_report_player_dossier("session", player="R14", version=2)
            bindings = self.modes.dossier_translation_bindings(uncached)
            refs = list(dict.fromkeys(item["response_id"] for item, _, _ in bindings))
            result = await self.service.translate_report_sources("session", version=2, response_ids=refs)
            self.assertEqual({item["response_id"] for item in result["items"]}, set(refs))
            self.assertEqual({item["response_id"] for item in sent}, set(refs))
            self.assertNotIn("keep-account-verbatim", json.dumps(sent))
            model.reset_mock()
            with patch.object(translation, "lookup_cached_source_translations",
                              wraps=translation.lookup_cached_source_translations) as lookup:
                cached = self.service.get_report_player_dossier("session", player="P00014", version=2)
            lookup.assert_called_once()
            for source, target, field in self.modes.dossier_translation_bindings(cached):
                self.assertEqual(target[field], "中文译文：" + source["response_id"])
            self.assertEqual(cached["ids"]["Account ID"], "keep-account-verbatim")
            self.assertEqual(cached["profile"], uncached["profile"])
            players = export_html._dossiers(report, {"R14": "P00014"})
            self.assertEqual(await export_html._fill_translations(players, report, "session", "合成", None), 0)
            self.assertEqual(players["R14"]["profile_items"][0]["value_zh"], cached["profile_items"][0]["value_zh"])
            self.assertEqual(players["R14"]["objective_answers"][0]["text_zh"], "中文译文：q3/r14")
            self.assertEqual(players["R14"]["objective_answers"][0]["translation_status"], "complete")
            model.assert_not_awaited()
            other_version = self.service.get_report_player_dossier("session", player="R14", version=3)
            # The snapshot's resolved version is authoritative for GET.
            self.assertEqual(other_version, cached)
            report["version"] = 3
            other_version = self.service.get_report_player_dossier("session", player="R14", version=3)
            self.assertNotIn("value_zh", other_version["profile_items"][0])
            report["version"] = 2
            for bad in (["profile/R999/v/fake"], ["profile_key/fake"], ["question/missing"],
                        ["Account ID"], [], [f"question/{i}" for i in range(51)]):
                with self.subTest(bad=bad), self.assertRaises(HTTPException) as caught:
                    await self.service.translate_report_sources("session", version=2, response_ids=bad)
                self.assertEqual(caught.exception.status_code, 400)
            model.assert_not_awaited()
        self.assertEqual(report, before)

    def test_non_quick_and_retired_reports_cannot_join_question_local_numbers(self):
        for mode in ("insight", "statistics", "quick"):
            report = snapshot()
            report.update(report_mode=mode, report_md="旧报告")
            report["input_snapshot"].pop("report_engine")
            with self.subTest(mode=mode), patch.object(self.service, "_report_source_snapshot", return_value=report):
                with self.assertRaises(HTTPException) as caught:
                    self.service.get_report_player_dossier("session", player="R14")
                self.assertEqual(caught.exception.status_code, 404)

    async def test_source_routes_bind_history_version_login_and_filter(self):
        app = FastAPI()
        app.include_router(self.router.router)
        app.dependency_overrides[self.router.legacy_route_access] = lambda: None
        login = {"name": "synthetic"}
        path = "/api/report/sample/sources"
        params = {"version": 2, "history_id": "saved"}
        with (
            patch.object(self.router, "_current_login", new=AsyncMock(return_value=login)),
            patch.object(self.service, "_report_source_snapshot", return_value=snapshot()) as resolve,
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                page = await client.get(path, params={**params, "player": "R27"})
                self.assertEqual(page.status_code, 200)
                self.assertEqual(page.json()["total"], 2)
                resolve.assert_called_once_with("sample", **params, login=login)
                resolve.reset_mock()
                detail = await client.get(path + "/player/r14", params=params)
                self.assertEqual(detail.status_code, 200)
                self.assertEqual(detail.json()["ids"]["账号"], "00014")
                resolve.assert_called_once_with("sample", **params, login=login)
                self.assertEqual((await client.get(path + "/player/bad")).status_code, 400)
                self.assertEqual((await client.get(path + "/player/R99")).status_code, 404)
                self.assertEqual((await client.get(path + "/player/R14?version=0")).status_code, 422)
