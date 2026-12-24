import asyncio
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime
from io import BytesIO
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, HTTPException
from openpyxl import Workbook

from test_group_tasks import SyntheticSettlementCase, LOGIN, entry, snapshot
from app.core import config, security
from app.schemas.reward_roster import RewardAnalyzeRequest, RewardSheetMapping
from app.schemas.reward_batches import RewardSelection, BatchResolution, BatchGenerate
from app.services import reward_roster as imports, reward_batches as rewards, roster_sources, auth
from app.storage import group_workflow as store


class RewardImportReviewTests(SyntheticSettlementCase):
    def upload_with_background(self, sheets, *, task='补发奖励', group='group_a'):
        workbook = Workbook()
        workbook.remove(workbook.active)
        for name, amount in sheets.items():
            sheet = workbook.create_sheet(name)
            sheet.append(['playerid', 'ori', '普通奖励'])
            sheet.append([entry()['player_id'], entry()['ori'], amount])
        output = BytesIO()
        workbook.save(output)
        uploaded = imports.create_reward_session('补发测试.xlsx', output.getvalue(), LOGIN)
        request = RewardAnalyzeRequest(
            selected_sheets=list(sheets), reward_dates=['2026-10-15'],
            mappings={name: RewardSheetMapping(player_id_col=0, account_id_col=1, normal_reward_col=2) for name in sheets},
            background={'task_name': task, 'payout_date': '2026-10-15', 'group': group},
        )
        imports.analyze_reward_session(uploaded['session_id'], request, latest_roster=True)
        return uploaded['session_id']

    def test_shared_import_reads_peer_mapping_and_rejects_a_stale_save(self):
        sid = self.upload_with_background({'Sheet1': 35})
        stale = imports.get_reward_session(sid)
        def peer_edit(record):
            record['analysis_request']['background']['task_name'] = '同事核对'
            record['revision'] += 1
        store.mutate('imports', sid, peer_edit)
        latest = imports.get_reward_session(sid)
        self.assertEqual(latest['analysis_request']['background']['task_name'], '同事核对')
        with self.assertRaises(HTTPException) as conflict:
            imports._persist_import(stale)
        self.assertEqual(conflict.exception.status_code, 409)

    def test_saved_background_is_replayed_with_fresh_roster_after_session_reopen(self):
        sid = self.upload_with_background({'Sheet1': 35})
        imports._SESSIONS.pop(sid, None)
        roster = snapshot([entry(), entry(source='group_b')])
        preview = self.preview(sid, roster)
        self.assertTrue(preview['ready'])
        self.assertEqual(rewards.choices(LOGIN)['imports'][0]['estimated_totals'], {'2026-10-15': 35})
        row = preview['selected_rows'][0]
        self.assertEqual((row['task'], row['date'], row['group'], row['identity']['source_id']),
                         ('补发奖励', '2026-10-15', 'group_a', 'group_a'))
        self.assertEqual(self.generate(preview, roster)['total_diamonds'], 35)

    def test_batch_review_keeps_two_sheet_ids_and_http_422_for_duplicate_task(self):
        sid = self.upload_with_background({'第一表': 35, '第二表': 55})
        preview = self.preview(sid)
        self.assertFalse(preview['ready'])
        conflict, = preview['conflicts']
        self.assertEqual(conflict['reasons'], ['cross_sheet_account', 'cross_sheet_same_task'])
        self.assertEqual({row['import_sheet'] for row in conflict['rows']}, {'第一表', '第二表'})
        ids = [row['row_id'] for row in conflict['rows']]

        async def resolve_both():
            from app.routers import reward_batches
            app = FastAPI()
            app.include_router(reward_batches.router)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                with patch.object(reward_batches, '_current_login', AsyncMock(return_value=LOGIN)):
                    return await client.put('/api/reward-batches/previews/'+preview['id'], json={
                        'expected_revision': 1, 'selections': {conflict['conflict_id']: ids}, 'identity_choices': {},
                    })
        response = asyncio.run(resolve_both())
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(rewards.get_preview(preview['id'], LOGIN)['revision'], 1)
        resolved = rewards.resolve_preview(preview['id'], BatchResolution(
            expected_revision=1, selections={conflict['conflict_id']: [ids[0]]},
        ), LOGIN)
        self.assertTrue(resolved['ready'])
        self.assertEqual(self.generate(resolved)['total_diamonds'], 35)

    def test_same_sheet_title_in_different_files_still_needs_explicit_review(self):
        ids = [self.upload_with_background({'Sheet1': 35}, task='任务甲'),
               self.upload_with_background({'Sheet1': 55}, task='任务乙')]
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=snapshot())):
            preview = asyncio.run(rewards.create_preview(RewardSelection(dates=['2026-10-15'], imported_session_ids=ids), LOGIN))
        conflict, = preview['conflicts']
        self.assertEqual(conflict['reasons'], ['cross_sheet_account'])
        self.assertFalse(preview['ready'])
        resolved = rewards.resolve_preview(preview['id'], BatchResolution(expected_revision=1, selections={
            conflict['conflict_id']: [row['row_id'] for row in conflict['rows']],
        }), LOGIN)
        self.assertTrue(resolved['ready'])
        self.assertEqual(resolved['result']['total_diamonds'], 90)
        self.assertEqual(resolved['excluded_rows'], [])

    def test_copy_of_import_has_distinct_choice_but_cannot_pay_same_source_twice(self):
        first = self.upload_with_background({'Sheet1': 35}, task='任务甲')
        original = imports.get_reward_session(first)
        second = imports.create_reward_session('同表副本.xlsx', original['content'], LOGIN)['session_id']
        request = deepcopy(original['analysis_request'])
        request['background']['task_name'] = '任务乙'
        imports.analyze_reward_session(second, RewardAnalyzeRequest(**request), latest_roster=True)
        selection = RewardSelection(dates=['2026-10-15'], imported_session_ids=[first, second])
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=snapshot())):
            preview = asyncio.run(rewards.create_preview(selection, LOGIN))
        conflict, = preview['conflicts']
        row_ids = [row['row_id'] for row in conflict['rows']]
        self.assertEqual(len(set(row_ids)), 2)
        with self.assertRaises(HTTPException) as caught:
            rewards.resolve_preview(preview['id'], BatchResolution(expected_revision=1, selections={
                conflict['conflict_id']: row_ids,
            }), LOGIN)
        self.assertEqual(caught.exception.status_code, 422)
        resolved = rewards.resolve_preview(preview['id'], BatchResolution(expected_revision=1, selections={
            conflict['conflict_id']: row_ids[:1],
        }), LOGIN)
        self.assertTrue(resolved['ready'])
        self.assertEqual(resolved['result']['total_diamonds'], 35)
        self.assertEqual(resolved['excluded_rows'][0]['exclusion_reason'], '冲突核对后未选为保留来源')

    def test_explicit_unknown_group_blocks_instead_of_falling_back_to_other_groups(self):
        sid = self.upload_with_background({'Sheet1': 35}, group='不存在的群')
        preview = self.preview(sid)
        self.assertFalse(preview['ready'])
        issue, = preview['identity_issues']
        self.assertIn('未唯一匹配', issue['message'])
        self.assertFalse(issue['can_choose'])

    def test_preview_does_not_rewrite_checked_import_dates(self):
        sid, request = self.upload()
        before = deepcopy(store.read('imports', sid))
        preview = imports.analyze_reward_session(sid, request, latest_roster=True, preview_only=True)
        self.assertEqual(len(preview['eligible_rows']), 2)
        self.assertEqual(store.read('imports', sid), before)
        self.assertEqual(imports.get_reward_session(sid)['analysis_request'], before['analysis_request'])

    def test_only_successfully_checked_imports_are_choices_and_sources(self):
        sid, _ = self.upload()
        self.assertEqual([item['id'] for item in rewards.choices(LOGIN)['imports']], [sid])
        saved = deepcopy(store.read('imports', sid))
        for analysis in (None, {**saved['analysis'], 'invalid_rows': [{'reason': '金额错误'}]}):
            store.mutate('imports', sid, lambda item: item.update(analysis=analysis))
            imports._SESSIONS.pop(sid, None)
            self.assertEqual(rewards.choices(LOGIN)['imports'], [])
            with self.assertRaises(HTTPException) as blocked:
                self.preview(sid)
            self.assertIn('未通过检查', str(blocked.exception.detail))

    def upload(self, with_status=False, old_status='群内人员', old_account=None):
        wb = Workbook(); ws = wb.active; ws.title = '任务完成记录'
        ws.append(['奖励发放日期', '任务', 'playerid', 'ori', '普通奖励'] + (['当前状态'] if with_status else []))
        for task in ('任务甲', '任务乙'):
            ws.append(['2026-10-15', task, entry()['player_id'], old_account or entry()['ori'], 50] + ([old_status] if with_status else []))
        output = BytesIO(); wb.save(output); wb.close()
        uploaded = imports.create_reward_session('奖励测试.xlsx', output.getvalue(), LOGIN)
        sid = uploaded['session_id']
        mapping = RewardSheetMapping(date_col=0, task_col=1, player_id_col=2, account_id_col=3, normal_reward_col=4,
                                     status_col=5 if with_status else None)
        request = RewardAnalyzeRequest(selected_sheets=['任务完成记录'], reward_dates=['2026-10-15'], mappings={'任务完成记录': mapping})
        imports.analyze_reward_session(sid, request, latest_roster=True)
        return sid, request

    def preview(self, sid, roster=None):
        roster = roster or snapshot()
        for source in roster['sources']:
            if not store.read('sources', source['id']):
                store.create('sources', source['id'], {**source, 'enabled': True})
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=roster)):
            return asyncio.run(rewards.create_preview(RewardSelection(dates=['2026-10-15'], imported_session_ids=[sid]), LOGIN))

    def generate(self, preview, roster=None):
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=roster or snapshot())):
            return asyncio.run(rewards.generate_batch(preview['id'], BatchGenerate(expected_revision=preview['revision'], idempotency_key='import-review-key-1234'), LOGIN))

    def test_no_status_column_uses_live_roster_without_false_changes(self):
        sid, request = self.upload()
        preview = self.preview(sid)
        self.assertTrue(preview['ready'])
        self.assertEqual(preview['roster_changes'], [])
        self.assertEqual(preview['result']['total_diamonds'], 100)
        self.assertEqual(self.generate(preview)['txt_preview'], '6389\t818043063\t301-100\r\n')
        with self.assertRaises(HTTPException):
            imports.analyze_reward_session(sid, request)  # Legacy standalone path must not bypass status.

    def test_retired_candidate_does_not_block_two_tasks(self):
        sid, _ = self.upload()
        retired = entry(source='group_b', eligible=False)
        retired['identity_error'] = '退群旧账号已清空'
        roster = snapshot([entry(), retired])
        preview = self.preview(sid, roster)
        self.assertTrue(preview['ready'])
        self.assertEqual(preview['identity_issues'], [])
        self.assertEqual({r['identity']['key'] for r in preview['selected_rows']}, {entry()['key']})
        resolved = rewards.resolve_preview(preview['id'], BatchResolution(expected_revision=1), LOGIN)
        self.assertTrue(rewards.get_preview(resolved['id'], LOGIN)['ready'])
        self.assertEqual(self.generate(resolved, roster)['total_diamonds'], 100)

    def test_all_retired_excluded_and_unknown_still_blocked(self):
        sid, _ = self.upload()
        preview = self.preview(sid, snapshot([entry(eligible=False), entry(source='group_b', eligible=False)]))
        self.assertEqual(len(preview['excluded_rows']), 2)
        self.assertEqual(preview['identity_issues'], [])
        self.assertEqual(preview['result']['total_diamonds'], 0)
        unknown = entry(source='group_b'); unknown.update(eligible=None, status='待核实', status_error='未知状态')
        blocked = self.preview(sid, snapshot([entry(), unknown]))
        self.assertFalse(blocked['ready'])
        self.assertEqual(len(blocked['identity_issues']), 2)

    def test_multiple_active_choices_persist_and_duplicate_reward_stays_blocked(self):
        sid, request = self.upload()
        original = imports.get_reward_session(sid)['content']
        roster = snapshot([entry(), entry(source='group_b')])
        preview = self.preview(sid, roster)
        self.assertEqual(len(preview['identity_issues']), 2)
        choices = {row['row_id']: entry()['key'] for row in preview['identity_issues']}
        resolved = rewards.resolve_preview(preview['id'], BatchResolution(expected_revision=1, identity_choices=choices), LOGIN)
        self.assertTrue(resolved['ready'])
        self.assertEqual(rewards.get_preview(preview['id'], LOGIN)['identity_choices'], choices)
        self.generate(resolved, roster)
        # Reuse the exact file. Rebuilding the ZIP can change its timestamps and source claim.
        duplicate = imports.create_reward_session('奖励测试.xlsx', original, LOGIN)['session_id']
        imports.analyze_reward_session(duplicate, request, latest_roster=True)
        with self.assertRaises(HTTPException): self.preview(duplicate, roster)

    def test_differences_use_real_excel_values_and_location(self):
        sid, _ = self.upload(True, '已退群', '99999(1001)')
        changes = self.preview(sid)['roster_changes']
        self.assertEqual(len(changes), 2)
        self.assertEqual(changes[0]['before'], {'ori': '99999(1001)', 'status': '已退群'})
        self.assertEqual(changes[0]['fields'], ['account', 'status'])
        self.assertEqual((changes[0]['filename'], changes[0]['sheet'], changes[0]['row_number']), ('奖励测试.xlsx', '任务完成记录', 2))
        same, _ = self.upload(True, '群内成员')
        self.assertEqual(self.preview(same)['roster_changes'], [])

    def test_upload_time_is_wall_clock_and_legacy_time_is_not_invented(self):
        sid, _ = self.upload()
        created = store.read('imports', sid)['created_at']
        self.assertIsNotNone(datetime.fromisoformat(created).tzinfo)
        store.mutate('imports', sid, lambda r: r.update(created_at=123.4))
        self.assertEqual(rewards.choices(LOGIN)['imports'][0]['created_at'], 123.4)

    def test_delete_rejects_stale_preview_and_cannot_be_undone_by_cache(self):
        sid, _ = self.upload(); preview = self.preview(sid)
        cached = deepcopy(imports.get_reward_session(sid))
        original_blob = store.read_blob(sid)
        imports.delete_import(sid, LOGIN)
        self.assertEqual(rewards.choices(LOGIN)['imports'], [])
        with self.assertRaises(HTTPException): imports.get_reward_session(sid)
        with self.assertRaises(HTTPException): imports._persist_import(cached)
        with self.assertRaises(HTTPException) as caught: self.generate(preview)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(store.read_blob(sid), original_blob)

    def test_delete_after_generation_keeps_frozen_batch_and_claims(self):
        sid, _ = self.upload(); preview = self.preview(sid); batch = self.generate(preview)
        ledger = deepcopy(rewards._ledger())
        imports.delete_import(sid, LOGIN)
        self.assertEqual(rewards._ledger(), ledger)
        self.assertEqual(rewards.get_batch(batch['id'], LOGIN)['txt_preview'], batch['txt_preview'])

    def test_delete_http_owner_admin_and_other_permissions(self):
        from app.routers import reward_batches as routes
        sid, _ = self.upload()
        app = FastAPI(); app.include_router(routes.router)
        async def request(login, method='DELETE'):
            with patch.object(routes, '_current_login', AsyncMock(return_value=login)):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://isolated.test') as client:
                    return await client.request(method, '/api/reward-batches/imports/' + sid)
        admin = {'email': 'admin@example.test', 'name': '管理员'}
        other = {'email': 'other@example.test', 'name': '其他成员'}
        with ExitStack() as stack:
            for module in (config, security, auth): stack.enter_context(patch.object(module, 'FEISHU_LOGIN_REQUIRED', True))
            stack.enter_context(patch.object(security, 'FEISHU_ADMIN_EMAILS', {admin['email']}))
            stack.enter_context(patch.object(security, 'FEISHU_ALLOWED_EMAILS', set()))
            stack.enter_context(patch.object(auth, '_load_whitelist', return_value=[{'email': p['email'], 'enabled': True, 'perms_v': 4, 'perms': {'reward': 'use'}} for p in (LOGIN, other)]))
            self.assertEqual(asyncio.run(request(other)).status_code, 404)
            self.assertFalse(store.read('imports', sid).get('deleted_at'))
            self.assertEqual(rewards.choices(other)['imports'], [])
            self.assertTrue(rewards.choices(admin)['imports'][0]['can_delete'])
            self.assertTrue(rewards.choices(admin)['imports'][0]['selectable'])
            self.assertEqual(asyncio.run(request(admin)).status_code, 200)
            sid, _ = self.upload()
            with patch.object(auth, '_load_whitelist', return_value=[{'email': LOGIN['email'], 'enabled': True, 'perms_v': 4, 'perms': {'reward': 'read'}}]):
                self.assertEqual(asyncio.run(request(LOGIN)).status_code, 403)
                self.assertFalse(rewards.choices(LOGIN)['imports'][0]['can_delete'])
            self.assertEqual(asyncio.run(request(LOGIN)).status_code, 200)

    def test_platform_membership_is_authoritative_even_if_old_mappings_disagree(self):
        from test_group_operations import person
        store.create("sources", "archived", {"enabled": True, "eligible_statuses": ["已离群"],
                                            "ineligible_statuses": ["在群"]})
        players = [person(), dict(person(), id="P2", active=False)]
        store.mutate("operations", "team", lambda doc: doc["state"].update(players=players))
        snapshot = asyncio.run(roster_sources.read_roster_snapshot(LOGIN))
        self.assertEqual({(e["player_id"], e["status"], e["eligible"]) for e in snapshot["entries"]},
                         {("P1", "在群", True), ("P2", "已离群", False)})
