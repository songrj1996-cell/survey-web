"""Synthetic player exports. Use the isolated group workflow runner."""
from io import BytesIO
from unittest import TestCase
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.core import config
from app.core.feature_permissions import permission_levels
from app.routers import group_operations as routes
from app.services import group_operations as operations


class PlayerExportTests(TestCase):
    def setUp(self):
        login = {"email": "operator@example.test", "name": "模拟运营"}
        multi = dict(
            id="0001234567890123456789", name="=1+1", active=True, groups=["g1", "wa"],
            channel="wrong-account", crewAccounts={"Discord": "@contact", "WhatsApp": "+001234567890123456"},
            ori="00123456789012345678(0001)", test="00011122233344455566",
            rank="神话", region="ID", updated=False, joined="2026-01-30", crewDates={"wa": "2026-04-30"},
            count=99, chat=76, groupChats={"g1": 0, "wa": None}, groupCounts={"g1": None, "wa": 3},
            note="仅运营可见", changes=["先前记录"], ageBand="未公开", gender="未公开",
        )
        single = dict(id="P2", name="已离群玩家", active=False, groups=["g2"],
                      channel="0009876543210123456", chat=22, count=0)
        third = dict(id="P3", name="未选玩家", active=True, groups=["g1"], chat=31, count=14,
                     crewNew={"g1": True})
        self.players = [multi, single, third]
        self.state = dict(players=self.players, cases=[{"reason": "违规记录", "descImages": ["截图"]}])
        self.enterContext(patch.object(config, "FEISHU_LOGIN_REQUIRED", True))
        self.enterContext(patch.object(operations, "_team", return_value={"version": 2, "state": self.state}))
        self.grants = self.enterContext(patch.object(
            operations, "_get_user_permission_levels", return_value=permission_levels({"perms": ["groups"]})))
        self.login = self.enterContext(patch.object(routes, "_current_login", AsyncMock(return_value=login)))
        self.audit = self.enterContext(patch.object(routes, "audit_log", AsyncMock()))
        app = FastAPI()
        app.include_router(routes.router)
        self.client = self.enterContext(TestClient(app))
        self.body = dict(workspace=operations.read(login)["workspace"], version=2,
                         player_ids=[single["id"], multi["id"]], group_ids=["g1", "g2", "wa", "hero"])

    def export(self, **changes):
        return self.client.post("/api/group-operations/players/export", json={**self.body, **changes})

    def workbook(self, **changes):
        response = self.export(**changes)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertIn("spreadsheetml.sheet", response.headers["Content-Type"])
        self.assertIn("玩家名单_", unquote(response.headers["Content-Disposition"]))
        book = load_workbook(BytesIO(response.content))
        self.addCleanup(book.close)
        return book

    def test_download_exact_selection_preserves_text_and_memberships(self):
        book = self.workbook()
        self.assertEqual(book.sheetnames, ["玩家名单", "分群明细"])
        members, details = book.worksheets
        self.assertEqual((members.max_row, details.max_row), (3, 4))
        self.assertEqual(members["A2"].value, "P2")
        self.assertEqual(members["D2"].value, "已离群")
        self.assertEqual(members["E2"].value, self.players[1]["channel"])
        self.assertEqual((members["K2"].value, members["L2"].value), (22, 0))
        self.assertEqual(members["C3"].value, "UE Discord 1.0|UE WhatsApp")
        self.assertEqual([c.value for c in members[3][10:13]], ["0|", "|3", "否"])
        p = self.players[0]
        for key, expected in (("A3", p["id"]), ("B3", "=1+1"), ("E3", "@contact"),
                              ("F3", p["crewAccounts"]["WhatsApp"]), ("G3", p["ori"]), ("H3", p["test"])):
            cell = members[key]
            self.assertEqual((cell.value, cell.data_type, cell.number_format), (expected, "s", "@"))
        self.assertEqual([c.value for c in details[1][:5]],
                         ["玩家编号", "所属群组", "近两月发言数", "名单任务数", "当前段位"])
        self.assertEqual([c.value for c in details[3][:5]], [p["id"], "UE Discord 1.0", 0, None, "神话"])
        self.assertEqual([c.value for c in details[4][:5]], [p["id"], "UE WhatsApp", None, 3, "神话"])
        self.assertEqual(details["H4"].value, "2026-04-30")
        for sheet in book:
            self.assertEqual(sheet.freeze_panes, "C2")
            self.assertEqual(sheet.auto_filter.ref, sheet.dimensions)
            for row in sheet:
                for cell in row:
                    self.assertNotEqual(cell.data_type, "f")
                    self.assertNotIn(cell.value, ("仅运营可见", "先前记录", "未公开", "违规记录", "截图", "未选玩家"))
        self.audit.assert_awaited_once()
        self.assertNotIn(p["id"], str(self.audit.await_args))
        self.assertNotIn(p["ori"], str(self.audit.await_args))

    def test_filtered_groups_and_new_members_do_not_borrow_old_or_other_group_values(self):
        p = self.players[0]
        book = self.workbook(player_ids=[p["id"]], group_ids=["wa"])
        members, details = book.worksheets
        self.assertEqual((members.max_row, details.max_row), (2, 2))
        self.assertEqual(members["C2"].value, "UE WhatsApp")
        self.assertIsNone(members["E2"].value)
        self.assertEqual(members["I2"].value, "2026-04-30")
        self.assertIsNone(members["K2"].value)
        self.assertEqual(members["L2"].value, 3)
        p.pop("groupChats")
        book = self.workbook(player_ids=["P3", p["id"]], group_ids=["g1"])
        details = book["分群明细"]
        self.assertEqual([c.value for c in details[2][2:4]], [None, None])
        self.assertEqual([c.value for c in details[3][2:4]], [None, None])

    def test_unsupported_values_are_not_silently_truncated(self):
        for nickname in ("不支持\x01", "测" * 32768):
            self.players[0]["name"] = nickname
            response = self.export()
            self.assertEqual(response.status_code, 422)
            self.assertNotIn(nickname, response.text)
        self.audit.assert_not_called()

    def test_invalid_scope_fails_whole_request_without_echoing_private_ids(self):
        for values in ({"player_ids": []}, {"group_ids": []}, {"player_ids": ["P2", "P2"]},
                       {"player_ids": ["P2", "missing"]}, {"group_ids": ["g1", "g1"]},
                       {"group_ids": ["g1"]}, {"group_ids": ["other"]}, {"version": True},
                       {"player_ids": [22]}, {"players": self.players}):
            with self.subTest(fields=values.keys()):
                response = self.export(**values)
                self.assertEqual(response.status_code, 422)
                self.assertNotIn(self.players[0]["id"], response.text)
        self.audit.assert_not_called()

    def test_requires_current_identity_version_and_group_permission(self):
        self.assertEqual(self.export(version=1).status_code, 409)
        self.login.return_value = {"email": "peer@example.test", "name": "模拟同事"}
        self.assertEqual(self.export().status_code, 403)
        self.grants.return_value = {"reward": "use"}
        self.assertEqual(self.export().status_code, 403)
        self.audit.assert_not_called()
