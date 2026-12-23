"""手工版业务规则与进程内 HTTP 验收。只用合成快照和临时文件，不导入 app.main。"""
from copy import deepcopy
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
import httpx


def machine_snapshot(number):
    return {
        "report_md": f"# 合成报告\n\n第 {number} 稿引用 R14、R25。",
        "report_mode": "quick", "report_status": "complete", "mode": "survey",
        "plan": {"parts": [{"name": f"方案{number}"}]},
        "report_charts": {"marker": number},
        "report_audit": {"status": "complete", "marker": f"核验{number}"},
        "input_snapshot": {
            "report_engine": "postwrite-v1",
            "source_questions": [{
                "question_key": "1", "question": "建议", "question_type": "open_text",
                "sources": [
                    {"response_id": f"1/r{row}", "source_id": f"P{row:05d}", "text": answer,
                     "ids": {"账号": f"synthetic-{row}"}, "profile": {"组别": f"组{number}"}}
                    for row, answer in ((14, "More maps please"), (25, "Improve matchmaking"))
                ],
            }],
        },
    }


class ManualReportEditTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        # config 首次导入会建目录，sessions 的相对路径和已导入模块的文件常量需另外隔离。
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory(prefix="manual-edit-")))
        with patch.dict("os.environ", DATA_DIR=str(root)), patch("dotenv.load_dotenv"):
            from app.core import config, security
            cls.enterClassContext(patch.multiple(
                config, DATA_DIR=str(root),
                WEB_LOGINS_FILE=str(root / "web_logins.json"),
                REPORT_SOURCE_TRANSLATIONS_DIR=root / "translations",
                LLM_MODEL_SETTINGS_FILE=str(root / "models.json"),
                LLM_MODEL_CATALOG_SYNC_FILE=str(root / "catalog.json"),
            ))
            from app.routers import history, survey
            from app.services import auth, export_html, report_modes, report_versions, survey_service
            from app.storage import audit_store, history as archive, report_jobs, sessions

        for module in (config, security, auth):
            cls.enterClassContext(patch.object(module, "FEISHU_LOGIN_REQUIRED", True))
        cls.enterClassContext(patch.object(report_jobs, "DATA_DIR", str(root)))
        cls.versions, cls.modes, cls.html = report_versions, report_modes, export_html
        cls.auth, cls.service, cls.sessions = auth, survey_service, sessions
        cls.archive, cls.audit, cls.root = archive, audit_store, root
        cls.app = FastAPI()
        cls.app.include_router(survey.router)
        cls.app.include_router(history.router)

    def setUp(self):
        self.source = {"filename": "synthetic.xlsx", "owner_key": "open_id:owner", "mode": "survey"}
        self.first = self.versions.append_report_version(self.source, machine_snapshot(1))

    def test_unique_manual_reedit_and_change_base_preserve_machine_snapshots(self):
        second = self.versions.append_report_version(self.source, machine_snapshot(2))
        originals = deepcopy(self.source["report_versions"])
        number = None
        for step, (base, expected) in enumerate((("V1", self.first), ("manual", self.first), (2, second))):
            stamp = f"2026-12-23T09:00:0{step}+08:00"
            body = f"# 合成报告\n\n修改 {step}，仅引用 R14。"
            manual = self.versions.upsert_manual_report_version(
                self.source, report_md=body, base_version=base, created_at=stamp,
            )
            if number is None:
                number = manual["version"]
            self.assertEqual(manual["version"], number)
            self.assertEqual(manual["kind"], "manual")
            self.assertEqual(self.source["active_report_version"], number)
            self.assertEqual(self.source["report_md"], body)
            self.assertNotIn("report_audit", self.source)
            self.assertNotIn("report_audit", manual)
            for field in ("input_snapshot", "plan", "mode", "report_mode", "report_charts"):
                self.assertEqual(manual[field], expected[field])
            for selector in (None, "manual", number):
                self.assertEqual(self.versions.resolve_report_version(self.source, selector), manual)
            summaries = self.versions.report_version_summaries(self.source)
            saved = [item for item in summaries if item["kind"] == "manual"]
            self.assertEqual(len(saved), 1)
            self.assertEqual((saved[0]["base_version"], saved[0]["created_at"]), (expected["version"], stamp))
            self.assertNotIn("report_md", saved[0])
            manual["input_snapshot"].clear()
            self.assertEqual(self.versions.resolve_report_version(self.source)["input_snapshot"], expected["input_snapshot"])
            self.assertEqual([v for v in self.source["report_versions"] if v["kind"] != "manual"], originals)
        for selector in ("manual", number):
            copy = deepcopy(self.source)
            self.assertEqual(self.versions.delete_report_version(copy, selector)["kind"], "manual")
            self.assertEqual(copy["report_versions"], originals)
            self.assertEqual(copy["report_audit"], second["report_audit"])

    def test_machine_limit_and_sequence_exclude_manual_before_and_after_capacity(self):
        self.versions.upsert_manual_report_version(self.source, report_md="手工初版")
        limit = self.versions.MAX_REPORT_VERSIONS
        for n in range(2, limit + 1):
            added = self.versions.append_report_version(self.source, machine_snapshot(n), base_version=n - 1)
            self.assertEqual(added["version"], n)
        with self.assertRaisesRegex(ValueError, "上限"):
            self.versions.append_report_version(self.source, machine_snapshot(limit + 1))
        self.versions.upsert_manual_report_version(self.source, report_md="手工更新")
        self.assertEqual(len(self.source["report_versions"]), limit + 1)
        for n in range(1, limit + 1):
            stored = self.versions.resolve_report_version(self.source, n)
            self.assertEqual(stored["report_md"], machine_snapshot(n)["report_md"])
            self.assertEqual(stored["report_audit"], machine_snapshot(n)["report_audit"])
        self.versions.delete_report_version(self.source, "manual")
        self.assertEqual(self.source["next_report_version"], limit + 1)
        self.versions.upsert_manual_report_version(self.source, report_md="满额后新建手工版")
        self.assertEqual(len(self.source["report_versions"]), limit + 1)

    def test_invalid_edits_do_not_mutate_and_legacy_body_is_preserved(self):
        legacy = {"report_md": "# 原报告\n\n未分版的正文"}
        original = deepcopy(legacy)
        for body, base in ((" \r\n\t", None), ("修订", "manual"), ("修订", 42)):
            with self.assertRaises(ValueError):
                self.versions.upsert_manual_report_version(legacy, report_md=body, base_version=base)
            self.assertEqual(legacy, original)
        self.versions.upsert_manual_report_version(legacy, report_md="修订")
        self.assertEqual(self.versions.resolve_report_version(legacy, 1)["report_md"], original["report_md"])

    async def test_deleted_player_is_neither_exported_nor_translated(self):
        body = "# 合成报告\n\n仅保留 R14。"
        self.versions.upsert_manual_report_version(self.source, report_md=body)
        selected = self.versions.resolve_report_version(self.source, "manual")
        self.assertEqual(self.modes.prepare_report_markdown(selected, "body"), body)
        self.assertEqual(self.modes.report_player_dossier(selected, "R14")["profile"], {"组别": "组1"})

        async def translate(items, **kwargs):
            return [{**item, "translation_status": "complete", "translation_zh": "模拟译文"} for item in items]

        with (
            patch.object(self.html, "runtime_log"),
            patch.object(self.html.translation, "translate_report_source_items", side_effect=translate) as translated,
        ):
            content, _, _ = await self.html.prepare_html_export(selected, report_id="synthetic")
        self.assertEqual([item["response_id"] for call in translated.await_args_list for item in call.args[0]], ["1/r14"])
        page = content.decode()
        players = json.loads(re.search(r'<script id="player-data" type="application/json">(.*?)</script>', page, re.S)[1])
        self.assertEqual(list(players), ["R14"])
        self.assertEqual(players["R14"]["open_answers"][0]["text_zh"], "模拟译文")
        self.assertIn('data-player-ref="R14"', page)
        for removed in ('data-player-ref="R25"', "synthetic-25", "Improve matchmaking", "1/r25"):
            self.assertNotIn(removed, page)

    async def _open_routes(self, *, live=True, archived=True):
        folder = self.root / self._testMethodName
        self.enterContext(patch.object(self.sessions, "_SESSION_DIR", folder / "sessions"))
        self.enterContext(patch.object(self.archive, "HISTORY_FILE", str(folder / "history.json")))
        self.enterContext(patch.object(self.audit, "AUDIT_LOG_FILE", str(folder / "audit.json")))
        self.addCleanup(self.archive.clear_history_cache)
        self.login = self.enterContext(patch.object(
            self.auth, "_request_login_candidate", return_value=("", {"open_id": "owner"}),
        ))
        self.access = self.enterContext(patch.object(self.auth, "_load_whitelist", return_value=[
            {"email": "owner", "perms": {"survey": "use"}}, {"email": "other", "perms": {"survey": "use"}},
        ]))
        self.sid = "a" * 32
        if live:
            self.sessions.save_session(self.sid, deepcopy(self.source))
        if archived:
            self.archive._save_history([{**self.source, "id": self.sid, "report_no": "R-001"}])
        self.routes = [f"/api/{family}/{self.sid}/manual-edit" for family in ("report", "history")]
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test",
        ))

    async def test_endpoints_verify_login_ownership_and_write_access(self):
        await self._open_routes()
        for actor, level, status in ((None, "use", 401), ("other", "use", 404), ("owner", "read", 403)):
            self.login.return_value = ("", {"open_id": actor} if actor else None)
            self.access.return_value[0]["perms"]["survey"] = level
            for route in self.routes:
                with self.subTest(actor=actor, route=route):
                    response = await self.client.put(route, json={"report_md": "禁止保存"})
                    self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(self.sessions.get_session(self.sid)["report_versions"], [self.first])
        self.assertEqual(self.archive._load_history()[0]["report_versions"], [self.first])

    async def test_endpoints_reject_blank_body_and_busy_report(self):
        await self._open_routes()
        for route in self.routes:
            response = await self.client.put(route, json={"report_md": "  \n"})
            self.assertEqual(response.status_code, 400, response.text)
            for lock in (self.service._report_generation_lock, self.service._report_rerun_target_lock):
                async with lock(self.sid):
                    response = await self.client.put(route, json={"report_md": "暂不允许"})
                    self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.sessions.get_session(self.sid)["report_versions"], [self.first])
        self.assertEqual(self.archive._load_history()[0]["report_versions"], [self.first])

    async def test_session_then_history_update_both_files_and_audit(self):
        await self._open_routes()
        number = None
        for route, base, body in zip(self.routes, ("V1", "manual"), ("第一次 R14、R25", "再次修订 R14")):
            response = await self.client.put(route, json={"report_md": body, "base_version": base})
            self.assertEqual(response.status_code, 200, response.text)
            payload = response.json()
            number = number or payload["version"]
            self.assertEqual((payload["kind"], payload["report_md"], payload["base_version"]), ("manual", body, 1))
            self.assertEqual((payload["active_version"], payload["selected_version"]), (number, number))
            self.assertEqual((payload["version_count"], payload["next_version"]), (1, 2))
            self.assertEqual([v["kind"] for v in payload["versions"]], ["initial", "manual"])
            self.assertNotIn("report_audit", payload)
            self.assertNotIn("input_snapshot", payload)
            self.archive.clear_history_cache()
            live, archived = self.sessions.get_session(self.sid), self.archive._load_history()[0]
            self.assertEqual(live["report_versions"], archived["report_versions"])
            for persisted in (live, archived):
                self.assertEqual(persisted["active_report_version"], number)
                self.assertEqual(persisted["report_md"], body)
                self.assertNotIn("report_audit", persisted)
                self.assertEqual(self.versions.resolve_report_version(persisted, 1), self.first)
                self.assertEqual(self.versions.resolve_report_version(persisted, "manual")["report_md"], body)
        logs = self.audit._load_audit_logs()
        self.assertEqual(len(logs), 2)
        self.assertNotIn("再次修订", str(logs))
        for key in ("", self.sid):
            result = await self.client.get(f"/api/report/{self.sid}/sources/player/R14", params={
                "version": number, "history_id": key,
            })
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["ids"], {"账号": "synthetic-14"})

    async def test_history_without_session_does_not_recreate_expired_session(self):
        await self._open_routes(live=False)
        result = await self.client.put(self.routes[1], json={"report_md": "仅归档"})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.archive._load_history()[0]["report_md"], "仅归档")
        self.assertFalse(self.sessions._session_path(self.sid).exists())

    async def test_unarchived_session_does_not_create_history(self):
        await self._open_routes(archived=False)
        result = await self.client.put(self.routes[0], json={"report_md": "仅会话"})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.sessions.get_session(self.sid)["report_md"], "仅会话")
        self.assertFalse(self.archive._load_history())
