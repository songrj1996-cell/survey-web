import asyncio
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from test_group_tasks import WorkflowCase, LOGIN
from test_group_operations import person
from app.core import config
from app.integrations import feishu_sheets as sheets
from app.routers import roster_sources as routes
from app.schemas.roster_sources import RosterSourceInput
from app.schemas.group_operations import OperationsUpdate
from app.services import group_operations as ops
from app.services import roster_sources as sources
from app.storage import group_workflow as store


class FeishuSheetsTests(WorkflowCase):
    def test_old_formula_entry_cannot_read_saved_source_or_look_up_a_player(self):
        with patch.object(store, "read", side_effect=AssertionError("unexpected configuration read")), \
             patch.object(sheets, "read_sheet", side_effect=AssertionError("unexpected external read")):
            for identifier in ("group_a", "ops-g1"):
                with self.assertRaises(HTTPException) as caught:
                    asyncio.run(sources.validate_formula_reference(identifier, LOGIN))
                self.assertEqual(caught.exception.status_code, 410)
                self.assertIn("玩家管理", caught.exception.detail)

    def test_urls_are_parsed_not_fetched_and_private_hosts_rejected(self):
        self.assertEqual(sheets.parse_reference("https://tenant.feishu.cn/wiki/abcdefghij123456?sheet=sheet_a"),("wiki","abcdefghij123456"))
        for value in ("http://127.0.0.1/sheets/abcdefghij123456","https://feishu.cn.evil.test/sheets/abcdefghij123456","https://user@tenant.feishu.cn/sheets/abcdefghij123456"):
            with self.assertRaises(sheets.SheetsError):sheets.parse_reference(value)

    def test_full_ranges_include_filtered_and_hidden_rows(self):
        calls=[]
        metadata=[{"sheet_id":"sheet_a","title":"名单","hidden":True,"grid_properties":{"row_count":5,"column_count":3}}]
        async def get(path,token,params=None):
            calls.append((path,params))
            if path.endswith("/sheets/query"):return {"sheets":metadata}
            return {"revision":7,"valueRange":{"values":[]}}
        with patch.object(sheets,"_get",get),patch.object(config,"FEISHU_SHEETS_RANGE_ROWS",2):
            result=asyncio.run(sheets.read_sheet("abcdefghij123456","sheet_a","fake-token",max_column=2))
        ranges=[path for path,_ in calls if "/values/" in path]
        self.assertEqual(len(ranges),4)  # Three data segments plus a final revision probe.
        self.assertTrue(any("A5%3AC5" in path for path in ranges))
        self.assertEqual(len(result["values"]),5)
        self.assertFalse(any("filter" in path for path,_ in calls))

    def test_mid_read_layout_change_fails_closed(self):
        a={"sheet_id":"sheet_a","title":"名单","grid_properties":{"row_count":3,"column_count":3}}
        b={**a,"title":"已改名"}
        with patch.object(sheets,"list_sheets",AsyncMock(side_effect=[[a],[b]])),patch.object(sheets,"read_range",AsyncMock(return_value=[[],[],[]])):
            with self.assertRaises(sheets.SheetsError):asyncio.run(sheets.read_sheet("abcdefghij123456","sheet_a","fake",max_column=2))

    def test_old_roster_routes_do_not_read_or_mutate_configuration(self):
        app = FastAPI()
        app.include_router(routes.router)
        payload = RosterSourceInput(name="测试群", spreadsheet_url="abcdefghij123456", sheet_id="sheet_a",
                                    player_col=0, ori_col=1, status_col=2).model_dump()
        archived = {**payload, "id": "group_a", "revision": 1}
        store.create("sources", archived["id"], archived)
        base = "/api/roster-sources"
        with patch.object(routes, "_current_login", AsyncMock(return_value=LOGIN)), \
             patch.object(store, "read", side_effect=AssertionError("unexpected read")), \
             patch.object(store, "list_records", side_effect=AssertionError("unexpected list")), \
             patch.object(sheets, "_get", side_effect=AssertionError("unexpected external read")), \
             TestClient(app) as client:
            for response in (client.get(base),
                             client.post(base + "/inspect", json={"spreadsheet_url": payload["spreadsheet_url"]}),
                             client.post(base, json=payload),
                             client.put(base + "/group_a", json={**payload, "enabled": False, "expected_revision": 1})):
                self.assertEqual(response.status_code, 410, response.text)
                self.assertIn("玩家管理", response.json()["detail"])
                self.assertNotIn(payload["spreadsheet_url"], response.text)
        self.assertEqual(store.list_records("sources"), [archived])

    def test_legacy_selection_with_no_players_cannot_produce_partial_snapshot(self):
        store.mutate("operations", ops.SHARED_ID, lambda doc: doc["state"].update(usePlatformRoster=False))
        for identifier in ("group_a", "group_b"):
            store.create("sources", identifier, {"id": identifier, "revision": 1, "enabled": True})
        with patch.object(sheets, "_get", side_effect=AssertionError("unexpected external read")):
            with self.assertRaises(HTTPException) as caught:
                asyncio.run(sources.read_roster_snapshot(LOGIN))
            self.assertEqual(caught.exception.status_code, 409)
            self.assertIn("玩家管理", caught.exception.detail)
            self.assertEqual(store.list_records("snapshots"), [])

    def test_same_layout_but_changed_values_rejects_mixed_revision(self):
        metadata=[{'sheet_id':'sheet_a','title':'名单','grid_properties':{'row_count':3,'column_count':3}}]
        with patch.object(sheets,'list_sheets',AsyncMock(return_value=metadata)),patch.object(sheets,'read_range',AsyncMock(side_effect=[sheets.RangeValues([[],[]],1),sheets.RangeValues([[]],2)])),patch.object(config,'FEISHU_SHEETS_RANGE_ROWS',2):
            with self.assertRaises(sheets.SheetsError):asyncio.run(sheets.read_sheet('abcdefghij123456','sheet_a','fake',max_column=2))

    def test_numeric_long_id_is_rejected_and_text_keeps_leading_zero(self):
        def save(identifier):
            ops.update(LOGIN, OperationsUpdate(workspace=ops.read(LOGIN, True)["workspace"], version=0,
                                               change_id="identity_check", changes={"players": [
                                                   dict(person(), id=identifier)]}))

        with self.assertRaises(HTTPException) as caught:
            save(1234567890123456789)
        self.assertEqual(caught.exception.status_code, 422)
        save("001234567890123456789")
        snapshot = asyncio.run(sources.read_roster_snapshot(LOGIN))
        self.assertEqual({e["player_id"] for e in snapshot["entries"]}, {"001234567890123456789"})
        self.assertTrue(all(not e["identity_error"] for e in snapshot["entries"]))

    def test_retired_source_endpoints_still_enforce_grants(self):
        with patch.object(sources, "require_permission", side_effect=HTTPException(403, "无权访问")):
            with self.assertRaises(HTTPException) as caught:
                sources.list_sources(LOGIN)
            self.assertEqual(caught.exception.status_code, 403)
            with self.assertRaises(HTTPException) as caught:
                asyncio.run(sources.save_source(None, LOGIN))
            self.assertEqual(caught.exception.status_code, 403)
