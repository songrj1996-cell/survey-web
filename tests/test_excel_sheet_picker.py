"""Synthetic workbook tests. Only a router-only ASGI app is assembled."""
import hashlib
import io
import os
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import AsyncMock, patch

import httpx
import openpyxl
from fastapi import FastAPI

from app.core.parsing import _parse_excel, inspect_excel_sheets, parse_file_with_cell_metadata


def workbook_bytes(workbook):
    with io.BytesIO() as output:
        workbook.save(output)
        workbook.close()
        return output.getvalue()


def response_workbook():
    workbook = openpyxl.Workbook()
    intro = workbook.active
    intro.title = "说明"
    intro.append(["说明"])
    hidden = workbook.create_sheet("内部表")
    hidden.sheet_state = "veryHidden"
    for i in range(8):
        hidden.append([i])
    responses = workbook.create_sheet("问卷回复")
    responses.append(["玩家 ID", "反馈"])
    responses.append(["001", "第一份回复"])
    responses.append(['="002"', "第二份回复"])
    responses["J20"].number_format = "0"
    alternate = workbook.create_sheet("备用数据")
    alternate.append(["备注"])
    alternate.append(["另一张表的内容"])
    return workbook_bytes(workbook)


class ExcelSheetParsingTests(unittest.TestCase):
    def test_inspects_visible_sheets_in_workbook_order_and_recommends_largest(self):
        result = inspect_excel_sheets("responses.XLSX", response_workbook())
        self.assertTrue(result["is_excel"])
        self.assertEqual(result["default_sheet"], "问卷回复")
        self.assertEqual(result["recommended_sheet"], "问卷回复")
        self.assertEqual([sheet["index"] for sheet in result["sheets"]], [0, 2, 3])
        self.assertEqual(result["sheets"][1], {
            "name": "问卷回复",
            "index": 2,
            "is_active": False,
            "row_count": 3,
            "col_count": 2,
            "headers_preview": ["玩家 ID", "反馈"],
        })

    def test_preserves_active_on_tie_and_without_sample_rows(self):
        for with_samples in (False, True):
            with self.subTest(with_samples=with_samples):
                workbook = openpyxl.Workbook()
                workbook.active.append(["第一张"])
                active = workbook.create_sheet("当前")
                active.append([None, "长" * 40, " ", "B", "C", "D", "E", "F"])
                if with_samples:
                    workbook.active.append(["甲"])
                    active.append(["乙"])
                workbook.active = active
                result = inspect_excel_sheets("responses.xlsx", workbook_bytes(workbook))
                self.assertEqual(result["default_sheet"], "当前")
                self.assertTrue(result["sheets"][1]["is_active"])
                self.assertEqual(result["sheets"][1]["headers_preview"], ["长" * 30, "B", "C", "D", "E"])

    def test_csv_single_sheet_and_invalid_workbook(self):
        self.assertEqual(inspect_excel_sheets("test.csv", b"id\n001\n"), {
            "is_excel": False, "sheets": [], "default_sheet": None,
        })
        workbook = openpyxl.Workbook()
        workbook.active.title = "唯一表"
        result = inspect_excel_sheets("single.xlsx", workbook_bytes(workbook))
        self.assertEqual(len(result["sheets"]), 1)
        self.assertEqual(result["default_sheet"], "唯一表")
        with self.assertRaisesRegex(ValueError, r"无法解析 \.xlsx"):
            inspect_excel_sheets("corrupt.xlsx", b"not an excel workbook")

    def test_selected_tab_controls_values_and_cell_metadata(self):
        content = response_workbook()
        self.assertEqual(_parse_excel(content), [["说明"]])
        self.assertEqual(_parse_excel(content, sheet_name="备用数据"), [["备注"], ["另一张表的内容"]])
        self.assertEqual(_parse_excel(content, sheet_name="内部表")[0], ["0"])
        rows, issues = parse_file_with_cell_metadata("test.xlsx", content, sheet_name="问卷回复")
        self.assertEqual(rows[0], ["玩家 ID", "反馈"])
        self.assertEqual(rows[1], ["001", "第一份回复"])
        self.assertEqual(rows[2], ["", "第二份回复"])
        self.assertEqual(set(issues), {"2:0"})
        self.assertIn("公式", issues["2:0"])
        with self.assertRaisesRegex(ValueError, "找不到工作表：不存在"):
            _parse_excel(content, sheet_name="不存在")
        with self.assertRaisesRegex(ValueError, "找不到工作表：不存在"):
            parse_file_with_cell_metadata("test.xlsx", content, sheet_name="不存在")


class ExcelSheetUploadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        data_dir = self.stack.enter_context(tempfile.TemporaryDirectory(prefix="sheet-picker-tests-"))
        self.stack.enter_context(patch.dict(os.environ, {"DATA_DIR": data_dir}))

        from app.routers import annotate, crosstab, survey
        from app.services import annotate_workflow, auth, crosstab_service, feature_access, survey_service

        self.survey_service = survey_service
        self.feature_access = feature_access
        self.inspection_routes = (survey, annotate)
        self.content = response_workbook()
        self.sessions = {}
        for service in (survey_service, crosstab_service):
            self.stack.enter_context(patch.object(service, "new_session", return_value="mock-session"))
            self.stack.enter_context(patch.object(service, "get_session", side_effect=lambda sid: {}))
            self.stack.enter_context(patch.object(
                service, "save_session", side_effect=lambda sid, session: self.sessions.update({sid: dict(session)}),
            ))
        self.stack.enter_context(patch.object(feature_access.config, "FEISHU_LOGIN_REQUIRED", False))
        self.stack.enter_context(patch.object(auth, "FEISHU_LOGIN_REQUIRED", False))
        self.stack.enter_context(patch.object(auth, "_current_login", AsyncMock(return_value=None)))
        for module in (annotate, crosstab, survey):
            self.stack.enter_context(patch.object(module, "_current_login", AsyncMock(return_value=None)))
            self.stack.enter_context(patch.object(module, "audit_log", AsyncMock()))
        self.stack.enter_context(patch.object(annotate, "require_request_llm_api_key", AsyncMock(return_value="fixture")))
        self.stack.enter_context(patch.object(annotate, "run_with_llm_api_key", self.await_upload))
        self.stack.enter_context(patch.object(
            annotate, "handle_annotate_upload", annotate_workflow.handle_annotate_upload.__wrapped__,
        ))
        self.stack.enter_context(patch.object(annotate_workflow, "annotate_sessions", {}))
        self.stack.enter_context(patch.object(
            annotate_workflow, "_translate_headers", AsyncMock(side_effect=lambda headers: (headers, "")),
        ))
        parser = crosstab_service.crosstab_parser
        self.stack.enter_context(patch.object(parser, "parse", return_value={"questions": [], "segments": []}))
        self.stack.enter_context(patch.object(parser, "render_to_markdown", return_value="统计表"))

        app = FastAPI()
        for module in (survey, crosstab, annotate):
            app.include_router(module.router)
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture.test"),
        )

    @staticmethod
    async def await_upload(operation, *_args, **_kwargs):
        return await operation

    async def test_inspection_permissions_and_no_session_creation(self):
        paths = {
            "survey": "/api/upload/inspect-sheets",
            "annotate": "/api/annotate/inspect-sheets",
        }
        with ExitStack() as checks:
            checks.enter_context(patch.object(self.feature_access.config, "FEISHU_LOGIN_REQUIRED", True))
            levels = checks.enter_context(patch.object(
                self.feature_access, "_get_user_permission_levels",
                side_effect=lambda login: login["permissions"] if login else {},
            ))
            logins = [
                checks.enter_context(patch.object(module, "_login_for_request_logging"))
                for module in self.inspection_routes
            ]
            for permissions in ({}, {"survey": "use"}, {"annotate": "use"}, {"annotate": "read"}):
                for login in logins:
                    login.return_value = {"permissions": permissions} if permissions else None
                for feature, path in paths.items():
                    with self.subTest(permissions=permissions, feature=feature):
                        allowed = permissions.get(feature) == "use"
                        result = await self.client.post(path, files={"file": ("responses.xlsx", self.content)})
                        self.assertEqual(result.status_code, 200 if allowed else 403, result.text)
                        if allowed:
                            self.assertEqual(result.json()["default_sheet"], "问卷回复")
            self.assertEqual(levels.call_count, 8)
        self.assertEqual(self.sessions, {})
        result = await self.client.post(paths["survey"], files={"file": ("invalid.xlsx", b"broken")})
        self.assertEqual(result.status_code, 400, result.text)

    async def test_all_upload_routes_read_the_submitted_sheet(self):
        excel = ("responses.xlsx", self.content)
        crosstab_files = {
            "data_file": excel,
            "survey_file": ("questions.xlsx", self.content),
            "crosstab_file": ("stats.xlsx", self.content),
        }
        for path, files, field in (
            ("/api/upload", {"file": excel}, "sheet_name"),
            ("/api/upload/crosstab", crosstab_files, "data_sheet_name"),
            ("/api/annotate/upload", {"file": excel}, "sheet_name"),
        ):
            with self.subTest(path=path):
                result = await self.client.post(path, files=files, data={field: "问卷回复"})
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["headers"], ["玩家 ID", "反馈"])
                self.assertEqual(result.json()["total_rows"], 2)
                missing = await self.client.post(path, files=files, data={field: "不存在"})
                self.assertEqual(missing.status_code, 400, missing.text)
                self.assertIn("找不到工作表：不存在", missing.json()["detail"])

    async def test_same_workbook_different_sheet_has_distinct_survey_source(self):
        files = {"file": ("responses.xlsx", self.content)}
        for name in ("问卷回复", "备用数据", "问卷回复"):
            result = await self.client.post("/api/upload", files=files, data={"sheet_name": name})
            self.assertEqual(result.status_code, 200, result.text)
            base_sha = hashlib.sha256(self.content).hexdigest()
            expected = hashlib.sha256(f"{base_sha}:{name}".encode("utf-8")).hexdigest()
            self.assertEqual(self.sessions["mock-session"]["file_sha256"], expected)

    async def test_bested_questionnaire_keeps_its_fixed_structure(self):
        imported = {
            "rows": [["固定结构"], ["回答"]],
            "questions": [],
            "questionnaire_text": "题干",
            "matched_questions": 0,
        }
        with patch.object(self.survey_service, "parse_bested_qualitative_upload", return_value=imported) as parse:
            result = await self.client.post(
                "/api/upload",
                files={"file": ("responses.xlsx", self.content), "questionnaire_file": ("questionnaire.xlsx", b"fixture")},
                data={"source_type": "bested", "sheet_name": "不存在"},
            )
        parse.assert_called_once_with(self.content, b"fixture")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["headers"], ["固定结构"])
        self.assertEqual(self.sessions["mock-session"]["file_sha256"], hashlib.sha256(self.content).hexdigest())
