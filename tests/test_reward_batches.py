import asyncio
from copy import deepcopy
from unittest.mock import patch, AsyncMock

from fastapi import HTTPException

from test_group_tasks import WorkflowCase, LOGIN, snapshot, entry
from app.schemas.group_tasks import QualityOverride, TaskRules
from app.schemas.reward_batches import RewardSelection, BatchGenerate, BatchResolution, OtherRewardCreate, OtherRewardBulkCreate, BatchAction
from app.services import group_tasks as tasks, reward_batches as rewards
from app.storage import group_workflow as store


class RewardBatchTests(WorkflowCase):
    def test_conflict_scopes_differentiate_same_group_tasks_and_cross_group_accounts(self):
        rows = [
            {'row_id':'a','sheet':'同名群','source_kind':'task','identity':entry(),'account':'10001(2001)',
             'date':'2026-10-15','task':'任务甲','player_id':'p1','row_number':1},
            {'row_id':'b','sheet':'同名群','source_kind':'task','identity':entry(),'account':'10001(2001)',
             'date':'2026-10-15','task':'任务乙','player_id':'p1','row_number':2},
        ]
        self.assertEqual(rewards._build_conflicts(rows), ([], set()))
        rows[1]['identity'] = entry(source='group_b')
        conflicts, marked = rewards._build_conflicts(rows)
        self.assertEqual(conflicts[0]['reasons'], ['cross_sheet_account'])
        self.assertEqual(marked, {'a', 'b'})
        rows[1]['task'] = '任务甲'
        self.assertEqual(rewards._build_conflicts(rows)[0][0]['reasons'], ['cross_sheet_account', 'cross_sheet_same_task'])
        rows[1]['identity'] = entry()
        self.assertEqual(rewards._build_conflicts(rows)[0][0]['reasons'], ['same_sheet_duplicate'])

    def test_unknown_status_and_invalid_account_do_not_offer_identity_override(self):
        task, _, selection = self.prepare()
        unknown = entry(source='group_b')
        unknown.update(eligible=None, status='待核实', status_error='未知状态')
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=snapshot([entry(), unknown]))):
            preview = asyncio.run(rewards.create_preview(selection, LOGIN))
        self.assertFalse(preview['ready'])
        self.assertEqual(preview['identity_issues'][0]['message'], '未知状态')
        self.assertFalse(preview['identity_issues'][0]['can_choose'])
        malformed = entry(ori='broken')
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=snapshot([malformed]))):
            preview = asyncio.run(rewards.create_preview(selection, LOGIN))
        self.assertFalse(preview['ready'])
        self.assertIn('MLBBaccountid', preview['identity_issues'][0]['message'])

    def test_fresh_roster_hidden_formatting_still_generates_correct_txt(self):
        task, _, selection = self.prepare()
        raw_id = '\u202a' + entry()['player_id'] + '\u202c'
        fresh = snapshot([entry(player=raw_id)])
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=fresh)):
            preview = asyncio.run(rewards.create_preview(selection, LOGIN))
        self.assertTrue(preview['ready'])
        self.assertFalse(preview['identity_issues'])
        batch = self.generate(preview, roster=fresh)
        self.assertEqual(batch['txt_preview'], '6389\t818043063\t301-500\r\n')
        self.assertEqual(batch['total_diamonds'], 500)

    def test_settlement_does_not_fuzzy_match_or_choose_hidden_id_collisions(self):
        row = {'row_id': 'synthetic', 'player_id': '83866270215', 'task': '合成任务', 'sheet': ''}
        _, _, issues, _ = rewards._reconcile([row], snapshot([entry(player='83866370215')]), {})
        self.assertEqual(len(issues), 1)
        row['player_id'] = entry()['player_id']
        _, _, issues, _ = rewards._reconcile([row], snapshot([entry(), entry(player='\u202a' + row['player_id'] + '\u202c', source='group_b')]), {})
        self.assertEqual(len(issues[0]['candidates']), 2)

    def test_fresh_roster_uses_exact_match_within_selected_source_before_numeric_fallback(self):
        exact = entry(player='0123', eligible=False)
        alternative = entry(player='123', source='group_b', ori='1234567(2345)')
        previous = entry(player='0123', source='group_b')
        row = {'row_id': 'synthetic', 'player_id': '0123', 'task': '合成任务', 'sheet': '',
               'source_kind': 'other', 'date': '2026-10-14', 'row_number': 1,
               'total_reward': 100, 'previous_identity': previous}
        fresh = snapshot([alternative, exact])
        eligible, excluded, issues, _ = rewards._reconcile([row], fresh, {})
        self.assertFalse(eligible or issues)
        self.assertEqual(excluded[0]['matching_identities'], [exact])

        row['source_id'] = 'group_b'
        original = deepcopy(row)
        eligible, excluded, issues, changes = rewards._reconcile([row], fresh, {})
        self.assertFalse(excluded or issues)
        self.assertEqual(eligible[0]['identity'], alternative)
        self.assertEqual(eligible[0]['player_id'], '0123')
        self.assertEqual(eligible[0]['previous_identity'], previous)
        self.assertEqual(changes[0]['fields'], ['account'])
        self.assertEqual(row, original)

    def test_unmatched_player_exclusion_persists_into_txt_and_stales_on_restore(self):
        from app.schemas.group_tasks import FeedbackCorrection
        task = self.make_task(labels=('优秀反馈', '有效反馈'))
        other = entry('008123456789', '1234567(2345)', 'group_b')
        def seed(current):
            current['feedback'][1]['cells'][0] = other['player_id']
            current['roster_snapshot'] = snapshot([other])
        store.mutate('tasks', task['id'], seed)
        task = tasks.correct_feedback(task['id'], task['feedback'][0]['id'], FeedbackCorrection(
            expected_version=task['version'], reward_excluded=True), LOGIN)
        store.create('sources', 'group_b', {'id': 'group_b', 'revision': 1, 'enabled': True})
        fresh = snapshot([other])
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=fresh)):
            preview = asyncio.run(rewards.create_preview(RewardSelection(dates=['2026-10-14'],
                task_versions={task['id']: task['version']}), LOGIN))
        self.assertTrue(preview['ready'])
        self.assertFalse(preview['identity_issues'])
        self.assertEqual(preview['result']['total_diamonds'], 100)
        self.assertEqual(preview['excluded_rows'][0]['player_id'], entry()['player_id'])
        batch = self.generate(preview, roster=fresh)
        self.assertEqual(batch['txt_preview'], '2345\t1234567\t301-100\r\n')
        self.assertEqual(len(batch['excluded_rows']), 1)
        restore = FeedbackCorrection(expected_version=task['version'], reward_excluded=False)
        with self.assertRaises(HTTPException) as error:
            tasks.correct_feedback(task['id'], task['feedback'][0]['id'], restore, LOGIN)
        self.assertEqual(error.exception.detail['code'], 'quality_edit_locked')
        rewards.void_batch(batch['id'], self.action(), LOGIN)
        restored = tasks.correct_feedback(task['id'], task['feedback'][0]['id'], restore, LOGIN)
        self.assertFalse(restored['feedback'][0]['reward_excluded'])
        with self.assertRaises(HTTPException):
            self.generate(preview, key='different-key-after-restore', roster=fresh)
        self.assertEqual(rewards.get_batch(batch['id'], LOGIN)['txt_preview'], batch['txt_preview'])

    def test_manual_exclusion_survives_new_membership_and_omits_final_txt(self):
        from app.schemas.group_tasks import FeedbackCorrection
        task = self.make_task(labels=('优秀反馈', '有效反馈'))
        other = entry('008123456789', '1234567(2345)', 'group_c')
        def seed(current):
            current['feedback'][1]['cells'][0] = other['player_id']
            current['roster_snapshot'] = snapshot([entry(eligible=False), entry(source='group_b', eligible=False), other])
            tasks._refresh_checks(current)
        store.mutate('tasks', task['id'], seed)
        task = tasks.correct_feedback(task['id'], task['feedback'][0]['id'], FeedbackCorrection(
            expected_version=task['version'], reward_excluded=True), LOGIN)
        for source in ('group_a', 'group_b', 'group_c'):
            store.create('sources', source, {'id': source, 'revision': 1, 'enabled': True})
        fresh = snapshot([entry(), entry(source='group_b'), other])
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=fresh)):
            preview = asyncio.run(rewards.create_preview(RewardSelection(dates=['2026-10-14'],
                task_versions={task['id']: task['version']}), LOGIN))
        self.assertTrue(preview['ready'])
        self.assertFalse(preview['identity_issues'])
        self.assertEqual(preview['result']['total_diamonds'], 100)
        self.assertEqual(preview['excluded_rows'][0]['player_id'], entry()['player_id'])
        self.assertIn('手动排除', preview['excluded_rows'][0]['exclusion_reason'])
        batch = self.generate(preview, roster=fresh)
        self.assertEqual(batch['txt_preview'], '2345\t1234567\t301-100\r\n')
        self.assertEqual(len(batch['excluded_rows']), 1)
        self.assertNotIn('818043063', batch['txt_preview'])

    def test_exclusion_is_scoped_to_one_task_and_restore_invalidates_preview(self):
        from app.schemas.group_tasks import FeedbackCorrection
        first = self.make_task(labels=('有效反馈',))
        second = self.make_task(labels=('有效反馈',))
        store.mutate('tasks', first['id'], lambda current: current.update(roster_snapshot=snapshot([entry(eligible=False)])))
        first = tasks.correct_feedback(first['id'], first['feedback'][0]['id'], FeedbackCorrection(
            expected_version=first['version'], reward_excluded=True), LOGIN)
        store.create('sources', 'group_a', {'id': 'group_a', 'revision': 1, 'enabled': True})
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=snapshot())):
            preview = asyncio.run(rewards.create_preview(RewardSelection(dates=['2026-10-14'],
                task_versions={first['id']: first['version'], second['id']: second['version']}), LOGIN))
        self.assertTrue(preview['ready'])
        self.assertEqual(preview['result']['total_diamonds'], 100)
        self.assertEqual(len(preview['excluded_rows']), 1)
        tasks.correct_feedback(first['id'], first['feedback'][0]['id'], FeedbackCorrection(
            expected_version=first['version'], reward_excluded=False), LOGIN)
        with self.assertRaises(HTTPException):
            self.generate(preview)
        self.assertFalse(rewards._ledger()['batches'])

    def test_multiple_completed_tasks_settle_together_without_task_roster_confirmation(self):
        first=self.make_task();second=self.make_task(labels=('有效反馈',))
        tasks.update_rules(second['id'],second['version'],__import__('app.schemas.group_tasks',fromlist=['TaskRules']).TaskRules(**{**second['rules'],'name':'第二项任务'}),LOGIN)
        for item in (first,second):
            store.mutate('tasks',item['id'],lambda t:t.update(roster_snapshot=None,confirmed_version=None))
        selected={item['id']:store.read('tasks',item['id'])['version'] for item in (first,second)}
        self.assertTrue(all(item['selectable'] for item in rewards.choices(LOGIN)['tasks']))
        store.create('sources','group_a',{'id':'group_a','revision':1,'enabled':True})
        with patch.object(rewards,'read_roster_snapshot',AsyncMock(return_value=snapshot())) as read:
            preview=asyncio.run(rewards.create_preview(RewardSelection(dates=['2026-10-14'],task_versions=selected),LOGIN))
            self.assertEqual(read.await_count,1)
        self.assertTrue(preview['ready']);self.assertEqual(preview['result']['total_diamonds'],600)
        self.assertEqual(preview['result']['unique_accounts'],1)
        self.assertEqual(self.generate(preview)['total_diamonds'],600)

    def test_two_tasks_with_and_without_leading_zero_export_one_account_with_both_sources(self):
        padded_id, plain_id = '087881982316', '87881982316'
        first = self.make_task(labels=('优秀反馈',))
        second = self.make_task(labels=('有效反馈',))
        tasks.update_rules(second['id'], second['version'], TaskRules(**{**second['rules'], 'name': '第二项任务'}), LOGIN)

        def seed(current, player_id):
            current['feedback'][0]['cells'][0] = player_id
            current.update(roster_snapshot=None, confirmed_version=None)
            tasks._refresh_checks(current)

        selected = {}
        for task, player_id in ((first, padded_id), (second, plain_id)):
            store.mutate('tasks', task['id'], lambda current: seed(current, player_id))
            selected[task['id']] = store.read('tasks', task['id'])['version']
        store.create('sources', 'group_a', {'id': 'group_a', 'revision': 1, 'enabled': True})
        roster_identity = entry(player=plain_id)
        fresh = snapshot([roster_identity])
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=fresh)):
            preview = asyncio.run(rewards.create_preview(RewardSelection(dates=['2026-10-14'], task_versions=selected), LOGIN))

        self.assertTrue(preview['ready'])
        self.assertEqual(preview['result']['unique_accounts'], 1)
        self.assertEqual(preview['result']['total_diamonds'], 300)
        self.assertEqual({row['player_id'] for row in preview['source_rows']}, {padded_id, plain_id})
        self.assertEqual({row['task_id'] for row in preview['source_rows']}, set(selected))
        self.assertTrue(all(row['identity'] == roster_identity for row in preview['selected_rows']))
        batch = self.generate(preview, roster=fresh)
        self.assertEqual(batch['source_rows'], preview['source_rows'])
        self.assertEqual(batch['accounts'][0]['account'], roster_identity['ori'])
        self.assertEqual(batch['accounts'][0]['player_ids'], [padded_id, plain_id])
        self.assertEqual(batch['txt_preview'], '6389\t818043063\t301-300\r\n')

    def test_deleted_task_blocks_old_preview_but_keeps_historical_batch_and_claims(self):
        task,preview,_=self.prepare()
        tasks.delete_task(task['id'],task['version'],LOGIN)
        self.assertEqual(rewards.choices(LOGIN)['tasks'],[])
        with self.assertRaises(HTTPException):self.generate(preview)
        other,preview,_=self.prepare();batch=self.generate(preview,'history-preservation')
        tasks.delete_task(other['id'],other['version'],LOGIN)
        self.assertEqual(rewards.get_batch(batch['id'],LOGIN)['total_diamonds'],500)
        self.assertEqual(rewards.download_batch(batch['id'],LOGIN)[0],batch['txt_preview'].encode())
        self.assertIn('task:'+other['id'],rewards._ledger()['claims'])

    def test_note_group_never_limits_final_roster_identity(self):
        task=self.make_task(labels=('有效反馈',))
        store.create('sources','notes',{'id':'notes','name':'归属备注','enabled':True})
        from app.schemas.group_tasks import TaskSettingsUpdate
        task=tasks.update_settings(task['id'],TaskSettingsUpdate(expected_version=task['version'],name=task['rules']['name'],payout_date='2026-10-14',base_reward=100,excellent_reward=100,group_source_id='notes'),LOGIN)
        with patch.object(rewards,'read_roster_snapshot',AsyncMock(return_value=snapshot())):
            preview=asyncio.run(rewards.create_preview(RewardSelection(dates=['2026-10-14'],task_versions={task['id']:task['version']}),LOGIN))
        self.assertTrue(preview['ready'])
        self.assertEqual(preview['selected_rows'][0]['identity']['source_id'],'group_a')

    def prepare(self):
        task=self.make_task();task=tasks.confirm_task(task["id"],task["version"],LOGIN)
        if not store.read("sources","group_a"):
            store.create("sources","group_a",{"id":"group_a","name":"实际名单群","revision":1,"enabled":True})
        selection=RewardSelection(dates=["2026-10-14"],task_versions={task["id"]:task["version"]})
        with patch.object(rewards,"read_roster_snapshot",AsyncMock(return_value=snapshot())):
            preview=asyncio.run(rewards.create_preview(selection,LOGIN))
        return task,preview,selection

    def generate(self,preview,key="idempotent-test-key-0001",roster=None):
        with patch.object(rewards,"read_roster_snapshot",AsyncMock(return_value=roster or snapshot())):
            return asyncio.run(rewards.generate_batch(preview["id"],BatchGenerate(expected_revision=preview["revision"],idempotency_key=key),LOGIN))

    def test_immutable_500_txt_idempotency_and_claims(self):
        task,preview,selection=self.prepare();batch=self.generate(preview)
        self.assertEqual(batch["txt_preview"],"6389\t818043063\t301-500\r\n")
        self.assertEqual(batch["total_diamonds"],500)
        with patch.object(rewards,"read_roster_snapshot",AsyncMock(side_effect=RuntimeError("network must not be called for replay"))):
            replay=asyncio.run(rewards.generate_batch(preview["id"],BatchGenerate(expected_revision=preview["revision"],idempotency_key="idempotent-test-key-0001"),LOGIN))
        self.assertEqual(replay["id"],batch["id"])
        with patch.object(rewards,"read_roster_snapshot",AsyncMock(return_value=snapshot())):
            with self.assertRaises(HTTPException):asyncio.run(rewards.create_preview(selection,LOGIN))
        rules = TaskRules(**{**task["rules"], "base_reward": 200})
        with self.assertRaises(HTTPException) as error:
            tasks.update_rules(task["id"], task["version"], rules, LOGIN)
        self.assertEqual(error.exception.detail['code'], 'quality_edit_locked')
        self.assertEqual(rewards.download_batch(batch["id"],LOGIN)[0],batch["txt_preview"].encode())
        rewards.void_batch(batch['id'], self.action(), LOGIN)
        updated = tasks.update_rules(task["id"], task["version"], rules, LOGIN)
        tasks.confirm_task(task["id"],updated["version"],LOGIN)
        current_batch=rewards.get_batch(batch["id"],LOGIN)
        self.assertEqual(current_batch["total_diamonds"],500)
        self.assertEqual(current_batch["current_source_differences"][0]["current_total"],800)
        self.assertNotIn("current_source_differences",rewards._ledger()["batches"][batch["id"]])
        self.assertEqual(current_batch["txt_preview"], batch["txt_preview"])

    def test_latest_status_changes_require_review_no_batch_created(self):
        task,preview,_=self.prepare()
        with self.assertRaises(HTTPException) as caught:self.generate(preview,roster=snapshot([entry(eligible=False)]))
        updated=caught.exception.detail["preview"]
        self.assertEqual(updated["generation_difference"]["before_total"],500)
        self.assertEqual(updated["generation_difference"]["after_total"],0)
        self.assertEqual(len(updated["excluded_rows"]),1)
        self.assertFalse(rewards._ledger()["batches"])

    def test_failed_fresh_read_keeps_previous_preview(self):
        _,preview,_=self.prepare();before=store.read("previews",preview["id"])
        with patch.object(rewards,"read_roster_snapshot",AsyncMock(side_effect=HTTPException(403,"无权限"))):
            with self.assertRaises(HTTPException):asyncio.run(rewards.generate_batch(preview["id"],BatchGenerate(expected_revision=1,idempotency_key="fresh-read-failure"),LOGIN))
        self.assertEqual(store.read("previews",preview["id"]),before)
        self.assertFalse(rewards._ledger()["batches"])

    def test_task_changes_after_preview_cannot_settle_old_version(self):
        task,preview,_=self.prepare()
        store.mutate("tasks",task["id"],lambda t:t.update(version=t["version"]+1,confirmed_version=None))
        with self.assertRaises(HTTPException):self.generate(preview)

    def test_parallel_clicks_create_one_batch(self):
        _,preview,_=self.prepare()
        async def both():
            with patch.object(rewards,"read_roster_snapshot",AsyncMock(return_value=snapshot())):
                request=BatchGenerate(expected_revision=1,idempotency_key="parallel-same-action-key")
                return await asyncio.gather(rewards.generate_batch(preview["id"],request,LOGIN),rewards.generate_batch(preview["id"],request,LOGIN))
        results=asyncio.run(both())
        self.assertEqual(results[0]["id"],results[1]["id"])
        self.assertEqual(len(rewards._ledger()["batches"]),1)

    def test_unknown_status_is_issue_not_exited(self):
        _,preview,_=self.prepare()
        unknown=entry();unknown.update(status="待核实",eligible=None,status_error="未知状态")
        current=store.read("previews",preview["id"]);current["roster_snapshot"]=snapshot([unknown])
        result=rewards.preview_view(current)
        self.assertEqual(len(result["identity_issues"]),1)
        self.assertEqual(result["excluded_rows"],[])

    def test_skip_missing_identity_and_generate_txt_for_remaining_player(self):
        _, _, selection = self.prepare()
        missing = entry(player="1234567890123456788", ori="10001(2001)")
        missing.update(key="group_a_3", row_number=3)
        with patch.object(rewards, "read_roster_snapshot", AsyncMock(return_value=snapshot([entry(), missing]))):
            record = asyncio.run(rewards.create_other_reward(OtherRewardCreate(
                payout_date="2026-10-14", source_id="group_a", player_id=missing["player_id"],
                amount=25, reason="合成抽奖",
            ), LOGIN))
        selection.other_reward_ids = [record["id"]]
        fresh = snapshot()
        with patch.object(rewards, "read_roster_snapshot", AsyncMock(return_value=fresh)):
            preview = asyncio.run(rewards.create_preview(selection, LOGIN))
            self.assertFalse(preview["ready"])
            issue, = preview["identity_issues"]
            self.assertEqual(issue["player_id"], missing["player_id"])
            self.assertEqual(issue["message"], "最新名单中无此身份")
            self.assertFalse(issue["can_choose"])
            resolved = rewards.resolve_preview(preview["id"], BatchResolution(
                expected_revision=preview["revision"], identity_choices={issue["row_id"]: "__skip__"},
            ), LOGIN)
            refreshed = asyncio.run(rewards.create_preview(selection, LOGIN))

        self.assertTrue(resolved["ready"])
        self.assertEqual(resolved["identity_issues"], [])
        excluded, = resolved["excluded_rows"]
        self.assertEqual(excluded["player_id"], missing["player_id"])
        self.assertEqual(excluded["exclusion_reason"], "人工确认不发放（最新名单中无此身份）")
        self.assertEqual(refreshed["identity_choices"], {})
        self.assertEqual(refreshed["identity_issues"], [issue])
        self.assertFalse(refreshed["ready"])

        batch = self.generate(resolved, roster=fresh)
        self.assertEqual(batch["excluded_rows"], [excluded])
        self.assertEqual(rewards.download_batch(batch["id"], LOGIN)[0], b"6389\t818043063\t301-500\r\n")

    def test_skipping_only_identity_issue_with_no_payable_rows_cannot_generate(self):
        _, _, selection = self.prepare()
        fresh = snapshot([entry(player="unrelated-player")])
        with patch.object(rewards, "read_roster_snapshot", AsyncMock(return_value=fresh)):
            preview = asyncio.run(rewards.create_preview(selection, LOGIN))
        issue, = preview["identity_issues"]
        resolved = rewards.resolve_preview(preview["id"], BatchResolution(
            expected_revision=preview["revision"], identity_choices={issue["row_id"]: "__skip__"},
        ), LOGIN)

        self.assertEqual(resolved["identity_issues"], [])
        self.assertEqual(resolved["selected_rows"], [])
        self.assertFalse(resolved["ready"])
        with self.assertRaises(HTTPException) as caught:
            self.generate(resolved, roster=fresh)
        self.assertEqual(caught.exception.status_code, 409)

    def test_other_reward_is_independent_and_positive(self):
        task,preview,_=self.prepare()
        with patch.object(rewards,"read_roster_snapshot",AsyncMock(return_value=snapshot())):
            record=asyncio.run(rewards.create_other_reward(OtherRewardCreate(payout_date="2026-10-14",source_id="group_a",player_id=entry()["player_id"],amount=25,reason="合成抽奖"),LOGIN))
            selection=RewardSelection(dates=["2026-10-14"],task_versions={task["id"]:task["version"]},other_reward_ids=[record["id"]])
            merged=asyncio.run(rewards.create_preview(selection,LOGIN))
        self.assertEqual(merged["result"]["total_diamonds"],525)
        self.assertEqual(store.read("tasks",task["id"])["version"],task["version"])

    def test_two_independent_other_rewards_with_same_reason_are_not_duplicate_feedback(self):
        self.prepare()
        with patch.object(rewards,'read_roster_snapshot',AsyncMock(return_value=snapshot())):
            records=[asyncio.run(rewards.create_other_reward(OtherRewardCreate(payout_date='2026-10-14',source_id='group_a',player_id=entry()['player_id'],amount=25,reason='活动奖励'),LOGIN)) for _ in range(2)]
            preview=asyncio.run(rewards.create_preview(RewardSelection(dates=['2026-10-14'],other_reward_ids=[r['id'] for r in records]),LOGIN))
        self.assertTrue(preview['ready'])
        self.assertEqual(preview['result']['total_diamonds'],50)
        self.assertEqual(self.generate(preview)['total_diamonds'],50)

    def test_import_and_task_use_explicit_mixed_dates_and_live_identity(self):
        from test_reward_roster import workbook_bytes, mapping
        from app.services import reward_roster
        from app.schemas.reward_roster import RewardAnalyzeRequest
        task,_,_=self.prepare()
        content=workbook_bytes({'旧表':[['2026-10-13','旧活动',entry()['player_id'],'10001(2001)','已退群',25,0,0],['2026-10-12','未选择日期',entry()['player_id'],'10001(2001)','群内人员',900,0,0]]})
        created=reward_roster.create_reward_session('legacy.xlsx',content,LOGIN)
        sid=created['session_id']
        reward_roster.analyze_reward_session(sid,RewardAnalyzeRequest(selected_sheets=['旧表'],reward_dates=['2026-10-13'],mappings={'旧表':mapping()}),latest_roster=True)
        reward_roster._SESSIONS.clear()  # persisted imports survive process-local cache loss
        with patch.object(rewards,'read_roster_snapshot',AsyncMock(return_value=snapshot())):
            preview=asyncio.run(rewards.create_preview(RewardSelection(dates=['2026-10-13','2026-10-14'],task_versions={task['id']:task['version']},imported_session_ids=[sid]),LOGIN))
        self.assertEqual(preview['result']['total_diamonds'],525)
        self.assertEqual({r['account'] for r in preview['eligible_rows']},{entry()['ori']})
        self.assertEqual(len(preview['eligible_rows']),2)
        self.assertEqual(self.generate(preview)['txt_preview'],'6389\t818043063\t301-525\r\n')


    def action(self, revision=1, confirmed=True):
        return BatchAction(expected_revision=revision, confirmed=confirmed)

    def test_void_releases_only_its_claims_and_allows_fresh_generation(self):
        task, preview, selection = self.prepare()
        original_task = store.read('tasks', task['id'])
        original_view = tasks.task_view(original_task, LOGIN)
        batch = self.generate(preview)
        pending_view = tasks.task_view(store.read('tasks', task['id']), LOGIN)
        self.assertEqual(pending_view.pop('quality_edit_lock'),
                         {'batch_id': batch['id'], 'status': 'pending', 'can_open': True})
        self.assertEqual(pending_view, original_view)
        store.mutate('ledger', 'payouts', lambda ledger: ledger['claims'].update(unrelated='another-batch'))
        voided = rewards.void_batch(batch['id'], self.action(), LOGIN)
        self.assertEqual(voided['status'], 'voided')
        self.assertEqual(voided['voided_by'], LOGIN['name'])
        self.assertEqual(voided['txt_preview'], batch['txt_preview'])
        self.assertEqual(rewards._ledger()['claims'], {'unrelated': 'another-batch'})
        self.assertEqual(store.read('tasks', task['id']), original_task)
        self.assertEqual(tasks.task_view(store.read('tasks', task['id']), LOGIN), original_view)
        self.assertTrue(rewards.choices(LOGIN)['tasks'][0]['selectable'])
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=snapshot())):
            fresh = asyncio.run(rewards.create_preview(selection, LOGIN))
        replacement = self.generate(fresh, key='replacement-generation-key')
        self.assertNotEqual(replacement['id'], batch['id'])
        self.assertEqual(replacement['txt_preview'], batch['txt_preview'])
        before = rewards._ledger()
        rewards.void_batch(batch['id'], self.action(), LOGIN)
        self.assertEqual(rewards._ledger(), before, 'retry cannot release replacement claims')
        self.assertEqual(rewards._ledger()['claims']['task:'+task['id']], replacement['id'])

    def test_batch_names_use_creation_day_in_utc_plus_eight_and_count_voided_batches(self):
        _, preview, selection = self.prepare()
        with patch.object(tasks, 'now', return_value='2026-12-09T16:00:00+00:00'):
            first = self.generate(preview)
        self.assertEqual(first['name'], '261210-1批')
        rewards.void_batch(first['id'], self.action(), LOGIN)
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=snapshot())):
            fresh = asyncio.run(rewards.create_preview(selection, LOGIN))
        with patch.object(tasks, 'now', return_value='2026-12-10T15:59:59+00:00'):
            second = self.generate(fresh, key='replacement-generation-key')
        self.assertEqual(second['name'], '261210-2批')
        self.assertEqual(rewards._ledger()['batches'][second['id']]['name'], second['name'])

    def test_legacy_batch_names_use_date_time_and_id_without_rewriting_ledger(self):
        _, preview, _ = self.prepare()
        with patch.object(tasks, 'now', return_value='2026-12-09T16:00:00+00:00'):
            batch = self.generate(preview)

        def legacy(ledger):
            base = ledger['batches'][batch['id']]
            base.pop('name')
            ledger['batches'].update({
                '0-earlier-id': {**base, 'id': '0-earlier-id', 'name': '保留自定义名称'},
                'previous-day': {**base, 'id': 'previous-day', 'created_at': '2026-12-09T15:59:59+00:00'},
            })

        store.mutate('ledger', 'payouts', legacy)
        before = rewards._ledger()
        names = {item['id']: item['name'] for item in rewards.choices(LOGIN)['batches']}
        self.assertEqual(names, {batch['id']: '261210-2批', '0-earlier-id': '保留自定义名称', 'previous-day': '261209-1批'})
        self.assertEqual(rewards.get_batch(batch['id'], LOGIN)['name'], '261210-2批')
        self.assertEqual(self.generate(preview)['name'], '261210-2批')
        self.assertEqual(rewards._ledger(), before)

    def test_void_download_replay_and_paid_confirmation_are_blocked(self):
        _, preview, _ = self.prepare()
        batch = self.generate(preview)
        rewards.void_batch(batch['id'], self.action(), LOGIN)
        for operation in (lambda: rewards.download_batch(batch['id'], LOGIN),
                          lambda: self.generate(preview),
                          lambda: self.generate(preview, key='stale-preview-with-new-key'),
                          lambda: rewards.confirm_paid(batch['id'], self.action(), LOGIN)):
            with self.assertRaises(HTTPException) as error:
                operation()
            self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(rewards.get_batch(batch['id'], LOGIN)['txt_preview'], batch['txt_preview'])

    def test_paid_confirmation_keeps_the_quality_lock_and_preserves_download_claims(self):
        task, preview, _ = self.prepare()
        original = store.read('tasks', task['id'])
        before_view = tasks.task_view(original, LOGIN)
        batch = self.generate(preview)
        claims = rewards._ledger()['claims']
        paid = rewards.confirm_paid(batch['id'], self.action(), LOGIN)
        self.assertEqual(paid['status'], 'paid')
        self.assertEqual(paid['revision'], 2)
        self.assertEqual(paid['paid_by'], LOGIN['name'])
        self.assertEqual(store.read('tasks', task['id']), original)
        after_view = tasks.task_view(original, LOGIN)
        settlement = after_view.pop('settlement')
        self.assertEqual(after_view.pop('quality_edit_lock'),
                         {'batch_id': batch['id'], 'status': 'paid', 'can_open': True})
        self.assertEqual(after_view, before_view, 'annotation status, records and results remain unchanged')
        self.assertEqual(settlement['version'], task['version'])
        self.assertFalse(settlement['changed'])
        self.assertEqual(rewards._ledger()['claims'], claims)
        self.assertFalse(rewards.choices(LOGIN)['tasks'][0]['selectable'])
        self.assertEqual(rewards.download_batch(batch['id'], LOGIN)[0], batch['txt_preview'].encode())
        self.assertEqual(rewards.confirm_paid(batch['id'], self.action(), LOGIN), paid)
        self.assertEqual(len(rewards._ledger()['batches'][batch['id']]['events']), 1)
        with self.assertRaises(HTTPException):
            rewards.void_batch(batch['id'], self.action(2), LOGIN)
        store.mutate('tasks', task['id'], lambda t: t.update(version=t['version']+1))
        updated = tasks.task_view(store.read('tasks', task['id']), LOGIN)
        self.assertTrue(updated['settlement']['changed'])
        self.assertEqual(updated['settlement']['version'], task['version'])

    def test_paid_list_reads_ledger_once_and_unpaid_tasks_have_no_settlement(self):
        task, preview, _ = self.prepare()
        other = self.make_task()
        batch = self.generate(preview)
        rewards.confirm_paid(batch['id'], self.action(), LOGIN)
        actual = store.read
        with patch.object(store, 'read', wraps=actual) as reads:
            listed = tasks.list_tasks(LOGIN)
        self.assertEqual(len([call for call in reads.call_args_list if call.args == ('ledger', 'payouts')]), 1)
        by_id = {item['id']: item for item in listed}
        self.assertIn('settlement', by_id[task['id']])
        self.assertNotIn('settlement', by_id[other['id']])

    def test_legacy_batches_read_as_pending_without_migration_then_can_confirm(self):
        task, preview, _ = self.prepare()
        batch = self.generate(preview)
        def legacy(ledger):
            ledger['batches'][batch['id']].pop('status')
            ledger['batches'][batch['id']].pop('revision')
        store.mutate('ledger', 'payouts', legacy)
        before = rewards._ledger()
        self.assertEqual(rewards.get_batch(batch['id'], LOGIN)['status'], 'pending')
        self.assertEqual(rewards.choices(LOGIN)['batches'][0]['status'], 'pending')
        self.assertNotIn('settlement', tasks.task_view(store.read('tasks', task['id']), LOGIN))
        self.assertEqual(rewards._ledger(), before)
        self.assertEqual(rewards.confirm_paid(batch['id'], self.action(), LOGIN)['status'], 'paid')

    def test_task_write_endpoints_lock_for_pending_and_paid_but_preserve_read_access(self):
        import httpx
        from fastapi import FastAPI
        from app.routers import group_tasks as routes
        from app.services import roster_sources

        task, preview, selection = self.prepare()
        task_url = f"/api/group-tasks/{task['id']}"
        response_id = task['feedback'][0]['id']
        feedback_url = f"feedback/{response_id}"
        original = store.read('tasks', task['id'])
        quality_url = feedback_url + '/quality'
        requests = [
            ('PUT', quality_url, {'label': '有效反馈', 'note': '整体改标'}),
            ('PUT', quality_url, {'restore': True, 'note': '恢复原判'}),
            ('PUT', quality_url, {'column_index': 1, 'label': '有效反馈', 'note': '逐题改标'}),
            ('PUT', feedback_url, {'reward_excluded': True}),
            ('PUT', feedback_url, {'reward_excluded': False}),
            ('PUT', feedback_url, {'candidate_key': entry()['key']}),
            ('PUT', feedback_url + '/ai-review', {'is_ai': True}),
            ('POST', 'confirm-ai', {'response_ids': [response_id]}),
            ('PUT', 'rules', {'rules': {**task['rules'], 'base_reward': 200}}),
            ('PUT', 'settings', {'name': '改设置', 'payout_date': task['rules']['payout_date'],
                                 'base_reward': 100, 'excellent_reward': 100}),
            ('PUT', 'mapping', {'mapping': task['mapping']}),
            ('POST', 'duplicates', {'group_id': 'repeat-group', 'keep_response_id': response_id}),
            ('PUT', 'player-adv', {'player_id': entry()['player_id'], 'adv': '合成帐号', 'note': '核对'}),
            ('POST', 'roster', {}),
            ('POST', 'confirm', {}),
        ]
        app = FastAPI()
        app.include_router(routes.router)

        async def exercise(batch_id, status):
            reference = {'target_spreadsheet': 'synthetic-book', 'sheet_title': '测试群',
                         'player_col': 0, 'ori_col': 1, 'status_col': 2}
            with (
                patch.object(routes, '_current_login', AsyncMock(return_value=LOGIN)),
                patch.object(roster_sources, 'read_roster_snapshot', AsyncMock()) as read_roster,
                patch.object(roster_sources, 'validate_formula_reference', AsyncMock(return_value=reference)),
            ):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://synthetic.test') as client:
                    detail = await client.get(task_url)
                    self.assertEqual(detail.status_code, 200)
                    self.assertEqual(detail.json()['quality_edit_lock']['batch_id'], batch_id)
                    self.assertEqual(detail.json()['quality_edit_lock']['status'], status)
                    for method, path, payload in requests:
                        with self.subTest(status=status, method=method, path=path, payload=payload):
                            response = await client.request(method, f"{task_url}/{path}",
                                                            json={'expected_version': task['version'], **payload})
                            self.assertEqual(response.status_code, 409, response.text)
                            detail = response.json()['detail']
                            self.assertEqual(detail['code'], 'quality_edit_locked')
                            self.assertIn(batch_id, detail['message'])
                            self.assertIn('已发放' if status == 'paid' else '奖励整理', detail['message'])
                    self.assertEqual((await client.get(f"{task_url}/annotation-download")).status_code, 200)
                    copied = await client.get(f"{task_url}/clipboard", params={'version': task['version']})
                    self.assertEqual(copied.status_code, 200, copied.text)
                    self.assertEqual(copied.json()['columns'], 12)
                read_roster.assert_not_awaited()

        pending = self.generate(preview)
        asyncio.run(exercise(pending['id'], 'pending'))
        self.assertEqual(store.read('tasks', task['id']), original)
        rewards.void_batch(pending['id'], self.action(), LOGIN)
        self.assertEqual(store.read('tasks', task['id']), original)
        self.assertNotIn('quality_edit_lock', tasks.task_view(original, LOGIN))
        updated = tasks.override_quality(task['id'], task['feedback'][0]['id'],
            QualityOverride(expected_version=task['version'], label='有效反馈', note='作废后继续改标'), LOGIN)
        self.assertEqual(updated['feedback'][0]['outcome']['label'], '有效反馈')
        updated = tasks.update_rules(updated['id'], updated['version'],
                                     TaskRules(**{**updated['rules'], 'base_reward': 150}), LOGIN)
        self.assertEqual(updated['rules']['base_reward'], 150)
        task = tasks.confirm_task(updated['id'], updated['version'], LOGIN)
        selection = selection.model_copy(update={'task_versions': {task['id']: task['version']}})
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=snapshot())):
            fresh = asyncio.run(rewards.create_preview(selection, LOGIN))
        batch = self.generate(fresh, key='quality-lock-paid-batch')
        paid = rewards.confirm_paid(batch['id'], self.action(), LOGIN)
        asyncio.run(exercise(paid['id'], 'paid'))
        with self.assertRaises(HTTPException) as error:
            rewards.void_batch(paid['id'], self.action(paid['revision']), LOGIN)
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(store.read('tasks', task['id'])['version'], task['version'])

    def test_roster_refresh_cannot_write_success_or_error_after_a_batch_claims_the_task(self):
        from app.services import roster_sources

        for upstream_fails in (False, True):
            with self.subTest(upstream_fails=upstream_fails):
                task, preview, _ = self.prepare()
                original = store.read('tasks', task['id'])
                batch = None

                async def claim_while_refresh_is_reading(_login):
                    nonlocal batch
                    batch = await asyncio.to_thread(self.generate, preview, f'roster-refresh-lock-{upstream_fails}')
                    if upstream_fails:
                        raise OSError('合成名单读取失败')
                    return snapshot()

                with patch.object(roster_sources, 'read_roster_snapshot', side_effect=claim_while_refresh_is_reading):
                    with self.assertRaises(HTTPException) as error:
                        asyncio.run(tasks.refresh_roster(task['id'], task['version'], LOGIN))
                self.assertEqual(error.exception.status_code, 409)
                self.assertEqual(error.exception.detail['code'], 'quality_edit_locked')
                self.assertIsNotNone(batch)
                self.assertEqual(store.read('tasks', task['id']), original)
                rewards.void_batch(batch['id'], self.action(), LOGIN)

    def test_legacy_batch_without_claim_still_locks_and_batch_link_requires_scope(self):
        task, preview, _ = self.prepare()
        batch = self.generate(preview)

        def legacy(ledger):
            ledger['claims'].pop('task:' + task['id'])
            entry = ledger['batches'][batch['id']]
            entry.pop('status')
            entry['owner_key'] = 'email:another@example.test'

        store.mutate('ledger', 'payouts', legacy)
        expected = {'batch_id': batch['id'], 'status': 'pending', 'can_open': False}
        self.assertEqual(tasks.task_view(task, LOGIN)['quality_edit_lock'], expected)
        with patch('app.services.auth._get_user_permission_levels', return_value={'annotate': 'use'}):
            self.assertEqual(tasks.task_view(task, LOGIN)['quality_edit_lock'], expected)
        with self.assertRaises(HTTPException) as error:
            tasks.override_quality(task['id'], task['feedback'][0]['id'],
                QualityOverride(expected_version=task['version'], label='有效反馈', note='旧批次仍在使用'), LOGIN)
        self.assertEqual(error.exception.status_code, 409)
        own_key = task['owner_key']
        store.mutate('ledger', 'payouts', lambda ledger: ledger['batches'][batch['id']].update(owner_key=own_key))
        self.assertTrue(tasks.task_view(task, LOGIN)['quality_edit_lock']['can_open'])
        with patch('app.services.auth._get_user_permission_levels', return_value={'annotate': 'use'}):
            self.assertFalse(tasks.task_view(task, LOGIN)['quality_edit_lock']['can_open'])

    def test_concurrent_batch_generation_and_quality_edit_cannot_both_commit(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor

        def run(operation):
            try:
                return operation()
            except HTTPException as error:
                return error.status_code

        for first_kind in ('ledger', 'tasks'):
            with self.subTest(first_kind=first_kind):
                task, preview, _ = self.prepare()
                entered = threading.Event()
                contender_started = threading.Event()
                original_mutate = store.mutate

                def hold_first(kind, *args, **kwargs):
                    if kind == first_kind:
                        with store.locked():
                            entered.set()
                            if not contender_started.wait(5):
                                raise TimeoutError("concurrent request did not start")
                            return original_mutate(kind, *args, **kwargs)
                    return original_mutate(kind, *args, **kwargs)

                def edit():
                    return tasks.override_quality(task['id'], task['feedback'][0]['id'],
                        QualityOverride(expected_version=task['version'], label='有效反馈', note='并发改标'), LOGIN)

                def generate():
                    return self.generate(preview, key=f'quality-edit-race-{first_kind}')

                first, second = (generate, edit) if first_kind == 'ledger' else (edit, generate)
                def contend():
                    contender_started.set()
                    return run(second)

                with patch.object(store, 'mutate', side_effect=hold_first), ThreadPoolExecutor(max_workers=2) as pool:
                    winner = pool.submit(run, first)
                    self.assertTrue(entered.wait(5))
                    loser = pool.submit(contend)
                    self.assertEqual(loser.result(timeout=10), 409)
                    result = winner.result(timeout=10)
                saved_task = store.read('tasks', task['id'])
                if first_kind == 'ledger':
                    self.assertEqual(saved_task['version'], task['version'])
                    self.assertEqual(result['task_versions'][task['id']]['version'], task['version'])
                    rewards.void_batch(result['id'], self.action(), LOGIN)
                else:
                    self.assertEqual(saved_task['version'], task['version'] + 1)
                    self.assertEqual(result['feedback'][0]['outcome']['label'], '有效反馈')
                    self.assertNotIn('task:' + task['id'], rewards._ledger()['claims'])

    def test_batch_action_requires_confirmation_version_and_existing_record(self):
        from pydantic import ValidationError
        for confirmed in ('true', 1, None):
            with self.assertRaises(ValidationError):
                BatchAction(expected_revision=1, confirmed=confirmed)
        with self.assertRaises(ValidationError):
            BatchAction(expected_revision=1, confirmed=True, reason='not supported')
        _, preview, _ = self.prepare()
        batch = self.generate(preview)
        before = rewards._ledger()
        for action in (lambda: rewards.confirm_paid(batch['id'], self.action(confirmed=False), LOGIN),
                       lambda: rewards.void_batch(batch['id'], self.action(9), LOGIN),
                       lambda: rewards.void_batch('missing', self.action(), LOGIN)):
            with self.assertRaises(HTTPException):
                action()
            self.assertEqual(rewards._ledger(), before)

    def test_status_actions_require_reward_use_and_record_access(self):
        from app.services import feature_access
        from app.core import config
        _, preview, _ = self.prepare()
        batch = self.generate(preview)
        before = rewards._ledger()
        for method in (rewards.void_batch, rewards.confirm_paid):
            with patch.object(config, 'FEISHU_LOGIN_REQUIRED', True), patch.object(feature_access, '_get_user_permission_levels', return_value={'reward':'view'}):
                with self.assertRaises(HTTPException) as error:
                    method(batch['id'], self.action(), LOGIN)
                self.assertEqual(error.exception.status_code, 403)
            with self.assertRaises(HTTPException) as error:
                method(batch['id'], self.action(), {'email':'stranger@example.test','name':'合成其他成员'})
            self.assertEqual(error.exception.status_code, 404)
        self.assertEqual(rewards._ledger(), before)

    def test_failed_status_backup_or_save_preserves_entire_ledger_and_task(self):
        _, preview, _ = self.prepare()
        batch = self.generate(preview)
        before = rewards._ledger()
        for failure in ('_verified_backup', '_write'):
            for method in (rewards.void_batch, rewards.confirm_paid):
                with patch.object(store, failure, side_effect=OSError('synthetic failure')):
                    with self.assertRaises(HTTPException) as error:
                        method(batch['id'], self.action(), LOGIN)
                    self.assertEqual(error.exception.status_code, 503)
                self.assertEqual(rewards._ledger(), before)

    def test_concurrent_void_and_paid_have_one_winner(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        _, preview, _ = self.prepare()
        batch = self.generate(preview)
        barrier = threading.Barrier(2)
        def call(method):
            barrier.wait(timeout=5)
            try:
                return method(batch['id'], self.action(), LOGIN)['status']
            except HTTPException as error:
                return error.status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = [pool.submit(call, method) for method in (rewards.void_batch, rewards.confirm_paid)]
            results = [future.result(timeout=10) for future in pending]
        self.assertIn(409, results)
        status = rewards.get_batch(batch['id'], LOGIN)['status']
        self.assertIn(status, results)
        self.assertEqual(bool(rewards._ledger()['claims']), status == 'paid')
        self.assertEqual(len(rewards._ledger()['batches'][batch['id']]['events']), 1)

    def test_status_endpoints_and_void_download_use_isolated_router(self):
        import httpx
        from fastapi import FastAPI
        from app.routers import reward_batches as router_module
        _, preview, _ = self.prepare()
        batch = self.generate(preview)
        app = FastAPI()
        app.include_router(router_module.router)  # Never import app.main or start the production application.
        async def scenario():
            with patch.object(router_module, '_current_login', AsyncMock(return_value=LOGIN)):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://synthetic.test') as client:
                    response = await client.post('/api/reward-batches/'+batch['id']+'/void', json={'expected_revision':1,'confirmed':True})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()['status'], 'voided')
                    response = await client.get('/api/reward-batches/'+batch['id']+'/download')
                    self.assertEqual(response.status_code, 409)
                    response = await client.post('/api/reward-batches/'+batch['id']+'/confirm-paid', json={'expected_revision':2,'confirmed':True})
                    self.assertEqual(response.status_code, 409)
                    response = await client.post('/api/reward-batches/'+batch['id']+'/void', json={'confirmed':True})
                    self.assertEqual(response.status_code, 422)
        asyncio.run(scenario())

    def test_rename_endpoint_accepts_pending_and_paid_and_enforces_validation(self):
        import httpx
        from fastapi import FastAPI
        from app.core import config
        from app.routers import reward_batches as router_module
        from app.services import feature_access

        _, preview, _ = self.prepare()
        batch = self.generate(preview)
        identifier = batch['id']
        route = f'/api/reward-batches/{identifier}'
        app = FastAPI()
        app.include_router(router_module.router)

        async def scenario():
            with patch.object(router_module, '_current_login', AsyncMock(return_value=LOGIN)):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://synthetic.test') as client:
                    before = rewards._ledger()
                    for payload in ({'name': ''}, {'name': ' \t '}, {'name': '奖' * 101},
                                    {'name': '新名称', 'expected_revision': '1'}, {'name': '新名称', 'extra': True}):
                        with self.subTest(payload=payload):
                            response = await client.patch(route + '/name', json={'expected_revision': 1, **payload})
                            self.assertEqual(response.status_code, 422)
                            if payload['name'] == ' \t ':
                                self.assertEqual(response.json()['detail'], '批次名称不能为空')
                    with patch.object(config, 'FEISHU_LOGIN_REQUIRED', True), patch.object(
                            feature_access, '_get_user_permission_levels', return_value={'reward': 'view'}):
                        response = await client.patch(route + '/name', json={'expected_revision': 1, 'name': '无权改名'})
                        self.assertEqual(response.status_code, 403)
                    self.assertEqual(rewards._ledger(), before)

                    response = await client.patch(route + '/name', json={'expected_revision': 1, 'name': '  待发放批次  '})
                    self.assertEqual(response.status_code, 200)
                    pending = response.json()
                    self.assertEqual((pending['name'], pending['revision'], pending['status']), ('待发放批次', 2, 'pending'))
                    self.assertEqual(pending['renamed_by'], LOGIN['name'])
                    self.assertEqual(pending['events'][-1]['action'], 'rename')
                    self.assertEqual(pending['events'][-1]['at'], pending['renamed_at'])
                    self.assertEqual(rewards._ledger()['claims'], before['claims'])

                    response = await client.patch(route + '/name', json={'expected_revision': 1, 'name': '过期名称'})
                    self.assertEqual(response.status_code, 409)
                    self.assertEqual(response.json()['detail'], '批次状态已变化，请刷新后重新核对')
                    response = await client.post(route + '/confirm-paid', json={'expected_revision': 2, 'confirmed': True})
                    self.assertEqual(response.status_code, 200)
                    response = await client.patch(route + '/name', json={'expected_revision': 3, 'name': '已发放批次'})
                    self.assertEqual(response.status_code, 200)
                    paid = response.json()
                    self.assertEqual((paid['name'], paid['revision'], paid['status']), ('已发放批次', 4, 'paid'))
                    self.assertEqual([event['action'] for event in paid['events']], ['rename', 'paid', 'rename'])
                    self.assertEqual(paid['txt_preview'], batch['txt_preview'])
                    self.assertEqual(rewards.choices(LOGIN)['batches'][0]['name'], paid['name'])

        asyncio.run(scenario())

    def test_rename_endpoint_rejects_voided_batches(self):
        import httpx
        from fastapi import FastAPI
        from app.routers import reward_batches as router_module

        _, preview, _ = self.prepare()
        batch = self.generate(preview)
        voided = rewards.void_batch(batch['id'], self.action(), LOGIN)
        before = rewards._ledger()
        app = FastAPI()
        app.include_router(router_module.router)

        async def scenario():
            with patch.object(router_module, '_current_login', AsyncMock(return_value=LOGIN)):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://synthetic.test') as client:
                    response = await client.patch(f"/api/reward-batches/{batch['id']}/name",
                                                  json={'expected_revision': voided['revision'], 'name': '作废后改名'})
                    self.assertEqual(response.status_code, 409)
                    self.assertEqual(response.json()['detail'], '已作废批次不能修改名称')

        asyncio.run(scenario())
        self.assertEqual(rewards._ledger(), before)


    def test_unreadable_ledger_blocks_task_writes_but_preserves_result_reads(self):
        task = self.make_task()
        original_read = store.read
        def read(kind, identifier):
            if kind == 'ledger':
                raise OSError('synthetic unavailable reward ledger')
            return original_read(kind, identifier)
        with patch.object(store, 'read', side_effect=read):
            view = tasks.task_view(task, LOGIN)
            self.assertTrue(view['settlement_unavailable'])
            self.assertNotIn('settlement', view)
            self.assertEqual(view['quality_edit_lock'], {'status': 'unavailable'})
            with self.assertRaises(HTTPException) as error:
                tasks.override_quality(task['id'], task['feedback'][0]['id'],
                    QualityOverride(expected_version=task['version'], label='有效反馈', note='台账不可用'), LOGIN)
            self.assertEqual(error.exception.status_code, 503)
            self.assertTrue(view['reward_ready'])
            self.assertTrue(tasks.list_tasks(LOGIN)[0]['settlement_unavailable'])
            with self.assertRaises(HTTPException) as error:
                tasks.update_rules(task['id'], task['version'], TaskRules(**{**task['rules'], 'base_reward': 200}), LOGIN)
            self.assertEqual(error.exception.status_code, 503)
            self.assertTrue(tasks.annotation_download(task['id'], LOGIN)[0])


    def test_void_mixed_task_other_reward_and_import_can_all_be_reselected(self):
        from test_reward_roster import workbook_bytes, mapping
        from app.services import reward_roster
        from app.schemas.reward_roster import RewardAnalyzeRequest
        task, _, _ = self.prepare()
        content = workbook_bytes({'合成表':[['2026-10-13','合成独立活动',entry()['player_id'],entry()['ori'],'群内人员',25,0,0]]})
        session = reward_roster.create_reward_session('synthetic-mixed.xlsx', content, LOGIN)['session_id']
        reward_roster.analyze_reward_session(session,RewardAnalyzeRequest(selected_sheets=['合成表'],reward_dates=['2026-10-13'],mappings={'合成表':mapping()}),latest_roster=True)
        with patch.object(rewards,'read_roster_snapshot',AsyncMock(return_value=snapshot())):
            other = asyncio.run(rewards.create_other_reward(OtherRewardCreate(payout_date='2026-10-14',source_id='group_a',player_id=entry()['player_id'],amount=25,reason='合成抽奖'),LOGIN))
            selection = RewardSelection(dates=['2026-10-13','2026-10-14'],task_versions={task['id']:task['version']},other_reward_ids=[other['id']],imported_session_ids=[session])
            preview = asyncio.run(rewards.create_preview(selection,LOGIN))
        batch = self.generate(preview)
        self.assertEqual(batch['total_diamonds'],550)
        rewards.void_batch(batch['id'],self.action(),LOGIN)
        self.assertEqual(rewards._ledger()['claims'],{})
        self.assertTrue(rewards.choices(LOGIN)['other_rewards'][0]['selectable'])
        with patch.object(rewards,'read_roster_snapshot',AsyncMock(return_value=snapshot())):
            fresh = asyncio.run(rewards.create_preview(selection,LOGIN))
        replacement = self.generate(fresh,key='mixed-replacement-generation')
        self.assertEqual(replacement['total_diamonds'],550)
        self.assertNotIn('settlement',tasks.task_view(store.read('tasks',task['id']),LOGIN))


    def test_confirm_paid_endpoint_updates_only_batch_and_settlement_display(self):
        import httpx
        from fastapi import FastAPI
        from app.routers import reward_batches as router_module
        task, preview, _ = self.prepare()
        original = store.read('tasks', task['id'])
        batch = self.generate(preview)
        app = FastAPI(); app.include_router(router_module.router)
        async def scenario():
            with patch.object(router_module, '_current_login', AsyncMock(return_value=LOGIN)):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://synthetic.test') as client:
                    response = await client.post('/api/reward-batches/'+batch['id']+'/confirm-paid',json={'expected_revision':1,'confirmed':True})
                    self.assertEqual(response.status_code,200)
                    self.assertEqual(response.json()['status'],'paid')
                    self.assertEqual((await client.get('/api/reward-batches/'+batch['id']+'/download')).status_code,200)
        asyncio.run(scenario())
        self.assertEqual(store.read('tasks',task['id']),original)
        self.assertIn('settlement',tasks.task_view(original,LOGIN))


    def test_existing_batch_missing_backup_path_is_503_but_unknown_batch_is_404(self):
        _,preview,_=self.prepare();batch=self.generate(preview)
        before=rewards._ledger()
        with patch.object(store,'_verified_backup',side_effect=FileNotFoundError('synthetic long path')):
            with self.assertRaises(HTTPException) as error:
                rewards.void_batch(batch['id'],self.action(),LOGIN)
            self.assertEqual(error.exception.status_code,503)
        self.assertEqual(rewards._ledger(),before)
        with self.assertRaises(HTTPException) as error:
            rewards.void_batch('unknown-batch',self.action(),LOGIN)
        self.assertEqual(error.exception.status_code,404)


class OtherRewardBulkTests(WorkflowCase):
    generate = RewardBatchTests.generate

    def setUp(self):
        super().setUp()
        store.create('sources', 'group_a', {'id': 'group_a', 'name': '测试群甲', 'revision': 1, 'enabled': True})

    def roster(self):
        first = entry(player='001234567890123456789')
        second = entry(player='+628123456789', ori='1234567(2345)')
        second['key'] = 'group_a_3'
        return snapshot([first, second])

    def request(self, **changes):
        values = dict(payout_date='2026-11-13', source_id='group_a', amount=150, reason='每周活动参与奖',
                      player_ids_text='001234567890123456789\n+628123456789', idempotency_key='bulk-test-request-0001')
        return OtherRewardBulkCreate(**{**values, **changes})

    def save(self, request=None, roster=None):
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=roster or self.roster())):
            return asyncio.run(rewards.create_other_rewards_bulk(request or self.request(), LOGIN))

    def test_bulk_saves_all_and_legacy_still_appears(self):
        result = self.save(self.request(player_ids_text='\n 001234567890123456789 \r\n\r\n+628123456789\n'))
        self.assertEqual((result['count'], result['total_diamonds']), (2, 300))
        self.assertEqual([r['player_id'] for r in result['records']], ['001234567890123456789', '+628123456789'])
        self.assertEqual(len(store.list_records('other_rewards')), 1, 'whole batch is one atomic document')
        legacy = asyncio.run(self._legacy())
        choices = rewards.choices(LOGIN)['other_rewards']
        self.assertEqual({r['id'] for r in choices}, {legacy['id'], *[r['id'] for r in result['records']]})
        self.assertTrue(all(row['selectable'] for row in choices))

    def test_choices_keep_each_recording_separate_and_do_not_rewrite_saved_rewards(self):
        first = self.save()
        second = self.save(self.request(idempotency_key='same-name-second-recording'))
        legacy = asyncio.run(self._legacy())
        before = store.list_records('other_rewards')
        choices = rewards.choices(LOGIN)['other_rewards']
        by_id = {row['id']: row for row in choices}
        first_group = {by_id[row['id']]['bulk_id'] for row in first['records']}
        second_group = {by_id[row['id']]['bulk_id'] for row in second['records']}
        self.assertEqual(len(first_group), 1)
        self.assertEqual(len(second_group), 1)
        self.assertNotEqual(first_group, second_group, 'same name/date/group still represents two recordings')
        self.assertTrue(all(by_id[row['id']]['reason'] == '每周活动参与奖'
                            for row in first['records'] + second['records']))
        self.assertNotIn('bulk_id', by_id[legacy['id']])
        self.assertEqual(store.list_records('other_rewards'), before, 'group metadata is read-only; no migration')

    async def _legacy(self):
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=self.roster())):
            return await rewards.create_other_reward(OtherRewardCreate(payout_date='2026-11-13', source_id='group_a',
                player_id='001234567890123456789', amount=25, reason='原单人奖励'), LOGIN)

    def test_line_errors_abort_whole_batch_and_keep_original_line_numbers(self):
        with self.assertRaises(HTTPException) as caught:
            self.save(self.request(player_ids_text='001234567890123456789\n\nmissing\n001234567890123456789'))
        self.assertEqual(caught.exception.status_code, 422)
        self.assertEqual([i['line_number'] for i in caught.exception.detail['issues']], [3, 4])
        self.assertEqual(store.list_records('other_rewards'), [])

    def test_ambiguous_invalid_and_other_group_players_abort(self):
        for mode in ('ambiguous', 'invalid', 'other-group'):
            with self.subTest(mode=mode):
                fresh = self.roster()
                if mode == 'ambiguous':
                    duplicate = {**fresh['entries'][0], 'key': 'group_a_9'}
                    fresh['entries'].append(duplicate)
                elif mode == 'invalid':
                    fresh['entries'][0]['identity_error'] = '账号格式错误'
                else:
                    fresh['entries'][0]['source_id'] = 'group_b'
                with self.assertRaises(HTTPException):
                    self.save(roster=fresh)
                self.assertEqual(store.list_records('other_rewards'), [])

    def test_hidden_formatting_matches_and_duplicates_are_blocked(self):
        self.save(self.request(player_ids_text='\u202a001234567890123456789\u202c'))
        with self.assertRaises(HTTPException) as caught:
            self.save(self.request(idempotency_key='bulk-test-request-0002',
                player_ids_text='001234567890123456789\n\u200e001234567890123456789'))
        self.assertEqual(caught.exception.detail['issues'][0]['line_number'], 2)
        self.assertEqual(len(store.list_records('other_rewards')), 1)

    def test_numeric_aliases_can_resolve_but_cannot_duplicate_the_same_roster_row(self):
        padded_id, plain_id = '087881982316', '87881982316'
        roster_entry = entry(player=plain_id)
        fresh = snapshot([roster_entry])
        with self.assertRaises(HTTPException) as caught:
            self.save(self.request(player_ids_text=f'{padded_id}\n{plain_id}'), roster=fresh)
        self.assertEqual(caught.exception.status_code, 422)
        self.assertEqual(caught.exception.detail['issues'][0]['line_number'], 2)
        self.assertEqual(store.list_records('other_rewards'), [])

        saved = self.save(self.request(player_ids_text=padded_id), roster=fresh)
        self.assertEqual(saved['records'][0]['player_id'], plain_id)
        self.assertEqual(saved['records'][0]['identity'], roster_entry)

    def test_exact_bulk_matches_keep_two_distinct_roster_ids(self):
        first = entry(player='0123')
        second = {**entry(player='123', ori='1234567(2345)'), 'key': 'group_a_3', 'row_number': 3}
        result = self.save(self.request(player_ids_text='0123\n123'), roster=snapshot([first, second]))
        self.assertEqual([row['identity'] for row in result['records']], [first, second])

    def test_empty_players_reason_and_disabled_group_do_not_save(self):
        for changes in ({'player_ids_text': ' \n\t\n\u200e'}, {'player_ids_text': 'x' * 201},
                        {'reason': '  '}, {'source_id': 'disabled'}):
            with self.subTest(changes=changes), self.assertRaises(HTTPException):
                self.save(self.request(**changes))
        self.assertEqual(store.list_records('other_rewards'), [])

    def test_failed_roster_read_and_invalid_entry_ids_do_not_save(self):
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(side_effect=HTTPException(503, 'synthetic roster unavailable'))):
            with self.assertRaises(HTTPException):
                asyncio.run(rewards.create_other_rewards_bulk(self.request(), LOGIN))
        self.assertEqual(store.list_records('other_rewards'), [])
        saved = self.save()
        group_id = saved['records'][0]['id'].rpartition('_')[0]
        for identifier in (group_id, group_id + '_999', group_id + '_00', group_id + '_' + '9' * 5000):
            with self.subTest(identifier=identifier[:80]), self.assertRaises(HTTPException) as caught:
                rewards._other_reward_record(identifier, LOGIN, {})
            self.assertEqual(caught.exception.status_code, 404)

    def test_exact_replay_needs_no_roster_and_changed_payload_is_rejected(self):
        original = self.save()
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(side_effect=RuntimeError('no network for replay'))):
            replay = asyncio.run(rewards.create_other_rewards_bulk(self.request(), LOGIN))
            self.assertEqual(replay, original)
            with self.assertRaises(HTTPException) as caught:
                asyncio.run(rewards.create_other_rewards_bulk(self.request(amount=200), LOGIN))
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(len(store.list_records('other_rewards')), 1)

    def test_new_week_operation_may_reward_same_players_again(self):
        original = self.save()
        second = self.save(self.request(payout_date='2026-11-20', idempotency_key='bulk-next-week-0002'))
        self.assertNotEqual(original['records'][0]['id'], second['records'][0]['id'])
        self.assertEqual(len(rewards.choices(LOGIN)['other_rewards']), 4)

    def test_concurrent_retries_create_one_document(self):
        async def fresh(_):
            await asyncio.sleep(0)
            return self.roster()
        async def run():
            return await asyncio.gather(*(rewards.create_other_rewards_bulk(self.request(), LOGIN) for _ in range(4)))
        with patch.object(rewards, 'read_roster_snapshot', fresh):
            results = asyncio.run(run())
        self.assertTrue(all(item == results[0] for item in results))
        self.assertEqual(len(store.list_records('other_rewards')), 1)

    def test_failed_write_and_lost_response_are_safe_to_retry(self):
        with patch.object(store, '_replace_with_retry', side_effect=OSError('synthetic disk failure')):
            with self.assertRaises(OSError):
                self.save()
        self.assertEqual(store.list_records('other_rewards'), [])
        create = store.create
        def write_then_fail(*args):
            create(*args)
            raise OSError('synthetic response lost after commit')
        with patch.object(store, 'create', side_effect=write_then_fail):
            with self.assertRaises(OSError):
                self.save()
        replay = self.save()
        self.assertEqual(replay['count'], 2)
        self.assertEqual(len(store.list_records('other_rewards')), 1)

    def test_partial_selection_claims_void_and_fresh_roster_still_work(self):
        result = self.save()
        selection = RewardSelection(dates=['2026-11-13'], other_reward_ids=[r['id'] for r in result['records']])
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=self.roster())):
            preview = asyncio.run(rewards.create_preview(selection, LOGIN))
        self.assertTrue(preview['ready'])
        batch = self.generate(preview, roster=self.roster())
        self.assertEqual(batch['total_diamonds'], 300)
        self.assertIn('6389\t818043063\t301-150\r\n', batch['txt_preview'])
        self.assertIn('2345\t1234567\t301-150\r\n', batch['txt_preview'])
        self.assertTrue(all(not r['selectable'] for r in rewards.choices(LOGIN)['other_rewards']))
        rewards.void_batch(batch['id'], BatchAction(expected_revision=1, confirmed=True), LOGIN)
        self.assertTrue(all(r['selectable'] for r in rewards.choices(LOGIN)['other_rewards']))
        fresh = self.roster()
        fresh['entries'][1].update(eligible=False, status='已退群')
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=fresh)):
            changed = asyncio.run(rewards.create_preview(selection, LOGIN))
        self.assertEqual(changed['result']['total_diamonds'], 150)
        self.assertEqual(len(changed['excluded_rows']), 1)
        partial = RewardSelection(dates=['2026-11-13'], other_reward_ids=[result['records'][0]['id']])
        with patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=self.roster())):
            single = asyncio.run(rewards.create_preview(partial, LOGIN))
        self.generate(single, key='partial-claim-request', roster=self.roster())
        remaining = rewards.choices(LOGIN)['other_rewards']
        self.assertEqual(sum(r['selectable'] for r in remaining), 1)
        self.assertEqual(len({r['bulk_id'] for r in remaining}), 1)
        self.assertEqual(sum(bool(r['consumed']) for r in remaining), 1)

    def test_bulk_is_scoped_to_owner_and_requires_write_permission(self):
        result = self.save()
        other = {'email': 'other@example.test', 'name': '研究员乙'}
        self.assertEqual(rewards.choices(other)['other_rewards'], [])
        selection = RewardSelection(dates=['2026-11-13'], other_reward_ids=[result['records'][0]['id']])
        with self.assertRaises(HTTPException) as caught:
            asyncio.run(rewards.create_preview(selection, other))
        self.assertEqual(caught.exception.status_code, 404)
        with patch.object(rewards, 'require_permission', side_effect=HTTPException(403, 'read only')):
            with self.assertRaises(HTTPException) as caught:
                self.save()
        self.assertEqual(caught.exception.status_code, 403)

    def test_real_router_validation_and_retry(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.routers import reward_batches as router
        app = FastAPI()
        app.include_router(router.router)
        payload = self.request().model_dump(mode='json')
        with patch.object(router, '_current_login', AsyncMock(return_value=LOGIN)), \
             patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=self.roster())), TestClient(app) as client:
            url = '/api/reward-batches/other-rewards/bulk'
            for amount in (0, -1, 1.5, True, 2147483648):
                invalid = client.post(url, json={**payload, 'amount': amount})
                self.assertEqual(invalid.status_code, 422)
            first = client.post(url, json=payload)
            self.assertEqual(first.status_code, 200, first.text)
            self.assertEqual(first.json()['total_diamonds'], 300)
            self.assertEqual(client.post(url, json=payload).json(), first.json())


def serve_browser_validation():
    """Loopback-only real routers + synthetic fixtures; never import app.main."""
    import hashlib
    import json
    import os
    from pathlib import Path
    import socket
    import subprocess
    import sys
    from contextlib import ExitStack
    import uvicorn
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse
    from fastapi.staticfiles import StaticFiles
    from app.core import config
    from app.routers import reward_batches as reward_router, group_tasks as group_router

    root = Path(__file__).resolve().parents[1]
    data = Path(config.DATA_DIR).resolve()
    allowed = (root / '.verification' / 'reward-batch-lifecycle').resolve()
    if not data.is_relative_to(allowed) or config.FEISHU_LOGIN_REQUIRED or (root / '.env').exists():
        raise RuntimeError('Browser validation requires explicit isolated DATA_DIR, fake login, and no .env')
    if store.list_records('tasks'):
        raise RuntimeError('Use a new isolated DATA_DIR; existing validation records are preserved')

    # Prevent all outbound connections; the server accepts only local browser requests.
    actual_connect = socket.socket.connect
    def blocked_connect(connection, address):
        if isinstance(address, tuple) and address[0] in ('127.0.0.1', '::1'):
            return actual_connect(connection, address)  # Windows asyncio self-pipe.
        raise RuntimeError('External/model connections are disabled in browser validation')

    case = RewardBatchTests()
    with ExitStack() as stack:
        stack.enter_context(patch.object(socket.socket, 'connect', blocked_connect))
        stack.enter_context(patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=snapshot())))
        stack.enter_context(patch.object(reward_router, '_current_login', AsyncMock(return_value=LOGIN)))
        stack.enter_context(patch.object(group_router, '_current_login', AsyncMock(return_value=LOGIN)))
        task, preview, _ = case.prepare()
        first = case.generate(preview)
        from app.schemas.group_tasks import TaskRules
        second = case.make_task(labels=('有效反馈',))
        second = tasks.update_rules(second['id'],second['version'],TaskRules(**{**second['rules'],'name':'第二项合成任务'}),LOGIN)
        initial_tasks = store.list_records('tasks')
        hashes = {item['id']: hashlib.sha256((Path(config.GROUP_WORKFLOW_DATA_DIR)/'tasks'/(item['id']+'.json')).read_bytes()).hexdigest() for item in initial_tasks}
        (data / 'initial-task-hashes.json').write_text(json.dumps(hashes, indent=2), encoding='utf-8')
        (data / 'browser-fixtures.json').write_text(json.dumps({'task_id':task['id'],'other_task_id':second['id'],'batch_id':first['id'],'date':'2026-10-14'},indent=2),encoding='utf-8')
        html = subprocess.check_output(['node',str(root/'tests'/'reward_batch_lifecycle_ui.cjs'),'--browser-shell'],text=True,encoding='utf-8')
        app = FastAPI()
        app.include_router(reward_router.router)
        app.include_router(group_router.router)
        app.mount('/static', StaticFiles(directory=root/'static'), name='static')
        @app.get('/', response_class=HTMLResponse)
        async def page():
            return html

        listener = socket.socket()
        listener.bind(('127.0.0.1',0))
        listener.listen(128)
        print('Real-router synthetic browser validation: http://127.0.0.1:'+str(listener.getsockname()[1]),flush=True)
        print('Isolated DATA_DIR: '+str(data),flush=True)
        try:
            uvicorn.Server(uvicorn.Config(app,log_level='warning',access_log=False)).run(sockets=[listener])
        finally:
            listener.close()


def serve_bulk_browser_validation():
    """Real reward router in an explicitly isolated workspace, no app startup."""
    import socket
    import subprocess
    from pathlib import Path
    from contextlib import ExitStack
    import uvicorn
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse
    from fastapi.staticfiles import StaticFiles
    from app.core import config
    from app.routers import reward_batches as router

    root = Path(__file__).resolve().parents[1]
    data = Path(config.DATA_DIR).resolve()
    allowed = (root / '.verification' / 'group-reward').resolve()
    if (not data.is_relative_to(allowed) or not data.parent.name.startswith('run-')
            or config.FEISHU_LOGIN_REQUIRED or (root / '.env').exists()):
        raise RuntimeError('Requires approved isolated run directory, fake login and no .env')
    if store.list_records('sources') or store.list_records('other_rewards'):
        raise RuntimeError('Use a fresh validation directory')
    actual_connect = socket.socket.connect
    def blocked_connect(connection, address):
        if isinstance(address, tuple) and address[0] in ('127.0.0.1', '::1'):
            return actual_connect(connection, address)
        raise RuntimeError('External/model connections are disabled in browser validation')
    with ExitStack() as stack:
        stack.enter_context(patch.object(socket.socket, 'connect', blocked_connect))
        stack.enter_context(patch.object(rewards, 'read_roster_snapshot', AsyncMock(return_value=OtherRewardBulkTests().roster())))
        stack.enter_context(patch.object(router, '_current_login', AsyncMock(return_value=LOGIN)))
        store.create('sources', 'group_a', {'id': 'group_a', 'name': '测试群甲', 'revision': 1, 'enabled': True})
        html = subprocess.check_output(['node', str(root / 'tests' / 'other_rewards_bulk_ui.cjs'), '--browser-shell'], text=True, encoding='utf-8')
        app = FastAPI()
        app.include_router(router.router)
        app.mount('/static', StaticFiles(directory=root / 'static'), name='static')
        @app.get('/', response_class=HTMLResponse)
        async def page():
            return html
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(128)
        print('Bulk rewards real-router synthetic preview: http://127.0.0.1:' + str(listener.getsockname()[1]), flush=True)
        print('Isolated DATA_DIR: ' + str(data), flush=True)
        try:
            uvicorn.Server(uvicorn.Config(app, log_level='warning', access_log=False)).run(sockets=[listener])
        finally:
            listener.close()


if __name__ == '__main__' and '--serve-browser' in __import__('sys').argv:
    serve_browser_validation()
