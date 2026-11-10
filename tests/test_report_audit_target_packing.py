"""Lossless packet, task permission and semantic-vs-delivery negative controls."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from app.core import config
from app.services.report_audit_packing import admit_item, route_for, pack_tasks, batch_request, validate_snapshot, CapacityBlocked, stage_contract
from app.services.report_audit_results import bind_results, aggregate_scope
from app.services.report_audit_results import quantity_scope, exact_quantity, exact_metadata_quantity
from app.services.report_postwrite_inputs import fingerprint
from tests.test_report_audit_target_contracts import BODY, packet_fixture, validated_items, capabilities, frozen_fixture
from tests.test_report_audit_target_contracts import METADATA_BODY, metadata_packet_fixture, validated_metadata_item
from tests.test_report_audit_target_contracts import metadata_quantity_fixture, exclusive_quantity_fixture
from tests.test_report_audit_target_contracts import registration_notes_fixture, registration_fixture
from tests.test_report_audit_target_contracts import component_material_fixture
from tests.test_report_audit_target_contracts import question_definition_fixture
from tests.test_report_audit_target_contracts import representativeness_material_fixture
from app.services.report_audit_registration import STATISTICS_METADATA_REF, validate_registration, fragments, REGISTRATION_CONTRACT


class RepresentativenessMaterialPackingTests(unittest.TestCase):
    def tasks(self):
        body, packet, raw = representativeness_material_fixture()
        checked = validate_registration(raw, body, [b['id'] for b in fragments(body)], packet,
            delivered_refs=[u['ref'] for u in packet['source_units']])
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
            tasks = [admit_item(item, body, packet, '独立按各任务允许材料核验')[0][0] for item in checked['items']]
        return packet, tasks

    def test_group_and_single_player_keep_separate_permissions_in_one_shared_pool(self):
        packet, tasks = self.tasks()
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
            request = batch_request(tasks, '只按指定材料', tasks[0]['snapshot']['route'])
        payload = json.loads(request['messages'][1]['content'])
        self.assertEqual({u['ref'] for u in payload['source_pool']}, {u['ref'] for u in packet['source_units']})
        self.assertEqual(set(tasks[0]['snapshot']['allowed_source_refs']), {u['ref'] for u in packet['source_units']})
        self.assertEqual(tasks[1]['snapshot']['allowed_source_refs'], ['q2/r3'])
        self.assertEqual(tasks[0]['snapshot']['importance'], 'supplementary')
        self.assertEqual({u['ref']: u for u in tasks[0]['snapshot']['sources']},
            {u['ref']: u for u in packet['source_units'] if u['ref'] in tasks[0]['snapshot']['allowed_source_refs']})

    def test_other_task_materials_cannot_be_used_or_backfilled_after_freeze(self):
        _, tasks = self.tasks()
        task = tasks[1]
        result = {'task_id': task['id'], 'task_snapshot_hash': task['snapshot_hash'],
            'execution_status': 'completed', 'verdict': 'supported', 'risk': 'none',
            'reason': '按指定原答判断', 'source_refs': ['q1/r2'], 'precision': 'meaning',
            'suggestion': '', 'citation_issues': [], 'complete': True}
        accepted, errors = bind_results({'results': [result]}, [task])
        self.assertFalse(accepted)
        self.assertIn(task['id'], errors)
        changed = deepcopy(task)
        changed['snapshot']['sources'].append(deepcopy(tasks[0]['snapshot']['sources'][0]))
        changed['snapshot']['allowed_source_refs'].append(tasks[0]['snapshot']['sources'][0]['ref'])
        with self.assertRaises(ValueError):
            validate_snapshot(changed)


class ComponentMaterialPackingTests(unittest.TestCase):
    def test_component_links_deliver_full_opposing_answers_without_original_citation_relabel(self):
        body, packet, raw = component_material_fixture()
        before = deepcopy(raw)
        item = validate_registration(raw, body, [x['id'] for x in fragments(body)], packet,
            delivered_refs=[x['ref'] for x in packet['source_units']])['items'][0]
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
            task = admit_item(item, body, packet, '仅按固定材料独立核验')[0][0]
        snapshot = task['snapshot']
        self.assertEqual(set(snapshot['allowed_source_refs']), {'q1/r2', 'q2/r2'})
        expected = [x for x in packet['source_units'] if x['ref'] in snapshot['allowed_source_refs']]
        self.assertCountEqual(snapshot['sources'], expected)
        original_refs = {ref for x in snapshot['source_records'] if x['provenance'] == 'original_citation' for ref in x['source_refs']}
        self.assertEqual(original_refs, {'q1/r2'})
        self.assertTrue(any(x['ref'] == 'q2/r2' and '不愿' in x['original'] for x in snapshot['sources']))
        self.assertEqual(raw, before)


class ApprovedChapterNavigationPackingTests(unittest.TestCase):
    def fixture(self):
        body = '# 合成报告\n\nR2希望短局；这一点在下一节会再次出现。\n\nR3不愿继续参与。'
        raw = registration_fixture(body)
        raw['items'][0].update(target='R2希望短局',
            report_internal_links=[{'fragment_ids': ['F0003'], 'source_refs': [], 'relationship': '纯章节导航'}])
        return body, raw

    def admit(self, body, raw):
        packet = packet_fixture()
        checked = validate_registration(raw, body, [b['id'] for b in fragments(body)], packet,
            delivered_refs=[u['ref'] for u in packet['source_units']])
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
            return admit_item(checked['items'][0], body, packet, '只核固定原句和指定材料')[0][0]

    def test_navigation_keeps_original_and_association_without_borrowing_next_section_sources(self):
        body, raw = self.fixture()
        before = deepcopy(raw)
        task = self.admit(body, raw)
        snapshot = task['snapshot']
        self.assertEqual(snapshot['original'], raw['items'][0]['original'])
        self.assertEqual(snapshot['target'], 'R2希望短局')
        self.assertEqual(snapshot['allowed_source_refs'], ['q1/r2'])
        self.assertEqual([b['id'] for b in snapshot['report_context']], ['F0002'])
        self.assertTrue(any(r.get('fragment_ids') == ['F0003'] for r in snapshot['source_records']))
        self.assertEqual(raw, before)

    def test_substantive_cross_section_comparison_still_delivers_both_designated_sources_and_contexts(self):
        body = '# 合成报告\n\nR2与R3的选择不同；具体原因见下一节。\n\nR3不愿继续参与。'
        raw = registration_fixture(body)
        raw['items'][0].update(target='比较R2体验与R3参与意愿的不同', kind='comparison',
            comparison_targets=['R2体验', 'R3参与意愿'], required_source_refs=['q1/r2', 'q2/r3'],
            required_context_fragment_ids=['F0003'],
            report_internal_links=[{'fragment_ids': ['F0003'], 'source_refs': ['q2/r3'], 'relationship': '实质跨段比较的指定材料'}])
        snapshot = self.admit(body, raw)['snapshot']
        self.assertEqual(set(snapshot['allowed_source_refs']), {'q1/r2', 'q2/r3'})
        self.assertEqual({b['id'] for b in snapshot['report_context']}, {'F0002', 'F0003'})


class RegistrationInputCacheTests(unittest.TestCase):
    def setUp(self):
        from app.services import report_audit_packing as packing
        self.packing = packing
        switch = patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities())
        switch.start(); self.addCleanup(switch.stop)
        self.route = route_for('registration')

    def request(self, ids, route=None, **context):
        return self.packing.registration_request(BODY, ids, packet_fixture(), 'C规则', route or self.route,
            delivery_policy=self.packing.C_MATERIAL_DELIVERY_POLICY, **context)

    def merge(self, messages):
        first, second = [json.loads(block['text']) for block in messages[1]['content']]
        self.assertFalse(set(first) & set(second))
        return {**first, **second}

    def test_default_new_C_and_legacy_requests_are_exactly_unmarked_old_format(self):
        from app.services.report_audit_registration import REGISTRATION_FORMAT
        ids = [fragments(BODY)[0]['id']]
        request = self.request(ids)
        self.assertEqual(request['messages'], self.packing.request_messages('C规则', request['payload'], REGISTRATION_FORMAT))
        flagged = {**self.route, 'registration_input_cache': 'fixed-prefix-5m-v1'}
        legacy = self.packing.registration_request(BODY, ids, packet_fixture(), 'C规则', flagged)
        self.assertIsInstance(legacy['messages'][1]['content'], str)
        self.assertEqual(legacy['delivery_mode'], 'legacy')

    def test_opt_in_keeps_all_fields_and_full_sources_exactly_after_wire_decode(self):
        from app.services.report_audit_registration import decode_registration_sources
        ids = [fragments(BODY)[0]['id']]; default = self.request(ids)
        flagged = self.request(ids, {**self.route, 'registration_input_cache': 'fixed-prefix-5m-v1'})
        self.assertEqual(flagged['payload'], default['payload'])
        self.assertEqual(self.merge(flagged['messages']), json.loads(default['messages'][1]['content']))
        self.assertEqual(decode_registration_sources(self.merge(flagged['messages'])), default['payload']['source_units'])
        self.assertEqual(flagged['messages'][1]['content'][0]['cache_control'], {'type': 'ephemeral'})
        self.assertNotIn('cache_control', flagged['messages'][1]['content'][1])

    def test_fixed_prefix_is_identical_across_different_owners_but_scope_is_dynamic(self):
        route = {**self.route, 'registration_input_cache': 'fixed-prefix-5m-v1'}
        blocks = fragments(BODY); a = self.request([blocks[0]['id']], route); b = self.request([blocks[-1]['id']], route)
        self.assertEqual(a['messages'][1]['content'][0], b['messages'][1]['content'][0])
        self.assertNotEqual(a['messages'][1]['content'][1], b['messages'][1]['content'][1])
        self.assertEqual(self.merge(a['messages'])['owner_fragment_ids'], [blocks[0]['id']])

    def test_unknown_fields_false_zero_null_and_feedback_stay_dynamic_without_mutation(self):
        from app.services.report_audit_registration import REGISTRATION_FORMAT
        payload = self.request([fragments(BODY)[0]['id']])['payload']
        payload.update(future_field={'null': None, 'false': False, 'zero': 0}, previous_registration={'platform_feedback': [{'reason': '未接受'}]})
        before = deepcopy(payload); route = {**self.route, 'registration_input_cache': 'fixed-prefix-5m-v1'}
        messages = self.packing._registration_messages('C规则', payload, route)
        self.assertEqual(self.merge(messages), json.loads(self.packing.request_messages('C规则', payload, REGISTRATION_FORMAT)[1]['content']))
        self.assertEqual(payload, before)
        dynamic = json.loads(messages[1]['content'][1]['text'])
        self.assertEqual(dynamic['future_field'], payload['future_field'])
        self.assertEqual(dynamic['previous_registration'], payload['previous_registration'])

    def test_route_hash_changes_only_opted_in_C_and_semantic_contracts_are_unchanged(self):
        configured = json.loads(capabilities()); before = {p: route_for(p) for p in configured}; contracts = {p: stage_contract(p) for p in configured}
        configured['registration']['registration_input_cache'] = 'fixed-prefix-5m-v1'
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', json.dumps(configured)):
            after = {p: route_for(p) for p in configured}
        self.assertNotEqual(before['registration']['configuration_hash'], after['registration']['configuration_hash'])
        self.assertEqual({p:v for p,v in before.items() if p!='registration'}, {p:v for p,v in after.items() if p!='registration'})
        self.assertEqual(contracts, {p: stage_contract(p) for p in configured})

    def test_invalid_or_A_B_cache_configuration_is_blocked(self):
        for phase, value in [('registration', '1h'), ('registration', True), ('registration', None),
                             ('meaning', 'fixed-prefix-5m-v1'), ('scope', 'fixed-prefix-5m-v1'), ('supplement', 'fixed-prefix-5m-v1')]:
            configured = json.loads(capabilities()); configured[phase]['registration_input_cache'] = value
            with self.subTest(phase=phase,value=value), patch.object(config, 'REPORT_AUDIT_CAPABILITIES', json.dumps(configured)), self.assertRaisesRegex(CapacityBlocked,'固定材料缓存'):
                route_for(phase)

    def test_non_messages_cache_mode_and_direct_invalid_builder_are_blocked(self):
        route = {**self.route, 'protocol': 'chat', 'registration_input_cache': 'fixed-prefix-5m-v1'}
        with self.assertRaisesRegex(CapacityBlocked, '固定材料缓存'):
            self.request([fragments(BODY)[0]['id']], route)

    def test_saved_wire_reconstruction_reads_both_old_and_new_requests_exactly(self):
        default = self.request([fragments(BODY)[0]['id']]); route = {**self.route, 'registration_input_cache': 'fixed-prefix-5m-v1'}
        flagged = self.request([fragments(BODY)[0]['id']], route)
        expected = json.loads(default['messages'][1]['content'])
        self.assertEqual(self.packing.registration_request_payload(default['messages'], self.route), expected)
        self.assertEqual(self.packing.registration_request_payload(default['messages'], {}), expected)
        self.assertEqual(self.packing.registration_request_payload(flagged['messages'], route), expected)

    def test_corrupt_saved_blocks_never_overwrite_duplicate_fields_or_drop_unknown_content(self):
        route = {**self.route, 'registration_input_cache': 'fixed-prefix-5m-v1'}
        request = self.request([fragments(BODY)[0]['id']], route)
        for damage in ('duplicate', 'missing_marker', 'third_block', 'dynamic_marker', 'bad_json', 'list_root'):
            messages = deepcopy(request['messages']); blocks = messages[1]['content']
            if damage == 'duplicate':
                value = json.loads(blocks[1]['text']); value['body_hash'] = json.loads(blocks[0]['text'])['body_hash']; blocks[1]['text'] = json.dumps(value)
            elif damage == 'missing_marker': blocks[0].pop('cache_control')
            elif damage == 'third_block': blocks.append({'type':'text','text':'{}'})
            elif damage == 'dynamic_marker': blocks[1]['cache_control']={'type':'ephemeral'}
            elif damage == 'bad_json': blocks[0]['text']='{'
            else: blocks[0]['text']='[]'
            with self.subTest(damage=damage), self.assertRaises(ValueError):
                self.packing.registration_request_payload(messages, route)

    def test_new_saved_blocks_cannot_be_interpreted_under_an_unflagged_old_route(self):
        flagged = self.request([fragments(BODY)[0]['id']], {**self.route,'registration_input_cache':'fixed-prefix-5m-v1'})
        with self.assertRaisesRegex(ValueError,'原路由'):
            self.packing.registration_request_payload(flagged['messages'], self.route)


class RegistrationExecutionWindowTests(unittest.TestCase):
    def setUp(self):
        self.configured = json.loads(capabilities())
        limit = patch.object(config, 'REPORT_AUDIT_REGISTRATION_CALL_SECONDS_MAX', 1800, create=True)
        limit.start()
        self.addCleanup(limit.stop)

    def test_absent_C_window_keeps_legacy_routes_byte_for_byte(self):
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', json.dumps(self.configured)):
            for phase in ('registration', 'supplement', 'meaning', 'scope'):
                expected = deepcopy(self.configured[phase])
                expected['configuration_hash'] = fingerprint(expected)
                self.assertEqual(route_for(phase), expected)

    def test_C_window_changes_only_registration_route_not_A_B_or_requests(self):
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', json.dumps(self.configured)):
            before = {phase: route_for(phase) for phase in self.configured}
        self.configured['registration']['call_seconds'] = 1800
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', json.dumps(self.configured)):
            after = {phase: route_for(phase) for phase in self.configured}
        self.assertEqual(after['registration']['call_seconds'], 1800)
        self.assertNotEqual(after['registration']['configuration_hash'], before['registration']['configuration_hash'])
        self.assertEqual({k: v for k, v in after.items() if k != 'registration'},
                         {k: v for k, v in before.items() if k != 'registration'})

    def test_C_window_rejects_invalid_or_over_limit_values(self):
        for value in (True, False, 0, -1, 1.5, '1800', 1801):
            with self.subTest(value=value):
                self.configured['registration']['call_seconds'] = value
                with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', json.dumps(self.configured)), \
                     self.assertRaisesRegex(CapacityBlocked, '登记.*时限'):
                    route_for('registration')

    def test_explicit_C_window_cannot_be_silently_used_by_A_or_B(self):
        for phase in ('supplement', 'meaning', 'scope'):
            configured = deepcopy(self.configured)
            configured[phase]['call_seconds'] = 1800
            with self.subTest(phase=phase), patch.object(config, 'REPORT_AUDIT_CAPABILITIES', json.dumps(configured)), \
                 self.assertRaisesRegex(CapacityBlocked, '仅登记'):
                route_for(phase)


class DeclaredNecessarySupportPackingTests(unittest.TestCase):
    def setUp(self):
        switch = patch.object(config, "REPORT_AUDIT_CAPABILITIES", capabilities())
        switch.start()
        self.addCleanup(switch.stop)
        self.main, self.support = validated_items()
        self.support["supports_core_ids"] = [self.main["item_id"]]

    def test_explicit_support_sources_and_context_are_included_without_changing_C_or_packet(self):
        packet = packet_fixture()
        before = deepcopy((self.main, self.support, packet))
        tasks, _ = admit_item(self.main, BODY, packet, "规则", registration_prerequisites=[self.support])
        snapshot = tasks[0]["snapshot"]
        self.assertEqual(set(snapshot["allowed_source_refs"]), {"q1/r2", "q2/r3"})
        self.assertEqual({block["id"] for block in snapshot["report_context"]}, {"F0002", "F0003"})
        self.assertEqual({q["key"] for q in snapshot["questions"]}, {"1", "2"})
        self.assertEqual(snapshot["source_records"][0], self.main["source_records"][0])
        self.assertEqual(snapshot["source_records"][-1]["provenance"], "report_internal_link")
        self.assertEqual(snapshot["registration_necessary_support"][0]["id"], self.support["id"])
        self.assertEqual((self.main, self.support, packet), before)
        validate_snapshot(tasks[0])

    def test_no_declared_support_is_byte_identical_and_does_not_append_background(self):
        old = admit_item(self.main, BODY, packet_fixture(), "规则")[0][0]
        explicit_empty = admit_item(self.main, BODY, packet_fixture(), "规则", registration_prerequisites=[])[0][0]
        self.assertEqual(explicit_empty, old)
        self.assertEqual(old["snapshot"]["allowed_source_refs"], ["q1/r2"])
        self.assertNotIn("registration_necessary_support", old["snapshot"])
        background = deepcopy(self.support)
        background["supports_core_ids"] = []
        with self.assertRaisesRegex(ValueError, "一般背景"):
            admit_item(self.main, BODY, packet_fixture(), "规则", registration_prerequisites=[background])

    def test_incomplete_or_missing_support_material_is_not_frozen(self):
        for change in ({"context_complete": False}, {"required_source_refs": ["q2/r999"]},
                       {"gaps": [{"kind": "source_unlocated", "blocks": "all", "detail": "必要原答未取得"}]}):
            with self.subTest(change=change):
                support = {**deepcopy(self.support), **change}
                with self.assertRaises(ValueError):
                    admit_item(self.main, BODY, packet_fixture(), "规则", registration_prerequisites=[support])
                self.assertNotIn("frozen_at", self.main)

    def test_foreign_or_duplicate_support_identity_is_rejected(self):
        for supports in ([{**deepcopy(self.support), "body_hash": "foreign"}],
                         [deepcopy(self.support), deepcopy(self.support)]):
            with self.subTest(supports=supports), self.assertRaisesRegex(ValueError, "登记身份"):
                admit_item(self.main, BODY, packet_fixture(), "规则", registration_prerequisites=supports)

    def test_needed_material_cannot_be_truncated_to_fit(self):
        packet = packet_fixture()
        unit = next(u for u in packet["source_units"] if u["ref"] == "q2/r3")
        unit["original"] = "必要的完整原答不可裁剪。" * 30000
        admit_item(self.main, BODY, packet, "规则")  # This direct-only task still fits.
        with self.assertRaises(CapacityBlocked):
            admit_item(self.main, BODY, packet, "规则", registration_prerequisites=[self.support])
        self.assertEqual(len(unit["original"]), len("必要的完整原答不可裁剪。") * 30000)

    def test_frozen_task_cannot_be_replaced_by_new_support_material(self):
        task = admit_item(self.main, BODY, packet_fixture(), "规则")[0][0]
        before = deepcopy(task)
        self.main.update(frozen_at="fixed", frozen_task_ids=[task["id"]])
        with self.assertRaisesRegex(ValueError, "已冻结"):
            admit_item(self.main, BODY, packet_fixture(), "规则", registration_prerequisites=[self.support])
        self.assertEqual(task, before)


class InitialMaterialPackingTests(unittest.TestCase):
    def request(self, packet, *, previous=None, route=None, delivery_policy='complete-if-fit-v1'):
        from app.services.report_audit_packing import registration_request
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
            return registration_request('# 报告\n\n玩家认可玩法。', ['F0002'], packet, 'C登记', route or route_for('registration'),
                                        delivery_policy=delivery_policy, previous=previous)

    def test_first_C_without_player_ids_receives_every_full_raw_answer_when_it_fits(self):
        from app.services.report_audit_registration import registration_sources, decode_registration_sources, decode_registration_context
        packet = packet_fixture(); before = deepcopy(packet)
        request = self.request(packet)
        self.assertEqual(request['delivery_mode'], 'all_frozen_sources')
        payload = decode_registration_context(json.loads(request['messages'][1]['content']))
        self.assertEqual(decode_registration_sources(payload), registration_sources(packet))
        self.assertEqual(packet, before)
        self.assertNotIn('context_requests', payload)

    def test_legacy_delivery_has_exactly_the_previous_request_and_no_new_notice(self):
        from app.services.report_audit_registration import registration_payload, REGISTRATION_FORMAT
        from app.services.report_audit_packing import request_messages
        packet = packet_fixture()
        old = registration_payload('# 报告\n\n玩家认可玩法。', ['F0002'], packet, previous=None)
        request = self.request(packet, delivery_policy=None)
        self.assertEqual(request['delivery_mode'], 'legacy')
        self.assertEqual(request['payload'], old)
        self.assertEqual(request['messages'], request_messages('C登记', old, REGISTRATION_FORMAT))

    def test_capacity_fallback_retains_C_declared_material_and_rejection_feedback(self):
        from app.services.report_audit_packing import measure
        packet = packet_fixture(); packet['source_units'][-1]['original'] = '完整未选原答' * 30000
        previous = {'items':[{'item_id':'C1','required_source_refs':['q2/r3','unknown-ref']}],
                    'platform_feedback':[{'reason':'原引用不是连续原文','accepted':False}]}
        before = deepcopy(previous)
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
            route = route_for('registration')
        request = self.request(packet, previous=previous, route=route)
        self.assertEqual(request['delivery_mode'], 'selected_complete_units')
        self.assertIn('q2/r3', [u['ref'] for u in request['payload']['source_units']])
        self.assertNotIn('unknown-ref', [u['ref'] for u in request['payload']['source_units']])
        self.assertEqual(request['payload']['previous_registration'], before)
        self.assertEqual(previous, before)
        self.assertLessEqual(measure(request['messages'],route)['required'], route['context_tokens'])
        # The exact required unit cannot be shortened merely to fit the route.
        needed = next(u for u in packet['source_units'] if u['ref']=='q2/r3')
        needed['original']='必要原答不可删' * 30000
        oversized = self.request(packet, previous=previous, route=route)
        self.assertEqual(next(u for u in oversized['payload']['source_units'] if u['ref']=='q2/r3'), needed)
        with self.assertRaises(CapacityBlocked):measure(oversized['messages'],route)

    def test_same_parent_can_fall_back_after_readonly_context_grows(self):
        packet = packet_fixture(); packet['source_units'][-1]['original']='原答' * 8000
        first = self.request(packet)
        self.assertEqual(first['delivery_mode'], 'all_frozen_sources')
        previous = {'items':[{'item_id':'C1','required_source_refs':['@question/1'], 'original':'原句', 'target':'目标'}],
                    'platform_feedback':[{'reason':'明确反馈'+('内容' * 9000)}]}
        later = self.request(packet, previous=previous)
        self.assertEqual(later['delivery_mode'], 'selected_complete_units')
        delivered={u['ref'] for u in later['payload']['source_units']}
        self.assertTrue({'q1/r2','q1/r3','q1/r4'} <= delivered)
        self.assertEqual(later['payload']['previous_registration'],previous)

    def test_rejected_draft_material_requires_exact_parent_body_and_candidate_identity(self):
        body='# 报告\n\n玩家认可玩法。'
        packet=packet_fixture();packet['source_units'][-1]['original']='未指定原答' * 30000
        candidate={'registration_contract':REGISTRATION_CONTRACT,'items':[{
            'item_id':'C1','original':'玩家认可玩法。','required_source_refs':['q2/r3']}]}
        owner=['F0002']
        feedback={'stage':'registration_validation','accepted':False,'body_hash':fingerprint(body),
                  'owner_fragment_ids':owner,'registration_batch_id':fingerprint(owner)[:24],
                  'candidate':candidate,'candidate_hash':fingerprint(candidate),'reason':'原引用不属于正文'}
        previous={'items':[],'platform_feedback':[feedback]}
        good=self.request(packet,previous=previous)
        self.assertIn('q2/r3',[u['ref'] for u in good['payload']['source_units']])
        self.assertEqual(good['payload']['previous_registration'],previous)
        for field in ('body_hash','candidate_hash','owner_fragment_ids'):
            bad=deepcopy(previous);bad['platform_feedback'][0][field]=['F0003'] if field=='owner_fragment_ids' else 'wrong'
            request=self.request(packet,previous=bad)
            self.assertNotIn('q2/r3',[u['ref'] for u in request['payload']['source_units']])


class CommonPlayValueBoundaryTests(unittest.TestCase):
    def test_reason_source_list_guidance_preserves_material_and_only_changes_meaning_contract(self):
        from app.services import report_audit_packing as packing
        marker = 'reason明确引用某位玩家的一段原答作为判断依据时'
        previous = '\n'.join(line for line in packing.MEANING_RESULT_RULES.split('\n') if not line.startswith(marker))
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
            with patch.object(packing, 'MEANING_RESULT_RULES', previous):
                old_task = admit_item(validated_items()[0], BODY, packet_fixture(), 'B')[0][0]
                old_contracts = {phase: stage_contract(phase) for phase in ('registration', 'supplement', 'meaning', 'scope')}
            before = deepcopy(old_task)
            self.assertNotEqual(stage_contract('meaning'), old_contracts['meaning'])
            for phase in ('registration', 'supplement', 'scope'):
                self.assertEqual(stage_contract(phase), old_contracts[phase])
            validate_snapshot(old_task)
            with self.assertRaisesRegex(CapacityBlocked, '固定任务不兼容'):
                batch_request([old_task], 'B', route_for('meaning'))
            self.assertEqual(old_task, before)
            task = admit_item(validated_items()[0], BODY, packet_fixture(), 'B')[0][0]
            fixed = deepcopy(task)
            request = batch_request([task], 'B', route_for('meaning'))
        instruction = request['messages'][0]['content']
        self.assertIn('source_refs须同时列出该段原答的实际ref', instruction)
        self.assertIn('不凭玩家编号猜题', instruction)
        self.assertIn('不为满足来源清单删去影响判断的必要依据', instruction)
        self.assertNotIn(marker, packing.result_format('scope'))
        self.assertEqual(task, fixed)
        pool = json.loads(request['messages'][1]['content'])['source_pool']
        self.assertEqual({r['ref']: r for r in pool}, {r['ref']: r for r in task['snapshot']['sources']})

    def test_source_provenance_rule_change_blocks_old_packets_without_editing_them(self):
        from app.services import report_audit_packing as packing
        marker = '填写citation_issues前独立对照固定original'
        old_format = '\n'.join(line for line in packing.RESULT_FORMAT.split('\n') if not line.startswith(marker))
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
            with patch.object(packing, 'RESULT_FORMAT', old_format):
                task = packing.admit_item(validated_items()[0], BODY, packet_fixture(), 'B')[0][0]
                old_meaning = packing.stage_contract('meaning')
                old_scope = packing.stage_contract('scope')
            before = deepcopy(task)
            self.assertNotEqual(packing.stage_contract('meaning'), old_meaning)
            self.assertNotEqual(packing.stage_contract('scope'), old_scope)
            packing.validate_snapshot(task)
            with self.assertRaisesRegex(CapacityBlocked, '固定任务不兼容'):
                packing.batch_request([task], 'B', route_for('meaning'))
            self.assertEqual(task, before)

    def test_author_summary_and_C_citation_label_reach_B_as_distinct_immutable_inputs(self):
        body = '# 概括\n\n归纳来看，偏好理由主要有三类。'
        raw = registration_fixture(body)
        raw['items'][0].update(original_citations=[{'raw_citation': '归纳来看，偏好理由主要有三类。',
            'source_refs': ['q1/r2']}], required_source_refs=['q1/r2'])
        item = validate_registration(raw, body, [r['id'] for r in fragments(body)], packet_fixture(),
            delivered_refs=[s['ref'] for s in packet_fixture()['source_units']])['items'][0]
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
            task = admit_item(item, body, packet_fixture(), 'B')[0][0]
            before = deepcopy(task)
            request = batch_request([task], 'B', route_for('meaning'))
        # Preserving a label is not proof that it is a real original citation.
        self.assertEqual(task['snapshot']['source_records'][0]['provenance'], 'original_citation')
        self.assertEqual(task['snapshot']['original'], raw['items'][0]['original'])
        self.assertIn('C把记录标为original_citation不构成正文实有该引用的证据', request['messages'][0]['content'])
        self.assertIn('该玩家', request['messages'][0]['content'])
        self.assertEqual(task, before)

    def test_meaning_rule_does_not_add_distinct_functions_and_keeps_explicit_attribution_checks(self):
        from app.services.report_audit_packing import result_format
        meaning=result_format('meaning');scope=result_format('scope')
        self.assertIn('按“两种模式都有游玩价值”理解',meaning)
        self.assertIn('仍须由指定材料支持原句实际声明的价值',meaning)
        self.assertIn('正文明确不同用途、特定功能归属或逐人直接陈述时，仍按实际声明核验',meaning)
        self.assertNotIn('按“两种模式都有游玩价值”理解',scope)

    def test_new_meaning_boundary_changes_only_meaning_contract_not_fixed_old_tasks(self):
        from app.services import report_audit_packing as packing
        with patch.object(config,'REPORT_AUDIT_CAPABILITIES',capabilities()):
            current_scope=packing.stage_contract('scope');current_C=packing.stage_contract('registration')
            new_rules=packing.MEANING_RESULT_RULES
            marker='“两种模式各有用处”等共同价值概括'
            old_rules='\n'.join(line for line in new_rules.split('\n') if not line.startswith(marker))
            with patch.object(packing,'MEANING_RESULT_RULES',old_rules):
                old_meaning=packing.stage_contract('meaning')
                task=packing.admit_item(validated_items()[0],BODY,packet_fixture(),'B')[0][0]
            before=deepcopy(task)
            self.assertNotEqual(packing.stage_contract('meaning'),old_meaning)
            self.assertEqual(packing.stage_contract('scope'),current_scope)
            self.assertEqual(packing.stage_contract('registration'),current_C)
            packing.validate_snapshot(task)
            self.assertEqual(task,before)
            self.assertEqual(task['snapshot']['stage_contract_hash'],old_meaning)


def result_row(task, *, verdict="supported", risk="none"):
    snapshot = task["snapshot"]
    return {"task_id": task["id"], "task_snapshot_hash": task["snapshot_hash"], "execution_status": "completed",
            "verdict": verdict, "risk": risk, "reason": "合成材料明确对应原句", "source_refs": snapshot["allowed_source_refs"],
            "precision": snapshot["precision"], "citation_issues": [], "suggestion": "", "interval": None, "comparison_intervals": []}


def _B04_scope_tasks(interval, comparison_interval=None, *, scope="多数"):
    packet = packet_fixture()
    template = deepcopy(packet['source_units'][0])
    packet['players'] = [f'P{row:05d}' for row in range(2, 12)]
    packet['source_units'] = [{**deepcopy(template), 'ref': f'q1/r{row}',
        'player': f'P{row:05d}', 'source_row': row} for row in range(2, 12)]
    item = validated_items()[0]
    item['quantity'] = {'question_keys': ['1'], 'mode': 'subjective', 'count_method': 'semantic',
        'population': 'all', 'predicate': '明确认可', 'scope_text': scope, 'group': None,
        'reported_count': None, 'comparison_targets': ['另一观点'] if comparison_interval is not None else []}
    tasks = [task for task in admit_item(item, BODY, packet, '固定范围规则')[0]
             if task['snapshot']['stage'] == 'scope']
    remaining = list(interval)
    comparison_remaining = list(comparison_interval) if comparison_interval is not None else None
    for task in tasks:
        size = len(task['snapshot']['players'])
        row = result_row(task)
        row['interval'] = [min(value, size) for value in remaining]
        remaining = [value - part for value, part in zip(remaining, row['interval'])]
        if comparison_remaining is not None:
            bounds = [min(value, size) for value in comparison_remaining]
            comparison_remaining = [value - part for value, part in zip(comparison_remaining, bounds)]
            row['comparison_intervals'] = [{'target': '另一观点', 'interval': bounds}]
        accepted, errors = bind_results({'results': [row]}, [task])
        if errors:
            raise AssertionError(errors)
        task['result'] = accepted[task['id']]
    if any(remaining) or (comparison_remaining is not None and any(comparison_remaining)):
        raise AssertionError('synthetic intervals exceed complete population')
    return tasks


class ScopeComparisonConservativeTests(unittest.TestCase):
    def setUp(self):
        switch = patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities())
        switch.start()
        self.addCleanup(switch.stop)

    def test_B04_range_and_comparison_all_nine_combinations(self):
        intervals = {'supported': [6, 8], 'issue': [2, 4], 'uncertain': [4, 6]}
        for range_verdict, interval in intervals.items():
            comparison_intervals = {'supported': [0, 0], 'issue': [10, 10],
                                    'uncertain': [sum(interval) // 2] * 2}
            for comparison_verdict, comparison_interval in comparison_intervals.items():
                with self.subTest(range=range_verdict, comparison=comparison_verdict):
                    tasks = _B04_scope_tasks(interval, comparison_interval)
                    before = deepcopy(tasks)
                    result = aggregate_scope(tasks)
                    expected = ('issue' if 'issue' in (range_verdict, comparison_verdict) else
                                'uncertain' if 'uncertain' in (range_verdict, comparison_verdict) else 'supported')
                    self.assertEqual(result['verdict'], expected)
                    self.assertEqual(result['range_result']['verdict'], range_verdict)
                    self.assertEqual(result['comparison_result']['verdict'], comparison_verdict)
                    self.assertIn(result['range_result']['reason'], result['reason'])
                    self.assertIn(result['comparison_result']['reason'], result['reason'])
                    self.assertEqual(result['interval'], interval)
                    self.assertEqual(result['denominator'], 10)
                    self.assertEqual(tasks, before, 'aggregation must not rewrite frozen tasks or B receipts')

    def test_B04_original_absolute_majority_probe_stays_issue_with_supported_comparison(self):
        result = aggregate_scope(_B04_scope_tasks([2, 4], [0, 0], scope='绝大多数'))
        self.assertEqual(result['verdict'], 'issue')
        self.assertEqual(result['range_result']['verdict'], 'issue')
        self.assertEqual(result['comparison_result']['verdict'], 'supported')

    def test_B04_without_comparison_preserves_range_verdict_and_note(self):
        for interval, expected in (([6, 8], 'supported'), ([2, 4], 'issue'), ([4, 6], 'uncertain')):
            with self.subTest(interval=interval):
                result = aggregate_scope(_B04_scope_tasks(interval))
                self.assertEqual(result['verdict'], expected)
                self.assertEqual(result['range_result']['verdict'], expected)
                self.assertIsNone(result['comparison_result'])
                self.assertIn('不代表精确人数已验证', result['reason'])


class SupportedResultEvidenceTests(unittest.TestCase):
    def setUp(self):
        switch = patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities())
        switch.start()
        self.addCleanup(switch.stop)
        self.tasks = [admit_item(item, BODY, packet_fixture(), '固定B规则')[0][0] for item in validated_items()]

    def test_B07_supported_and_inference_without_refs_are_rejected(self):
        task = self.tasks[0]
        before = deepcopy(task)
        self.assertTrue(task['snapshot']['allowed_source_refs'])
        for verdict in ('supported', 'inference'):
            with self.subTest(verdict=verdict):
                row = result_row(task, verdict=verdict)
                row['source_refs'] = []
                accepted, errors = bind_results({'results': [row]}, [task])
                self.assertFalse(accepted)
                self.assertIn('缺指定材料依据', errors[task['id']])
        self.assertEqual(task, before)

    def test_B07_allowed_refs_preserve_supported_and_inference(self):
        task = self.tasks[0]
        for verdict in ('supported', 'inference'):
            with self.subTest(verdict=verdict):
                row = result_row(task, verdict=verdict)
                accepted, errors = bind_results({'results': [row]}, [task])
                self.assertFalse(errors)
                self.assertEqual(accepted[task['id']]['verdict'], verdict)
                self.assertEqual(accepted[task['id']]['source_refs'], task['snapshot']['allowed_source_refs'])

    def test_B07_out_of_scope_reference_does_not_satisfy_support_requirement(self):
        task = self.tasks[0]
        for verdict in ('supported', 'inference'):
            with self.subTest(verdict=verdict):
                row = result_row(task, verdict=verdict)
                row['source_refs'] = ['q99/r999']
                accepted, errors = bind_results({'results': [row]}, [task])
                self.assertFalse(accepted)
                self.assertIn('允许范围外', errors[task['id']])

    def test_B07_empty_ref_row_does_not_discard_independent_valid_row(self):
        bad, good = [result_row(task) for task in self.tasks]
        bad['source_refs'] = []
        accepted, errors = bind_results({'results': [bad, good]}, self.tasks)
        self.assertEqual(set(accepted), {good['task_id']})
        self.assertEqual(set(errors), {bad['task_id']})

    def test_B07_scope_support_also_requires_allowed_evidence(self):
        task = _B04_scope_tasks([6, 8], [0, 0])[0]
        for verdict in ('supported', 'inference'):
            with self.subTest(verdict=verdict):
                row = result_row(task, verdict=verdict)
                row.update(source_refs=[], interval=[0, len(task['snapshot']['players'])],
                           comparison_intervals=[{'target': '另一观点', 'interval': [0, 0]}])
                accepted, errors = bind_results({'results': [row]}, [task])
                self.assertFalse(accepted)
                self.assertIn('缺指定材料依据', errors[task['id']])

    def test_B07_does_not_require_support_receipt_for_ambiguity_or_missing_material(self):
        task = self.tasks[0]
        ambiguous = result_row(task, verdict='uncertain')
        ambiguous['source_refs'] = []
        missing = deepcopy(ambiguous)
        missing.update(execution_status='unverifiable', verdict=None, risk=None,
                       missing_context='合成必要背景未提供')
        for row in (ambiguous, missing):
            with self.subTest(status=row['execution_status']):
                accepted, errors = bind_results({'results': [row]}, [task])
                self.assertFalse(errors)
                self.assertIn(task['id'], accepted)

    def test_B07_pure_python_quantity_does_not_enter_B_receipt_validation(self):
        task = {'id': 'synthetic-python-count', 'question_keys': ['1'], 'mode': 'objective',
                'count_method': 'nonempty', 'population': 'all', 'group': None,
                'reported_count': 3, 'operation': 'count'}
        packet = packet_fixture()
        players, units = quantity_scope(task, packet)
        with patch('app.services.report_audit_results.bind_results', side_effect=AssertionError('Python count must not ask B')):
            result = exact_quantity(task, packet, players, units)
        self.assertEqual(result['count'], 3)
        self.assertTrue(result['complete'])
        self.assertEqual(result['issues'], [])


def _B08_delivery_fixture(*, omitted=True, compact=False):
    packet = packet_fixture()
    for unit in packet['source_units']:
        unit['column_index'] = int(unit['question_key']) - 1
    frozen = frozen_fixture()
    frozen.update(postwrite_packet=packet, packet_fingerprint=fingerprint(packet))
    task = admit_item(validated_items()[0], BODY, packet, '固定B规则')[0][0]
    request = batch_request([task], '固定B规则', task['snapshot']['route'])['messages']
    payload = json.loads(request[1]['content'])
    if omitted:
        payload['source_pool'] = [deepcopy(packet['source_units'][-1])]
    if compact:
        from app.services.report_audit_registration import SOURCE_ROW_COLUMNS, SOURCE_ROW_FORMAT
        # The production encoder skips compact form for tiny pools when it
        # costs more bytes. Construct that valid wire form explicitly here.
        units = payload['source_pool']
        payload.update(source_pool=[[unit[column] if column != 'question_ref' else 'Q0'
            for column in SOURCE_ROW_COLUMNS] for unit in units], source_pool_format=SOURCE_ROW_FORMAT,
            source_pool_columns=SOURCE_ROW_COLUMNS.copy(), source_pool_question_contexts={'Q0': deepcopy(units[0]['question'])})
    request[1]['content'] = json.dumps(payload, ensure_ascii=False)
    call = {'logical_id': 'synthetic-B08-delivery', 'collection': 'tasks', 'parent_ids': [task['id']],
            'state': 'received', 'request': request, 'request_hash': fingerprint(request),
            'transport_completion': {'verified': True}}
    return {'frozen': frozen, 'tasks': {task['id']: task}, 'calls': [call]}, task


class UnverifiableReceiptTests(unittest.TestCase):
    def setUp(self):
        switch = patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities())
        switch.start()
        self.addCleanup(switch.stop)
        self.task = admit_item(validated_items()[0], BODY, packet_fixture(), 'B')[0][0]

    def missing_row(self, task=None):
        row = result_row(task or self.task)
        row.update(execution_status='unverifiable', verdict=None, risk=None,
                   missing_context='合成：必要跨题背景不足')
        return row

    def test_B08_unverifiable_keeps_valid_citation_issue_and_missing_context(self):
        row = self.missing_row()
        row['citation_issues'] = [{'source_refs': ['q1/r2'], 'reason': '合成原引用归属问题'}]
        before = deepcopy(row)
        accepted, errors = bind_results({'results': [row]}, [self.task])
        self.assertFalse(errors)
        self.assertEqual(accepted[self.task['id']]['citation_issues'], row['citation_issues'])
        self.assertEqual(accepted[self.task['id']]['missing_context'], row['missing_context'])
        self.assertFalse(accepted[self.task['id']]['delivery_defect'])
        self.assertTrue(accepted[self.task['id']]['material_gap'])
        self.assertEqual(row, before)

    def test_B08_unverifiable_citation_issues_use_normal_validation(self):
        for citation in ([True], [{'source_refs': ['q2/r3'], 'reason': 'not an original citation'}],
                         [{'source_refs': [], 'reason': 'empty'}], [{'source_refs': ['q1/r2']} ]):
            with self.subTest(citation=citation):
                row = self.missing_row()
                row['citation_issues'] = citation
                accepted, errors = bind_results({'results': [row]}, [self.task])
                self.assertFalse(accepted)
                self.assertIn(self.task['id'], errors)
        row = self.missing_row()
        row.update(source_refs=[], citation_issues=[{'source_refs': ['q1/r2'], 'reason': '合成错引'}])
        accepted, errors = bind_results({'results': [row]}, [self.task])
        self.assertFalse(accepted)
        self.assertIn('缺少本任务指定材料依据', errors[self.task['id']])

    def test_B08_model_cannot_declare_platform_delivery_defect_without_proof(self):
        row = self.missing_row()
        row.update(delivery_defect=True, missing_context='合成：冻结材料中没有的背景')
        accepted, errors = bind_results({'results': [row]}, [self.task])
        self.assertFalse(errors)
        result = accepted[self.task['id']]
        self.assertFalse(result['delivery_defect'])
        self.assertTrue(result['material_gap'])
        self.assertNotIn('delivery_evidence', result)

    def test_B08_frozen_source_omitted_from_recorded_delivery_is_proven_defect(self):
        from app.services import report_audit_jobs as jobs
        job, task = _B08_delivery_fixture()
        before = deepcopy(job)
        evidence = jobs._b_delivery_evidence(job, [task['id']])
        accepted, errors = bind_results({'results': [self.missing_row(task)]}, [task], delivery_evidence=evidence)
        self.assertFalse(errors)
        result = accepted[task['id']]
        self.assertTrue(result['delivery_defect'])
        self.assertFalse(result['material_gap'])
        self.assertEqual(result['delivery_evidence']['missing_source_refs'], task['snapshot']['allowed_source_refs'])
        self.assertEqual(result['delivery_evidence']['request_hash'], job['calls'][0]['request_hash'])
        self.assertEqual(job, before)

    def test_B08_full_delivery_and_absent_frozen_material_do_not_prove_omission(self):
        from app.services import report_audit_jobs as jobs
        for missing_in_catalog in (False, True):
            with self.subTest(missing_in_catalog=missing_in_catalog):
                job, task = _B08_delivery_fixture(omitted=missing_in_catalog)
                if missing_in_catalog:
                    packet = job['frozen']['postwrite_packet']
                    packet['source_units'] = [u for u in packet['source_units'] if u['ref'] not in task['snapshot']['allowed_source_refs']]
                    job['frozen']['packet_fingerprint'] = fingerprint(packet)
                self.assertFalse(jobs._b_delivery_evidence(job, [task['id']]))

    def test_B08_untrusted_or_wrong_task_delivery_record_is_not_proof(self):
        from app.services import report_audit_jobs as jobs
        for kind in ('request_hash', 'task_hash', 'changed_original', 'wrong_protocol', 'unverified', 'duplicate_source'):
            with self.subTest(kind=kind):
                job, task = _B08_delivery_fixture()
                call = job['calls'][0]
                if kind == 'request_hash':
                    call['request_hash'] = 'wrong'
                elif kind == 'unverified':
                    call['transport_completion']['verified'] = False
                else:
                    payload = json.loads(call['request'][1]['content'])
                    if kind == 'task_hash':
                        payload['tasks'][0]['task_snapshot_hash'] = 'wrong'
                    elif kind == 'changed_original':
                        payload['tasks'][0]['original'] = 'synthetic wrong original'
                    elif kind == 'wrong_protocol':
                        payload['protocol'] = 'synthetic-wrong-protocol'
                    else:
                        payload['source_pool'].append(deepcopy(payload['source_pool'][0]))
                    call['request'][1]['content'] = json.dumps(payload)
                    call['request_hash'] = fingerprint(call['request'])
                self.assertFalse(jobs._b_delivery_evidence(job, [task['id']]))

    def test_B08_lossless_compact_delivery_keeps_same_omission_proof(self):
        from app.services import report_audit_jobs as jobs
        job, task = _B08_delivery_fixture(compact=True)
        self.assertEqual(jobs._b_delivery_evidence(job, [task['id']])[task['id']]['missing_source_refs'], ['q1/r2'])
        complete, complete_task = _B08_delivery_fixture(omitted=False, compact=True)
        self.assertFalse(jobs._b_delivery_evidence(complete, [complete_task['id']]))


class ExplicitMeaningReasonSourceTests(unittest.TestCase):
    def setUp(self):
        switch = patch.object(config, "REPORT_AUDIT_CAPABILITIES", capabilities())
        switch.start()
        self.addCleanup(switch.stop)
        self.tasks = [admit_item(item, BODY, packet_fixture(), "B")[0][0] for item in validated_items()]

    def test_missing_named_allowed_source_rejects_only_that_target(self):
        bad, good = [result_row(t) for t in self.tasks]
        bad.update(reason="q1/r2明确表达了这一观点。", source_refs=[])
        good["reason"] = "q2/r3保留了不愿参与的条件。"
        before = deepcopy(self.tasks)
        accepted, errors = bind_results({"results": [bad, good]}, self.tasks)
        self.assertEqual(set(accepted), {good["task_id"]})
        self.assertIn("来源清单漏列：q1/r2", errors[bad["task_id"]])
        self.assertEqual(self.tasks, before)

    def test_complete_explicit_source_list_preserves_verdict_risk_and_snapshot(self):
        task = self.tasks[0]
        before = deepcopy(task)
        for verdict, risk in (("supported", "none"), ("inference", "low"), ("issue", "high")):
            with self.subTest(verdict=verdict):
                row = result_row(task, verdict=verdict, risk=risk)
                row["reason"] = "q1/r2；q1/r2（同一完整来源只列一次）。"
                accepted, errors = bind_results({"results": [row]}, [task])
                self.assertFalse(errors)
                self.assertEqual((accepted[task["id"]]["verdict"], accepted[task["id"]]["risk"]), (verdict, risk))
        self.assertEqual(task, before)

    def test_identifier_boundaries_and_player_names_do_not_guess_sources(self):
        task = self.tasks[0]
        # Keep this lexical-boundary control independent of B07's separate
        # nonempty-evidence requirement for supported/inference receipts.
        row = result_row(task, verdict="uncertain")
        row.update(source_refs=[], reason="q1/r20和q1/r200不是本条来源；xq1/r2、q1/r2x、path/q1/r2不是独立编号。R2的题号不能猜。")
        accepted, errors = bind_results({"results": [row]}, [task])
        self.assertFalse(errors)
        self.assertIn(task["id"], accepted)
        row["reason"] = "q1/r2说明了该玩家的观点。"
        accepted, errors = bind_results({"results": [row]}, [task])
        self.assertFalse(accepted)
        self.assertIn("来源清单漏列：q1/r2", errors[task["id"]])

    def test_citation_defect_unknown_ref_is_not_forced_into_allowed_list(self):
        task = self.tasks[0]
        row = result_row(task, verdict="issue", risk="high")
        row.update(reason="q1/r999不是本任务已给的原答；依据q1/r2核对原引用归属。",
                   citation_issues=[{"source_refs": ["q1/r2"], "reason": "合成原引用归属错误"}])
        accepted, errors = bind_results({"results": [row]}, [task])
        self.assertFalse(errors)
        self.assertEqual(accepted[task["id"]]["source_refs"], ["q1/r2"])

    def test_unverifiable_stays_unverifiable_when_its_named_source_is_listed(self):
        task = self.tasks[0]
        row = result_row(task)
        row.update(execution_status="unverifiable", verdict=None, risk=None,
                   reason="仅有q1/r2无法核对需要跨题的判断。", missing_context="未提供对应跨题背景", source_refs=[])
        accepted, errors = bind_results({"results": [row]}, [task])
        self.assertFalse(accepted)
        self.assertIn("来源清单漏列", errors[task["id"]])
        row["source_refs"] = ["q1/r2"]
        accepted, errors = bind_results({"results": [row]}, [task])
        self.assertFalse(errors)
        self.assertEqual(accepted[task["id"]]["execution_status"], "unverifiable")
        self.assertIsNone(accepted[task["id"]]["verdict"])


def linked_quantity_fixture():
    body = "# 关联数量\n\n3位玩家回答了评价题。\n\n3位玩家中，有几位不愿继续参与。"
    packet = packet_fixture()
    base = registration_fixture()["items"][0]
    count, meaning = deepcopy(base), deepcopy(base)
    count.update(item_id="COUNT", original=fragments(body)[1]["text"], target="评价题非空回答3人", fragment_ids=["F0002"],
        kind="quantity", original_citations=[], required_source_refs=[f"q1/r{r}" for r in (2, 3, 4)],
        required_checks=["source", "quantity"], quantity={"question_keys": ["1"], "population": "all", "mode": "objective",
            "count_method": "nonempty", "group": None, "reported_count": 3, "scope_text": "", "operation": "count"})
    meaning.update(item_id="MEANING", original=fragments(body)[2]["text"], target="这3位玩家中有几位不愿继续参与", fragment_ids=["F0003"],
        original_citations=[], required_source_refs=[f"q2/r{r}" for r in (2, 3, 4)],
        report_internal_links=[{"fragment_ids": ["F0002"], "source_refs": [], "relationship": "沿用前面的已登记基数"}],
        required_context_fragment_ids=["F0002"])
    raw = {"registration_contract": REGISTRATION_CONTRACT, "items": [count, meaning], "coverage": [
        {"fragment_id": "F0001", "disposition": "no_claim", "item_ids": [], "reason": "标题"},
        {"fragment_id": "F0002", "disposition": "registered", "item_ids": ["COUNT"]},
        {"fragment_id": "F0003", "disposition": "registered", "item_ids": ["MEANING"]}], "context_requests": {}}
    return body, packet, raw


def repeated_selection_fixture(*, reported_count=3):
    body, packet, raw = linked_quantity_fixture()
    body = '# 重复数量\n\n3位玩家选择认可。\n\n%s位玩家选择认可。' % reported_count
    packet['questions'][0].update(type='single_choice', definition={'options': ['认可', '未认可']})
    for unit in packet['source_units']:
        if unit['question_key'] == '1':
            unit['original'] = '认可'
    count, current = raw['items']
    count.update(original=fragments(body)[1]['text'], target='选择认可3人')
    count['quantity'].update(count_method='selection', exact_values=['认可'], predicate='评价题选择认可')
    current.update(original=fragments(body)[2]['text'], target='选择认可%s人' % reported_count,
        kind='quantity', required_source_refs=['q1/r2'], required_checks=['source', 'quantity'],
        quantity={**deepcopy(count['quantity']), 'reported_count': reported_count})
    count, current = validate_registration(raw, body, [b['id'] for b in fragments(body)], packet,
        delivered_refs=[u['ref'] for u in packet['source_units']])['items']
    result = next(row['result'] for row in admit_item(count, body, packet, '规则')[1] if row['kind'] == 'quantity')
    count['frozen_at'] = 'fixed'
    proof = {'registration': count, 'result': result, 'provenance': {'body_hash': fingerprint(body),
        'question_definitions_hash': fingerprint(packet['questions']), 'request_hash': 'actual-C-request', 'logical_id': 'actual-C-logical'}}
    current.update(context_complete=False, gaps=[{'kind': 'registration_missing', 'reason': '尚未收到全题原答'}])
    return body, packet, current, proof


class PacketTests(unittest.TestCase):
    def test_qualitative_priority_reaches_B_with_complete_comparison_without_quantity(self):
        body, raw = registration_notes_fixture()
        packet = packet_fixture()
        items = validate_registration(raw, body, [b['id'] for b in fragments(body)], packet,
            delivered_refs=[u['ref'] for u in packet['source_units']])['items']
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
            task = admit_item(items[1], body, packet, '固定规则')[0][0]
            request = batch_request([task], '固定规则', task['snapshot']['route'])
        self.assertEqual(task['snapshot']['stage'], 'meaning')
        self.assertEqual(task['snapshot']['comparison_targets'], raw['items'][1]['comparison_targets'])
        self.assertEqual(task['snapshot']['allowed_source_refs'], sorted(u['ref'] for u in packet['source_units']))
        self.assertEqual(len(json.loads(request['messages'][1]['content'])['source_pool']), 6)
        self.assertIn('不强制要求提及人数严格第一', request['messages'][0]['content'])
        valid, errors = bind_results({'results': [result_row(task, verdict='inference', risk='none')]}, [task])
        self.assertFalse(errors)
        self.assertIn(task['id'], valid)
        missing = deepcopy(items[1])
        missing['gaps'] = [{'gap_id': 'M', 'kind': 'registration_missing', 'detail': '必要比较原答未交付', 'blocks': 'all'}]
        with self.assertRaises(ValueError):
            admit_item(missing, body, packet, '固定规则')

    def test_qualitative_priority_rules_do_not_relax_scope_or_thaw_old_meaning_tasks(self):
        from app.services import report_audit_packing as packing
        from app.services.report_audit_results import _range_match
        current_rules = packing.MEANING_RESULT_RULES
        old_rules = '\n'.join(line for line in current_rules.split('\n') if not line.startswith('“最受认可”'))
        scope_hash, supplement_hash = stage_contract('scope'), stage_contract('supplement')
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()), \
             patch.object(packing, 'MEANING_RESULT_RULES', old_rules):
            old_task = admit_item(validated_items()[0], BODY, packet_fixture(), '固定规则')[0][0]
        before = deepcopy(old_task)
        validate_snapshot(old_task)
        with self.assertRaises(CapacityBlocked):
            batch_request([old_task], '固定规则', old_task['snapshot']['route'])
        self.assertEqual(old_task, before)
        self.assertEqual(stage_contract('scope'), scope_hash)
        self.assertEqual(stage_contract('supplement'), supplement_hash)
        self.assertNotIn('研究者的质性主次归纳', packing.result_format('scope'))
        for phrase in ('完整比较材料及反例', '整体材料明显反驳', '提及人数最多', '占比最高', '超过一半', '唯一'):
            self.assertIn(phrase, packing.result_format('meaning'))
        self.assertFalse(_range_match('多数', 12, 41))
        self.assertFalse(_range_match('全部', 40, 41))

    def test_repeated_expression_guidance_does_not_weaken_explicit_quantifiers_or_change_scope_rules(self):
        from app.services.report_audit_packing import result_format
        from app.services.report_audit_results import _range_match
        text=result_format('meaning')
        self.assertIn('不自动等于过半',text)
        self.assertIn('重叠态度',text)
        self.assertIn('不将单例扩大为群体反复',text)
        self.assertIn('仍按其原量词和固定范围核验',text)
        self.assertNotIn('“也常说”',result_format('scope'))
        self.assertFalse(_range_match('多数',12,41))
        self.assertTrue(_range_match('多数',23,41))
        self.assertFalse(_range_match('全部',40,41))

    def test_medium_risk_is_a_grounded_meaning_error_not_a_scope_or_uncertainty_level(self):
        from app.services.report_audit_packing import result_format
        item=validated_items()[0]
        tasks,_=admit_item(item,BODY,packet_fixture(),'规则')
        task=tasks[0];before=deepcopy(task)
        row=result_row(task,verdict='issue',risk='medium')
        row['reason']='原答是翻页慢、不方便，报告明确反写为快且方便'
        valid,errors=bind_results({'results':[row]},[task])
        self.assertFalse(errors)
        self.assertEqual(valid[task['id']]['risk'],'medium')
        self.assertEqual(task,before)
        self.assertIn('"high|medium|low|none"',result_format('meaning'))
        self.assertIn('普通补充细节',result_format('meaning'))
        self.assertNotIn('"high|medium|low|none"',result_format('scope'))
        for verdict in ('supported','uncertain','inference'):
            bad={**row,'verdict':verdict}
            valid,errors=bind_results({'results':[bad]},[task])
            self.assertFalse(valid)
            self.assertIn(task['id'],errors)

    def bounded_material(self):
        from tests.test_report_audit_target_contracts import bounded_scope_fixture
        body, packet, raw = bounded_scope_fixture()
        item = validate_registration(raw, body, [b['id'] for b in fragments(body)], packet,
            delivered_refs=[u['ref'] for u in packet['source_units']])['items'][0]
        return body, packet, item

    def test_bounded_material_scope_preserves_unknown_raw_C_and_counts_players_once(self):
        from app.services.report_audit_packing import bounded_scope_material
        body, packet, item = self.bounded_material();before=deepcopy(item)
        working=bounded_scope_material(item,body,packet,delivered_refs=item['required_source_refs'],
            delivered_fragment_ids=[b['id'] for b in fragments(body)])
        self.assertEqual(item,before)
        self.assertEqual(working['quantity']['question_keys'],['1','2'])
        tasks,_=admit_item(working,body,packet,'规则')
        self.assertEqual(set(p for t in tasks for p in t['snapshot']['players']),set(packet['players']))
        self.assertEqual(sum(len(t['snapshot']['players']) for t in tasks),3)
        for task in tasks:
            self.assertEqual(task['snapshot']['scope_material_basis']['raw_C_quantity']['question_keys'],[])
            self.assertIn('不是补写',task['snapshot']['scope_notice'])
            task['result']={'complete':True,'interval':[len(task['snapshot']['players'])]*2,'comparison_intervals':[]}
        result=aggregate_scope(tasks)
        self.assertEqual(result['verdict'],'supported')
        self.assertEqual(result['denominator'],3)
        self.assertIn('原计题未披露',result['reason'])
        self.assertFalse(result['scope_material_basis']['historical_usage_verified'])

    def test_bounded_material_scope_never_hides_real_material_or_scope_gaps(self):
        from app.services.report_audit_packing import bounded_scope_material
        for kind in ('unread','missing_context','partial_question','unknown_group','unknown_population',
                     'real_gap','missing_predicate','exact_count','frozen','explicit_question','legacy','source_gap'):
            with self.subTest(kind=kind):
                body,packet,item=self.bounded_material();refs=list(item['required_source_refs'])
                contexts=[b['id'] for b in fragments(body)]
                if kind=='unread':refs.pop()
                elif kind=='missing_context':contexts=[]
                elif kind=='partial_question':item['required_source_refs'].pop()
                elif kind=='unknown_group':item['quantity']['group']={'question_key':'1','values':['认可']}
                elif kind=='unknown_population':item['quantity']['population']=''
                elif kind=='real_gap':item['gaps'].append({'kind':'registration_missing','detail':'还有必要背景没取得'})
                elif kind=='missing_predicate':item['quantity']['predicate']=''
                elif kind=='exact_count':item['quantity']['reported_count']=2
                elif kind=='frozen':item['frozen_at']='already'
                elif kind=='explicit_question':item['original']='Q1中多数玩家认可玩法。'
                elif kind=='legacy':item.pop('registration_contract')
                elif kind=='source_gap':item['gaps'][0]['source_refs']=['q1/r2']
                self.assertIsNone(bounded_scope_material(item,body,packet,delivered_refs=refs,delivered_fragment_ids=contexts))

    def test_only_oversize_single_B_task_gets_lossless_pool_encoding(self):
        from app.services.report_audit_registration import decode_registration_sources
        packet=packet_fixture()
        for unit in packet['source_units']:
            unit['column_index']=0
            if unit['question_key']=='1':unit['question']['original']='完整原题'*2000
        item=validated_items()[0]
        item['required_source_refs']=['q1/r2','q1/r3','q1/r4']
        values=json.loads(capabilities());values['meaning']['context_tokens']=60000
        with patch.object(config,'REPORT_AUDIT_CAPABILITIES',json.dumps(values)):
            tasks,_=admit_item(item,BODY,packet,'规则')
            task=tasks[0];before=deepcopy(task)
            request=batch_request([task],'规则',task['snapshot']['route'])
            wire=json.loads(request['messages'][1]['content'])
            self.assertEqual(wire['source_pool_format'],'rows-and-full-records-v1')
            restored=decode_registration_sources({'source_unit_format':wire['source_pool_format'],
                'source_unit_columns':wire['source_pool_columns'],'source_unit_question_contexts':wire['source_pool_question_contexts'],
                'source_units':wire['source_pool']})
            self.assertEqual(restored,task['snapshot']['sources'])
            self.assertEqual(task,before)
            other=deepcopy(item);other['id']=fingerprint('other-game-source')[:24]
            other_tasks,_=admit_item(other,BODY,packet,'规则')
            with self.assertRaises(CapacityBlocked):
                batch_request([task,other_tasks[0]],'规则',task['snapshot']['route'])

    def _game_item(self,text):
        body='# 合成报告\n\n'+text
        raw=registration_fixture(body)
        for row in raw['items']:row['original_citations']=[]
        return body,validate_registration(raw,body,[p['id'] for p in fragments(body)],packet_fixture(),
            delivered_refs=[u['ref'] for u in packet_fixture()['source_units']])['items'][0]

    def test_enumerated_game_party_numbers_do_not_invent_respondent_counts(self):
        for text in ['代练、10人对刷、改定位等现象被反复提到。', '刷分、5人组队等方式被提到。']:
            with self.subTest(text=text):
                body,item = self._game_item(text)
                before = deepcopy(item)
                tasks, local = admit_item(item, body, packet_fixture(), '规则')
                self.assertEqual(item, before)
                self.assertEqual(tasks[0]['snapshot']['original'], text)
                self.assertEqual(tasks[0]['snapshot']['target'], text)
                self.assertEqual(tasks[0]['snapshot']['stage'], 'meaning')
                self.assertFalse(any(row['kind']=='quantity' for row in local))

    def test_game_labels_never_hide_real_statistics_or_explicit_quantity_checks(self):
        for text in ['代练、10人对刷等现象有23人提到。', '受访者中，10人组队等行为被提到。',
                     '代练、共有10人对刷等现象被提到。', '代练、10人对刷等现象获得30%的玩家认可。']:
            with self.subTest(text=text):
                body,item=self._game_item(text)
                with self.assertRaisesRegex(ValueError,'群体、分母'):
                    admit_item(item,body,packet_fixture(),'规则')
        body,item=self._game_item('代练、10人对刷等现象被提到。')
        for change in ({'kind':'quantity'},{'registration_contract':None},
                       {'required_checks':['source','meaning','scope']},{'target':'有10名受访者参与对刷'}):
            with self.subTest(change=change),self.assertRaises(ValueError):
                admit_item({**item,**change},body,packet_fixture(),'规则')

    def test_group_heading_guidance_preserves_explicit_universal_and_individual_checks(self):
        from app.services.report_audit_packing import result_format
        for stage in ('meaning', 'scope'):
            rules = result_format(stage)
            self.assertIn('概括其中一种典型模式/部分成员', rules)
            self.assertIn('不能仅把标题扩展为全体成员同一理由就判高风险', rules)
            self.assertIn('所有、每人、唯一、从不', rules)
            self.assertIn('精确人数/比例及明确单人归属仍按原声明核验', rules)
            self.assertIn('不得删量词、换群体', rules)
        from app.services.report_audit_registration import REGISTRATION_FORMAT, SUPPLEMENT_FORMAT
        self.assertNotIn('不能仅把标题扩展为全体成员同一理由就判高风险', REGISTRATION_FORMAT)
        self.assertNotIn('不能仅把标题扩展为全体成员同一理由就判高风险', SUPPLEMENT_FORMAT)

    def test_repeated_objective_count_reuses_material_but_checks_new_number(self):
        from app.services.report_audit_packing import complete_objective_quantity_material
        for reported in (3, 2):
            with self.subTest(reported=reported):
                body, packet, item, proof = repeated_selection_fixture(reported_count=reported)
                original = deepcopy((item, proof, packet))
                completed = complete_objective_quantity_material(item, body, packet, [proof])
                self.assertTrue(completed['context_complete'])
                self.assertEqual(set(completed['required_source_refs']), {'q1/r2', 'q1/r3', 'q1/r4'})
                self.assertTrue(completed['platform_quantity_material_completion']['C_current_request_not_claimed_to_have_read_these_sources'])
                with patch('app.services.report_audit_packing.exact_quantity', wraps=exact_quantity) as calculate:
                    tasks, local = admit_item(completed, body, packet, '规则')
                self.assertEqual(calculate.call_count, 1)
                self.assertEqual(tasks, [])
                result = next(row['result'] for row in local if row['kind'] == 'quantity')
                self.assertEqual(result['computed']['count'], 3)
                self.assertEqual(bool(result['issues']), reported != 3)
                self.assertEqual((item, proof, packet), original)

    def test_repeated_objective_count_refuses_other_scope_missing_proof_and_semantic_gap(self):
        from app.services.report_audit_packing import complete_objective_quantity_material
        for change in ('question', 'predicate', 'hash', 'incomplete', 'unlinked', 'unread_other_question',
                       'citation', 'semantic', 'nonempty', 'scope_text', 'context', 'frozen'):
            with self.subTest(change=change):
                body, packet, item, proof = repeated_selection_fixture()
                if change == 'question': item['quantity']['question_keys'] = ['2']
                elif change == 'predicate': item['quantity']['predicate'] = '另一标准'
                elif change == 'hash': proof['result']['input_hash'] = 'invalid'
                elif change == 'incomplete': proof['result']['complete'] = False
                elif change == 'unlinked': item['report_internal_links'] = []
                elif change == 'unread_other_question': item['required_source_refs'].append('q2/r2')
                elif change == 'citation': item['original_citations'] = ['R2']
                elif change == 'semantic': item['gaps'][0]['kind'] = 'predicate_unclear'
                elif change == 'nonempty': item['quantity']['count_method'] = 'nonempty'
                elif change == 'scope_text': item['quantity']['scope_text'] = '多数'
                elif change == 'context': item['required_context_fragment_ids'].append('F0001')
                elif change == 'frozen': item['frozen_at'] = 'already fixed'
                self.assertIsNone(complete_objective_quantity_material(item, body, packet, [proof]))

    def test_B_group_summary_guidance_preserves_explicit_individual_and_universal_checks(self):
        from app.services.report_audit_packing import result_format
        for phase in ("meaning", "scope"):
            text = result_format(phase)
            self.assertIn("允许按集合概括理解", text)
            self.assertIn("不同原答可分别支持各分句", text)
            self.assertIn("不得仅因某人未提及某一分句", text)
            self.assertIn("原句明确单个玩家", text)
            self.assertIn("明确每人都如此", text)
            self.assertIn("不能借集合概括掩盖", text)
            self.assertIn("保留歧义", text)
            self.assertIn("同一对象、同一评价维度和同一条件", text)
            self.assertIn("不能仅凭章节主题", text)
            self.assertIn("不是新的核验指令", text)
    def linked_quantity(self):
        body, packet, raw = linked_quantity_fixture()
        count, item = validate_registration(raw, body, [b["id"] for b in fragments(body)], packet,
            delivered_refs=[u["ref"] for u in packet["source_units"]])["items"]
        result = next(r["result"] for r in admit_item(count, body, packet, "规则")[1] if r["kind"] == "quantity")
        count["frozen_at"] = "fixed"
        proof = {"registration": count, "result": result, "provenance": {"body_hash": fingerprint(body),
            "question_definitions_hash": fingerprint(packet["questions"]), "request_hash": "actual-C-request", "logical_id": "actual-C-logical"}}
        return body, packet, item, proof

    def test_collective_shared_predicate_does_not_require_every_player_to_state_every_facet(self):
        from app.services.report_audit_packing import result_format
        from app.services.report_audit_registration import REGISTRATION_FORMAT
        for phase in ("meaning", "scope"):
            text = result_format(phase)
            self.assertIn("多位玩家共用同一个概括性观点或谓语时", text)
            self.assertIn("不要求每位玩家都直接说出该观点的全部内容", text)
            self.assertIn("指定材料整体支持该概括", text)
            self.assertIn("原句没有明确逐人直接表述或全称要求", text)
            self.assertIn("未提及不等于相反表述", text)
            self.assertIn("明确单人归属", text)
            self.assertIn("不得借集合概括掩盖真实错误", text)
        self.assertNotIn("多位玩家共用同一个概括性观点或谓语时", REGISTRATION_FORMAT)

    def test_linked_exact_quantity_reuse_delivers_full_originals_without_rerunning_calculation(self):
        body, packet, item, proof = self.linked_quantity()
        with self.assertRaisesRegex(ValueError, "群体、分母"):
            admit_item(item, body, packet, "规则")
        before = deepcopy((item, proof, packet))
        with patch("app.services.report_audit_packing.exact_quantity", side_effect=AssertionError("不重跑已完成计算")):
            tasks, local = admit_item(item, body, packet, "规则", quantity_prerequisites=[proof])
        snapshot = tasks[0]["snapshot"]
        self.assertEqual(snapshot["precomputed_quantities"][0]["checked_values"], {"reported_count": 3})
        self.assertEqual({s["ref"]: s for s in snapshot["sources"]}, {s["ref"]: s for s in packet["source_units"]})
        self.assertEqual(snapshot["source_records"][-1]["provenance"], "report_internal_link")
        self.assertTrue(all(row["kind"] != "quantity" for row in local))
        self.assertEqual((item, proof, packet), before)
        self.assertIn("不同群体", snapshot["scope_notice"])

    def test_linked_quantity_requires_completed_current_body_source_scope_and_C_provenance(self):
        for change in ("body", "unfinished", "hash", "issue", "computed", "scope", "questions", "source", "unfrozen", "unlinked"):
            with self.subTest(change=change):
                body, packet, item, proof = self.linked_quantity()
                if change == "body": proof["registration"]["body_hash"] = "stale"
                elif change == "unfinished": proof["result"]["complete"] = False
                elif change == "hash": proof["result"]["input_hash"] = "wrong"
                elif change == "issue": proof["result"]["issues"] = ["数量不符"]
                elif change == "computed": proof["result"]["computed"]["count"] = 2
                elif change == "scope": proof["registration"]["quantity"]["population"] = "answered"
                elif change == "questions": proof["provenance"]["question_definitions_hash"] = "other"
                elif change == "source": packet["source_units"][0]["original"] += "其他素材"
                elif change == "unfrozen": proof["registration"].pop("frozen_at")
                elif change == "unlinked": item["report_internal_links"] = []
                with self.assertRaisesRegex(ValueError, "群体、分母"):
                    admit_item(item, body, packet, "规则", quantity_prerequisites=[proof])

    def test_uncovered_numbers_percent_units_and_explicit_quantity_still_need_their_own_contract(self):
        for original in ("3位玩家中，有2人不愿继续。", "3位玩家中，3%不愿继续。", "9位玩家中，有几位不愿继续。"):
            body, packet, item, proof = self.linked_quantity()
            body = body.replace(item["original"], original)
            item.update(original=original, body_hash=fingerprint(body))
            proof["registration"]["body_hash"] = fingerprint(body)
            proof["provenance"]["body_hash"] = fingerprint(body)
            with self.assertRaisesRegex(ValueError, "群体、分母"):
                admit_item(item, body, packet, "规则", quantity_prerequisites=[proof])
        body, packet, item, proof = self.linked_quantity()
        item["required_checks"].append("quantity")
        with self.assertRaisesRegex(ValueError, "群体、分母"):
            admit_item(item, body, packet, "规则", quantity_prerequisites=[proof])

    def test_reused_calculation_is_frozen_and_does_not_expose_other_B_answers(self):
        body, packet, item, proof = self.linked_quantity()
        proof["registration"]["result"] = {"reason": "其他B私有结论"}
        task = admit_item(item, body, packet, "规则", quantity_prerequisites=[proof])[0][0]
        self.assertNotIn("其他B私有结论", json.dumps(task, ensure_ascii=False))
        proof["result"]["computed"]["count"] = 77
        self.assertEqual(task["snapshot"]["precomputed_quantities"][0]["computed"]["count"], 3)
        task["snapshot"]["precomputed_quantities"][0]["computed"]["count"] = 77
        with self.assertRaisesRegex(ValueError, "快照"):
            validate_snapshot(task)

    def test_question_definition_only_task_is_frozen_and_reaches_B_without_player_substitution(self):
        from app.services.report_audit_registration import registration_sources
        body, packet, raw = question_definition_fixture()
        item = validate_registration(raw, body, ["F0001", "F0002"], packet,
            delivered_refs=[u["ref"] for u in registration_sources(packet)])["items"][0]
        task = admit_item(item, body, packet, "规则")[0][0]
        snap = task["snapshot"]
        self.assertEqual(snap["allowed_source_refs"], ["metadata/question/1"])
        self.assertEqual(snap["questions"], [packet["questions"][0]])
        self.assertEqual(json.loads(snap["sources"][0]["original"]), packet["questions"][0])
        self.assertIn("不能证明玩家如何作答", snap["scope_notice"])
        payload = json.loads(batch_request([task], "规则", snap["route"])["messages"][1]["content"])
        self.assertEqual(len(payload["source_pool"]), 1)
        good, errors = bind_results({"results": [result_row(task)]}, [task])
        self.assertFalse(errors)
        self.assertIn(task["id"], good)
        invalid = result_row(task)
        invalid["source_refs"] = ["metadata/question/2"]
        self.assertTrue(bind_results({"results": [invalid]}, [task])[1])
        packet["questions"][0]["definition"]["options"].append("后来新增")
        self.assertNotIn("后来新增", validate_snapshot(task)["sources"][0]["original"])
        task["snapshot"]["sources"][0]["original"] += "篡改"
        with self.assertRaisesRegex(ValueError, "快照"):
            validate_snapshot(task)

    def test_question_definitions_do_not_enter_player_scope_or_unrequested_B_material(self):
        body, packet, raw = question_definition_fixture()
        quantity = {"question_keys": ["1"], "population": "all", "group": None, "mode": "subjective"}
        players, units = quantity_scope(quantity, packet)
        self.assertEqual(len(players), 3)
        self.assertEqual(len(units), 3)
        self.assertTrue(all(unit["player"] for unit in units))
        task = admit_item(validated_items()[0], BODY, packet, "规则")[0][0]
        self.assertTrue(all(not ref.startswith("metadata/question/") for ref in task["snapshot"]["allowed_source_refs"]))

    def setUp(self):
        self.cap = patch.object(config, "REPORT_AUDIT_CAPABILITIES", capabilities())
        self.cap.start()
        self.addCleanup(self.cap.stop)

    def tasks(self):
        return [admit_item(item, BODY, packet_fixture(), "规则")[0][0] for item in validated_items()]

    def test_material_complete_notes_reach_B_and_are_frozen_without_C_verdict(self):
        body, raw = registration_notes_fixture()
        items = validate_registration(raw, body, [b["id"] for b in fragments(body)], packet_fixture(),
                                     delivered_refs=[u["ref"] for u in packet_fixture()["source_units"]])["items"]
        tasks = [admit_item(item, body, packet_fixture(), "规则")[0][0] for item in items]
        payload = json.loads(batch_request(tasks, "规则", tasks[0]["snapshot"]["route"])["messages"][1]["content"])
        self.assertEqual(payload["tasks"][1]["comparison_targets"], raw["items"][1]["comparison_targets"])
        self.assertEqual(payload["tasks"][0]["verification_notes"], raw["items"][0]["verification_notes"])
        self.assertEqual(len(payload["source_pool"]), 6)
        tasks[0]["snapshot"]["verification_notes"][0]["detail"] += "改过"
        with self.assertRaisesRegex(ValueError, "快照"):
            validate_snapshot(tasks[0])

    def test_notes_do_not_override_material_gap_or_explicit_numeric_check(self):
        item = validated_items()[0]
        item["verification_notes"] = [{"field": "interpretation", "detail": "交B解释"}]
        item["gaps"] = [{"gap_id": "missing", "kind": "registration_missing", "detail": "原答未交付", "blocks": "all"}]
        with self.assertRaisesRegex(ValueError, "完整"):
            admit_item(item, BODY, packet_fixture(), "规则", stage_filter="meaning")
        body = "# 样本\n\n有23人认可玩法。"
        raw = registration_fixture()
        raw["items"] = [raw["items"][0]]
        block = fragments(body)[1]
        raw["items"][0].update(original=block["text"], target=block["text"], fragment_ids=[block["id"]],
                                original_citations=[], verification_notes=item["verification_notes"])
        raw["coverage"] = [{"fragment_id": "F0001", "disposition": "no_claim", "item_ids": [], "reason": "标题"},
                           {"fragment_id": "F0002", "disposition": "registered", "item_ids": ["C2"]}]
        numeric = validate_registration(raw, body, ["F0001", "F0002"], packet_fixture(), delivered_refs=["q1/r2"])["items"][0]
        with self.assertRaisesRegex(ValueError, "群体、分母"):
            admit_item(numeric, body, packet_fixture(), "规则")

    def test_new_quantity_only_gap_allows_meaning_but_not_missing_material(self):
        item = validated_items()[0]
        item["quantity"] = {"question_keys": ["1"], "population": None, "mode": "subjective", "predicate": "认可"}
        item["gaps"] = [{"gap_id": "p", "kind": "scope_unclear", "fields": ["population"], "detail": "数量分母未定", "blocks": "quantity"}]
        with self.assertRaisesRegex(ValueError, "完整"):
            admit_item(item, BODY, packet_fixture(), "规则")
        tasks, _ = admit_item(item, BODY, packet_fixture(), "规则", stage_filter="meaning")
        self.assertEqual(tasks[0]["snapshot"]["excluded_checks"], ["quantity"])
        item["gaps"][0]["blocks"] = "all"
        with self.assertRaisesRegex(ValueError, "完整"):
            admit_item(item, BODY, packet_fixture(), "规则", stage_filter="meaning")

    def test_nonnumeric_wording_does_not_invent_a_respondent_quantity_task(self):
        originals = ["我对大多数英雄的大招已经没有惊喜了，卡牌反而更有新鲜感。",
                     "我几乎所有时间都在玩这个模式。", "最常见的错误是把两个图标认反。",
                     "最普遍的体验是新鲜。", "这种感受更普遍。", "绝大多数技能都很熟悉。",
                     "主要原因是想尝试不同的玩法。"]
        for original in originals:
            with self.subTest(original=original):
                body = "# R3 玩家案例\n\n" + original
                item = validated_items(body)[0]
                item["verification_notes"] = [{"field": "wording", "detail": "结合完整原答核对意译"}]
                before = deepcopy(item)
                tasks, local = admit_item(item, body, packet_fixture(), "规则")
                self.assertEqual(item, before)
                self.assertEqual(len(tasks), 1)
                self.assertEqual(tasks[0]["snapshot"]["stage"], "meaning")
                self.assertEqual(tasks[0]["snapshot"]["original"], original)
                self.assertEqual(tasks[0]["snapshot"]["source_records"], item["source_records"])
                self.assertEqual(tasks[0]["snapshot"]["verification_notes"], item["verification_notes"])
                self.assertFalse(any(row["kind"] == "quantity" for row in local))
                self.assertNotIn("verdict", tasks[0]["snapshot"])

    def test_attributed_single_player_game_percent_goes_to_meaning_without_invented_population(self):
        for text in ['R2玩家认为简略描述没写清数值，“我可能只加了5%自己都不知道”。',
                     'R2玩家表示自己常用英雄只有30%暴击率。', 'R2玩家说他在一局里击败了3人。']:
            with self.subTest(text=text):
                body = '# 合成报告\n\n' + text
                item = validated_items(body)[0]
                before = deepcopy(item)
                tasks, local = admit_item(item, body, packet_fixture(), '规则')
                self.assertEqual(item, before)
                self.assertEqual(len(tasks), 1)
                self.assertEqual(tasks[0]['snapshot']['stage'], 'meaning')
                self.assertEqual(tasks[0]['snapshot']['original'], text)
                self.assertEqual(tasks[0]['snapshot']['allowed_source_refs'], ['q1/r2'])
                self.assertFalse(any(row['kind'] == 'quantity' for row in local))
                self.assertTrue(any(row['kind'] == 'source' for row in local))

    def multi_player_value_item(self, text, *, target=None, background_refs=()):
        body = '# 合成报告\n\n' + text
        packet = packet_fixture()
        raw = registration_fixture(body)
        raw['items'][0].update(target=target if target is not None else 'R2、R3认为这些胜率数值能说明个人偏好',
            original_citations=[{'raw_citation':'R2','source_refs':['q1/r2']},
                                {'raw_citation':'R3','source_refs':['q2/r3']}],
            required_source_refs=['q1/r2','q2/r3'] + list(background_refs))
        item = validate_registration(raw, body, ['F0001','F0002'], packet,
                                     delivered_refs=raw['items'][0]['required_source_refs'])['items'][0]
        return body, packet, item

    def test_multi_player_winrates_reach_B_with_originals_and_without_population_count(self):
        for text in ['R2宁选50场70%胜率，也不选1000场51%胜率；R3看重本赛季胜率。',
                     'R2认为胜率60%至70%较可信；R3比较85%到90%胜率。',
                     'R2提到WR 70%；R3提到75% win rate。']:
            with self.subTest(text=text):
                body, packet, item = self.multi_player_value_item(text)
                before = deepcopy(item)
                tasks, local = admit_item(item, body, packet, '规则')
                self.assertEqual(item, before)
                self.assertEqual(len(tasks), 1)
                snapshot = tasks[0]['snapshot']
                self.assertEqual(snapshot['stage'], 'meaning')
                self.assertEqual(snapshot['original'], text)
                self.assertEqual(snapshot['target'], item['target'])
                self.assertEqual(snapshot['allowed_source_refs'], ['q1/r2','q2/r3'])
                self.assertEqual(snapshot['sources'], [next(u for u in packet['source_units'] if u['ref']==ref)
                                                       for ref in ['q1/r2','q2/r3']])
                self.assertFalse(any(row['kind']=='quantity' for row in local))

    def test_multi_player_winrate_exception_keeps_real_respondent_counts_and_mixed_proportions(self):
        for text in ['R2、R3认为70%的玩家认可，个人胜率50%。',
                     'R2、R3认为70%胜率较好，另外23人认可。',
                     'R2、R3认为70%胜率的群体人数最多。',
                     'R2、R3认为样本的70%胜率较好。',
                     'R2、R3认为胜率70%较好，认可占比30%。',
                     'R2、R3认为70%胜率较好，还有50%未说明。']:
            with self.subTest(text=text):
                body, packet, item = self.multi_player_value_item(text)
                with self.assertRaisesRegex(ValueError, '群体、分母'):
                    admit_item(item, body, packet, '规则')

    def test_multi_player_winrate_exception_needs_bound_actors_and_current_protocol(self):
        body, packet, item = self.multi_player_value_item('R2、R3比较70%胜率和51%胜率。')
        for change in [{'target':'R2、R4认为胜率70%较好'}, {'target':'R4认为胜率70%较好'},
                       {'required_source_refs':['q1/r2']},
                       {'registration_contract':None}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                admit_item({**item, **change}, body, packet, '规则')

    def test_winrate_focus_and_background_preserve_full_original_and_sources(self):
        text='R2宁选50场70%胜率；R3更看重1000场51%胜率。'
        for target in ['R2认为50场70%胜率更可信', 'R2、R3的胜率偏好不同', '核对这些胜率偏好']:
            for background in [[], ['q1/r4']]:
                with self.subTest(target=target,background=background):
                    body,packet,item=self.multi_player_value_item(text,target=target,background_refs=background)
                    before=deepcopy(item)
                    tasks,local=admit_item(item,body,packet,'规则')
                    self.assertEqual(item,before)
                    snapshot=tasks[0]['snapshot']
                    self.assertEqual(snapshot['original'],text)
                    self.assertEqual(snapshot['target'],target)
                    self.assertEqual(snapshot['allowed_source_refs'],item['required_source_refs'])
                    self.assertEqual(snapshot['source_records'],item['source_records'])
                    self.assertFalse(any(row['kind']=='quantity' for row in local))

    def test_winrate_single_or_quoted_focus_allows_complete_other_player_background(self):
        body='# 合成报告\n\nR2玩家认为“50场70%胜率比1000场51%胜率更可信”。'
        quote='“50场70%胜率比1000场51%胜率更可信”'
        for original in [fragments(body)[1]['text'],quote]:
            for target in ['R2认为高胜率更可信','核对这项胜率比较偏好']:
                with self.subTest(original=original,target=target):
                    raw=registration_fixture(body)
                    raw['items'][0].update(original=original,target=target,required_source_refs=['q1/r2','q2/r3'])
                    item=validate_registration(raw,body,['F0001','F0002'],packet_fixture(),
                        delivered_refs=['q1/r2','q2/r3'])['items'][0]
                    tasks,local=admit_item(item,body,packet_fixture(),'规则')
                    self.assertEqual(tasks[0]['snapshot']['original'],original)
                    self.assertEqual(tasks[0]['snapshot']['target'],target)
                    self.assertEqual(tasks[0]['snapshot']['allowed_source_refs'],['q1/r2','q2/r3'])
                    self.assertFalse(any(row['kind']=='quantity' for row in local))

    def test_unnamed_winrate_inference_can_use_registered_player_material(self):
        body='# 合成报告\n\n70%胜率比51%胜率更值得信任。'
        raw=registration_fixture(body)
        raw['items'][0].update(kind='inference',target='高胜率比低胜率更可信',
            original_citations=[],required_source_refs=['q1/r2','q2/r3'])
        item=validate_registration(raw,body,['F0001','F0002'],packet_fixture(),
            delivered_refs=['q1/r2','q2/r3'])['items'][0]
        tasks,local=admit_item(item,body,packet_fixture(),'规则')
        self.assertEqual(tasks[0]['snapshot']['original'],fragments(body)[1]['text'])
        self.assertEqual(tasks[0]['snapshot']['allowed_source_refs'],['q1/r2','q2/r3'])
        self.assertFalse(any(row['kind']=='quantity' for row in local))
        with self.assertRaises(ValueError):
            admit_item({**item,'target':'R4认为高胜率更可信'},body,packet_fixture(),'规则')

    def test_winrate_background_metadata_does_not_replace_player_originals(self):
        body='# 合成报告\n\nR2认为70%胜率更可信，R3偏好51%胜率。'
        packet=metadata_packet_fixture()
        raw=registration_fixture(body)
        raw['items'][0].update(target='R2的胜率偏好',
            original_citations=[{'raw_citation':'R2','source_refs':['q1/r2']},
                                {'raw_citation':'R3','source_refs':['q2/r3']}],
            required_source_refs=['q1/r2','q2/r3',STATISTICS_METADATA_REF])
        item=validate_registration(raw,body,['F0001','F0002'],packet,
            delivered_refs=raw['items'][0]['required_source_refs'])['items'][0]
        tasks,local=admit_item(item,body,packet,'规则')
        self.assertEqual(tasks[0]['snapshot']['original'],fragments(body)[1]['text'])
        self.assertEqual(tasks[0]['snapshot']['allowed_source_refs'],item['required_source_refs'])
        self.assertEqual(set(item['required_source_refs']),{'q1/r2','q2/r3',STATISTICS_METADATA_REF})
        self.assertTrue(any(u['kind']=='statistics_metadata' for u in tasks[0]['snapshot']['sources']))
        self.assertFalse(any(row['kind']=='quantity' for row in local))
        bad=deepcopy(raw)
        bad['items'][0].update(original_citations=[],target='核对胜率偏好',required_source_refs=[STATISTICS_METADATA_REF])
        with self.assertRaises(ValueError):
            wrong=validate_registration(bad,body,['F0001','F0002'],packet,
                delivered_refs=[STATISTICS_METADATA_REF])['items'][0]
            admit_item(wrong,body,packet,'规则')

    def test_coordinated_other_hero_winrates_keep_same_domain_with_background(self):
        for text in ['R2说一个英雄胜率90%、其他英雄不到10%；R3补充背景。',
                     'R2报告70%胜率，另一个英雄却只有20%；R3也有类似体验。',
                     'R2提到WR 90.5%、其余英雄低于10.25%；R3补充背景。']:
            with self.subTest(text=text):
                body,packet,item=self.multi_player_value_item(text,target='核对英雄胜率差异',background_refs=['q1/r4'])
                before=deepcopy(item)
                tasks,local=admit_item(item,body,packet,'规则')
                self.assertEqual(item,before)
                self.assertEqual(tasks[0]['snapshot']['original'],text)
                self.assertEqual(tasks[0]['snapshot']['allowed_source_refs'],item['required_source_refs'])
                self.assertFalse(any(row['kind']=='quantity' for row in local))

    def test_decimal_game_winrates_do_not_require_a_respondent_denominator(self):
        for text in ['R2提到胜率62.9%，R3关注50.25%胜率。',
                     'R2提到win rate 62.9%，R3关注70％胜率。',
                     'R2提到胜率62,9%，R3关注50,25%胜率。']:
            with self.subTest(text=text):
                body,packet,item=self.multi_player_value_item(text,target='核对这些英雄胜率')
                tasks,local=admit_item(item,body,packet,'规则')
                self.assertEqual(tasks[0]['snapshot']['original'],text)
                self.assertEqual(tasks[0]['snapshot']['target'],item['target'])
                self.assertFalse(any(row['kind']=='quantity' for row in local))

    def test_winrate_ellipsis_cannot_absorb_an_explicit_respondent_percentage(self):
        for text in ['R2与R3说一个英雄胜率90%，其他英雄不到10%的玩家选择。',
                     'R2与R3说一个英雄胜率90%，其余英雄低于10.5%的用户认可。',
                     'R2与R3提到胜率62.9%，本次样本里10.5%认可。',
                     'R2与R3提到胜率62.9%，另有23位玩家认可。']:
            with self.subTest(text=text):
                body,packet,item=self.multi_player_value_item(text,target='核对胜率和样本表述')
                with self.assertRaisesRegex(ValueError,'群体、分母'):
                    admit_item(item,body,packet,'规则')

    def test_personal_quoted_value_does_not_require_a_reporting_verb(self):
        for text in ['R2玩家的问题是数值不清楚，“我可能只加了5%自己都不知道”。',
                     '“我可能只加5%，也可能加30%。”（R2玩家）',
                     'R2玩家的问题是数值不清楚，"我只加了5%"。']:
            with self.subTest(text=text):
                body = '# 合成报告\n\n' + text
                item = validated_items(body)[0]
                item['target'] = 'R2的问题是数值没有写清楚'
                before = deepcopy(item)
                tasks, local = admit_item(item, body, packet_fixture(), '规则')
                self.assertEqual(item, before)
                self.assertEqual(len(tasks), 1)
                self.assertEqual(tasks[0]['snapshot']['original'], text)
                self.assertEqual(tasks[0]['snapshot']['target'], item['target'])
                self.assertEqual(tasks[0]['snapshot']['allowed_source_refs'], ['q1/r2'])
                self.assertFalse(any(row['kind'] == 'quantity' for row in local))

    def test_personal_quote_does_not_exempt_external_statistics_or_unbound_actors(self):
        for text in ['有30%的玩家认可，R2的问题是“我可能只加5%”。',
                     'R2的问题是“我只加5%”，另外有23人认可。',
                     'R2的问题是样本的“50%”没有说明。',
                     'R2的问题是“30%的样本”没有说明。']:
            with self.subTest(text=text):
                body = '# 合成报告\n\n' + text
                item = validated_items(body)[0]
                item['target'] = 'R2的问题是数值没有写清楚'
                with self.assertRaisesRegex(ValueError, '群体、分母'):
                    admit_item(item, body, packet_fixture(), '规则')
        body = '# 合成报告\n\nR2的问题是“我只加5%”。'
        item = validated_items(body)[0]
        item['target'] = 'R2的问题是数值没有写清楚'
        for change in [{'target': '数值没有写清楚'}, {'target': 'R3的问题是数值不清楚'},
                       {'required_source_refs': ['q1/r2', 'q1/r3']},
                       {'registration_contract': None}, {'kind': 'quantity'},
                       {'required_checks': ['meaning', 'scope']}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                admit_item({**item, **change}, body, packet_fixture(), '规则')

    def test_personal_value_exception_requires_explicit_actor_and_consistent_sources(self):
        text = 'R2玩家认为增益只有5%。'
        body = '# 合成报告\n\n' + text
        item = validated_items(body)[0]
        for change in [{'target': '增益只有5%。'}, {'required_source_refs': ['q1/r2', 'q1/r3']},
                       {'target': 'R3玩家认为增益只有5%。'}, {'registration_contract': None},
                       {'kind': 'quantity'}, {'required_checks': ['meaning', 'scope']}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                admit_item({**item, **change}, body, packet_fixture(), '规则')

    def test_player_value_quote_can_use_its_original_citation_label_without_repeating_name(self):
        body = '# 合成报告\n\nR2玩家说：“我可能只加了5%自己都不知道”。'
        raw = registration_fixture(body)
        raw['items'][0].update(original='“我可能只加了5%自己都不知道”', target='R2玩家认为卡牌增益没有写清数值')
        item = validate_registration(raw, body, ['F0001','F0002'], packet_fixture(),
            delivered_refs=['q1/r2'])['items'][0]
        tasks, local = admit_item(item, body, packet_fixture(), '规则')
        self.assertEqual(tasks[0]['snapshot']['precision'], 'meaning')
        self.assertFalse(any(row['kind']=='quantity' for row in local))
        for citations in ([], [{'raw_citation':'R3玩家','source_refs':['q1/r2']}]):
            with self.subTest(citations=citations), self.assertRaisesRegex(ValueError,'群体、分母'):
                admit_item({**item,'original_citations':citations}, body, packet_fixture(), '规则')

    def test_actual_respondent_counts_and_percentages_remain_blocked_when_registration_missing(self):
        for text in ['23人认可玩法。', '有30%的玩家认可玩法。',
                     '有23人认可玩法，R2玩家表示自己也认可。']:
            with self.subTest(text=text):
                body = '# 合成报告\n\n' + text
                raw = registration_fixture(body)
                raw['items'][0]['original_citations'] = []
                item = validate_registration(raw, body, [row['id'] for row in fragments(body)], packet_fixture(),
                    delivered_refs=[unit['ref'] for unit in packet_fixture()['source_units']])['items'][0]
                with self.assertRaisesRegex(ValueError, '群体、分母'):
                    admit_item(item, body, packet_fixture(), '规则')
                legacy = deepcopy(item)
                legacy.pop("registration_contract")
                with self.assertRaisesRegex(ValueError, "群体、分母"):
                    admit_item(legacy, body, packet_fixture(), "规则")

    def test_wording_admission_still_rejects_numeric_or_missing_material(self):
        for original in ["有23人认可玩法。", "60%的玩家认可玩法。", "共有24份反馈。", "有2位玩家认可。"]:
            with self.subTest(original=original):
                body = "# R3 玩家案例\n\n" + original
                item = validated_items(body)[0]
                item["verification_notes"] = [{"field": "wording", "detail": "仅有备注不能跳过明确数字"}]
                with self.assertRaisesRegex(ValueError, "群体、分母"):
                    admit_item(item, body, packet_fixture(), "规则")
        body = "# R3 玩家案例\n\n大多数英雄的大招已无惊喜。"
        item = validated_items(body)[0]
        for change in [{"context_complete": False}, {"gaps": [{"kind": "registration_missing", "blocks": "all"}]},
                       {"required_source_refs": ["q99/r99"]}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                admit_item({**item, **change}, body, packet_fixture(), "规则")

    def test_wording_revision_changes_only_C_compatibility_not_frozen_B(self):
        from app.schemas.report_audit import TARGET_PROTOCOL
        from app.services.report_audit_registration import REGISTRATION_FORMAT
        prior = fingerprint({"protocol": TARGET_PROTOCOL, "phase": "registration",
                             "format": REGISTRATION_FORMAT, "revision": "20261025.1"})
        self.assertNotEqual(stage_contract("registration"), prior)
        task = self.tasks()[0]
        before = deepcopy(task)
        batch_request([task], "规则", task["snapshot"]["route"])
        self.assertEqual(task, before)

    def test_notes_do_not_remove_existing_quantity_results_or_change_old_B_contract(self):
        packet, body, raw = metadata_quantity_fixture()
        raw["items"][0]["verification_notes"] = [{"field": "wording", "detail": "沿用样本原句"}]
        item = validate_registration(raw, body, [b["id"] for b in fragments(body)], packet,
                                     delivered_refs=[STATISTICS_METADATA_REF])["items"][0]
        tasks, local = admit_item(item, body, packet, "规则")
        self.assertFalse(tasks)
        self.assertEqual(local[0]["result"]["issues"], [])

    def test_unknown_capacity_never_admitted(self):
        with patch.object(config, "REPORT_AUDIT_CAPABILITIES", "{}"):
            with self.assertRaises(CapacityBlocked):
                route_for("meaning")

    def test_registration_workload_limit_requires_calibration_but_does_not_change_B_route(self):
        baseline = route_for("meaning")
        for value in (None, 0, -1, True, "20"):
            configured = json.loads(capabilities())
            if value is None:
                configured["registration"].pop("max_owner_fragments")
            else:
                configured["registration"]["max_owner_fragments"] = value
            with patch.object(config, "REPORT_AUDIT_CAPABILITIES", json.dumps(configured)):
                with self.assertRaisesRegex(CapacityBlocked, "主负责范围上限尚未校准"):
                    route_for("registration")
                self.assertEqual(route_for("meaning"), baseline)

    def test_only_specified_statistics_metadata_is_frozen_and_other_B_tasks_do_not_change(self):
        packet = metadata_packet_fixture()
        item = validated_metadata_item(packet)
        tasks, _ = admit_item(item, METADATA_BODY, packet, "规则")
        snapshot = tasks[0]["snapshot"]
        self.assertEqual(snapshot["allowed_source_refs"], [STATISTICS_METADATA_REF])
        self.assertEqual(snapshot["sources"][0]["original"], "总样本: 3, 有效样本: 3")
        self.assertIn("不是玩家发言", snapshot["scope_notice"])
        valid, errors = bind_results({"results": [result_row(tasks[0])]}, tasks)
        self.assertFalse(errors)
        self.assertIn(tasks[0]["id"], valid)
        changed = result_row(tasks[0])
        changed["source_refs"] = ["q1/r2"]
        self.assertTrue(bind_results({"results": [changed]}, tasks)[1])
        baseline = self.tasks()[0]
        with_metadata = admit_item(validated_items()[0], BODY, packet, "规则")[0][0]
        self.assertEqual(with_metadata, baseline)
        packet["statistics_markdown"] = "<metadata>被改过的统计</metadata>"
        self.assertEqual(validate_snapshot(tasks[0])["sources"][0]["original"], "总样本: 3, 有效样本: 3")
        tasks[0]["snapshot"]["sources"][0]["original"] += "偷偷改值"
        with self.assertRaisesRegex(ValueError, "快照"):
            validate_snapshot(tasks[0])

    def test_metadata_never_adds_a_player_or_an_answer_to_quantity_scope(self):
        quantity = {"question_keys": ["1"], "population": "all", "group": None,
                    "mode": "objective", "count_method": "nonempty", "operation": "count"}
        expected = quantity_scope(quantity, packet_fixture())
        actual = quantity_scope(quantity, metadata_packet_fixture())
        self.assertEqual(actual, expected)
        self.assertEqual(len(actual[0]), 3)

    def test_snapshot_tampering_blocks_send(self):
        task = self.tasks()[0]
        task["snapshot"]["sources"][0]["original"] += "偷偷添加支持"
        with self.assertRaisesRegex(ValueError, "快照"):
            validate_snapshot(task)

    def test_b_contract_change_blocks_request_but_c_only_change_does_not(self):
        task = self.tasks()[0]
        route = route_for("meaning")
        with patch("app.services.report_audit_registration.REGISTRATION_FORMAT", "新的C登记格式"):
            self.assertEqual(batch_request([task], "规则", route)["task_ids"], [task["id"]])
        with patch("app.services.report_audit_packing.RESULT_FORMAT", "新的B格式"):
            with self.assertRaisesRegex(CapacityBlocked, "固定任务不兼容"):
                batch_request([task], "规则", route)

    def test_each_batch_carries_full_sources_and_exact_per_task_permissions(self):
        tasks = self.tasks()
        route = route_for("meaning")
        batches, blocked = pack_tasks(tasks, "规则", route)
        self.assertFalse(blocked)
        self.assertEqual(sum(len(batch["task_ids"]) for batch in batches), 2)
        for batch in batches:
            payload = json.loads(batch["messages"][1]["content"])
            pool = {unit["ref"]: unit for unit in payload["source_pool"]}
            for target in payload["tasks"]:
                self.assertLessEqual(set(target["allowed_source_refs"]), pool.keys())
        # Repacking a single complete task into a separate request never relies
        # on any preceding request's source pool.
        for task in tasks:
            payload = json.loads(batch_request([task], "规则", route)["messages"][1]["content"])
            self.assertEqual(payload["source_pool"], task["snapshot"]["sources"])

    def test_protocol_feedback_is_task_bound_and_does_not_add_draft_or_change_materials(self):
        task = self.tasks()[0]
        before = deepcopy(task)
        initial = batch_request([task], "规则", task["snapshot"]["route"])
        task.update(state="waiting_retry", validation_feedback={"kind": "result_validation",
            "task_id": task["id"], "task_snapshot_hash": task["snapshot_hash"],
            "reason": "本目标使用了允许范围外的来源", "draft": {"verdict": "supported", "source_refs": ["not-allowed"]}})
        retry = batch_request([task], "规则", task["snapshot"]["route"])
        initial_payload = json.loads(initial["messages"][1]["content"])
        retry_payload = json.loads(retry["messages"][1]["content"])
        feedback = retry_payload["tasks"][0].pop("response_validation_feedback")
        self.assertEqual(feedback["previous_response_status"], "rejected")
        self.assertEqual(feedback["reason"], "本目标使用了允许范围外的来源")
        self.assertNotIn("draft", feedback)
        self.assertNotIn("verdict", feedback)
        self.assertEqual(initial_payload, retry_payload)
        self.assertEqual(initial["messages"][0], retry["messages"][0])
        self.assertEqual(task["snapshot"], before["snapshot"])
        self.assertEqual(task["snapshot_hash"], before["snapshot_hash"])
        self.assertGreater(retry["measurement"]["input_upper_estimate"], initial["measurement"]["input_upper_estimate"])
        task["validation_feedback"]["task_snapshot_hash"] = "another-task-hash"
        with self.assertRaisesRegex(ValueError, "反馈与固定任务不匹配"):
            batch_request([task], "规则", task["snapshot"]["route"])

    def test_one_unauthorized_result_does_not_erase_other_valid_result(self):
        tasks = self.tasks()
        rows = [result_row(task) for task in tasks]
        rows[0]["source_refs"] = tasks[1]["snapshot"]["allowed_source_refs"]
        valid, errors = bind_results({"results": rows}, tasks)
        self.assertEqual(set(valid), {tasks[1]["id"]})
        self.assertIn(tasks[0]["id"], errors)

    def test_background_gap_has_no_verdict_or_high_risk(self):
        task = self.tasks()[0]
        row = result_row(task)
        row.update(execution_status="unverifiable", verdict=None, risk=None, missing_context="缺跨题原因背景")
        valid, errors = bind_results({"results": [row]}, [task])
        self.assertFalse(errors)
        self.assertFalse(valid[task["id"]]["complete"])
        self.assertFalse(valid[task["id"]]["delivery_defect"])
        self.assertTrue(valid[task["id"]]["material_gap"])
        row["risk"] = "high"
        self.assertIn(task["id"], bind_results({"results": [row]}, [task])[1])

    def test_core_ambiguity_does_not_become_high_risk_but_independent_miscitation_survives(self):
        task = self.tasks()[0]
        self.assertEqual(task["snapshot"]["importance"], "core")
        original_refs = [ref for record in task["snapshot"]["source_records"]
                         if record["provenance"] == "original_citation"
                         for ref in record["source_refs"]]
        self.assertTrue(original_refs)
        cases = [("none", False, True), ("high", False, False), ("high", True, True)]
        for risk, independent_citation_issue, accepted in cases:
            with self.subTest(risk=risk, independent_citation_issue=independent_citation_issue):
                row = result_row(task, verdict="uncertain", risk=risk)
                row["reason"] = "完整原答对本命题有相反表达，不能唯一确定原意"
                if independent_citation_issue:
                    row["citation_issues"] = [{"source_refs": original_refs,
                        "reason": "合成独立错误：本条另外把该玩家的建议写成亲历，整体歧义不消除此错引"}]
                before_task, before_row = deepcopy(task), deepcopy(row)
                valid, errors = bind_results({"results": [row]}, [task])
                self.assertEqual(task, before_task)
                self.assertEqual(row, before_row)
                if accepted:
                    self.assertFalse(errors)
                    self.assertTrue(valid[task["id"]]["complete"])
                    self.assertEqual(valid[task["id"]]["verdict"], "uncertain")
                    self.assertEqual(valid[task["id"]]["citation_issues"], row["citation_issues"])
                else:
                    self.assertFalse(valid)
                    self.assertEqual(errors[task["id"]], "无有效问题不得产生高风险标记")

    def test_core_unsupported_claim_can_be_a_valid_issue(self):
        task = self.tasks()[0]
        valid, errors = bind_results({"results": [result_row(task, verdict="issue", risk="high")]}, [task])
        self.assertFalse(errors)
        self.assertEqual(valid[task["id"]]["verdict"], "issue")
        self.assertTrue(valid[task["id"]]["complete"])

    def test_supported_meaning_does_not_hide_valid_individual_citation_issue(self):
        task = self.tasks()[0]
        row = result_row(task, verdict="supported", risk="high")
        row["citation_issues"] = [{"source_refs": ["q1/r2"], "reason": "合成：原句整体有其他材料支持，但这一条错引"}]
        valid, errors = bind_results({"results": [row]}, [task])
        self.assertFalse(errors)
        self.assertEqual(valid[task["id"]]["verdict"], "supported")
        self.assertEqual(len(valid[task["id"]]["citation_issues"]), 1)
        row["source_refs"] = []
        self.assertIn(task["id"], bind_results({"results": [row]}, [task])[1])

    def test_without_original_citations_opposite_meaning_is_still_an_accepted_issue(self):
        body = BODY.replace("R2玩家认可玩法。", "R2玩家不认可玩法。")
        item = validated_items(body)[0]
        item["original_citations"] = []
        item["source_records"] = [{"provenance": "report_internal_link", "fragment_ids": item["fragment_ids"],
            "source_refs": ["q1/r2"], "relationship": "按玩家及题目登记指定材料"}]
        task = admit_item(item, body, packet_fixture(), "规则")[0][0]
        before = deepcopy(task)
        row = result_row(task, verdict="issue", risk="high")
        row["reason"] = "指定原回答说认可玩法，报告却写成不认可，语义方向相反。"
        valid, errors = bind_results({"results": [row]}, [task])
        self.assertFalse(errors)
        self.assertEqual(valid[task["id"]]["verdict"], "issue")
        self.assertEqual(valid[task["id"]]["citation_issues"], [])
        self.assertTrue(valid[task["id"]]["complete"])
        self.assertEqual(task, before)

    def test_internal_link_and_posthoc_sources_cannot_be_reported_as_original_citation_issues(self):
        for provenance in ("report_internal_link", "a_posthoc_supplement"):
            with self.subTest(provenance=provenance):
                item = validated_items()[0]
                item["original_citations"] = []
                item["source_records"] = [{"provenance": provenance, "fragment_ids": item["fragment_ids"],
                    "source_refs": ["q1/r2"], "relationship": "合成指定材料关联，不冒充正文原引用"}]
                task = admit_item(item, BODY, packet_fixture(), "规则")[0][0]
                row = result_row(task, verdict="issue", risk="high")
                row["citation_issues"] = [{"source_refs": ["q1/r2"], "reason": "合成非法返回：把指定材料当作原引用"}]
                before = deepcopy(row)
                valid, errors = bind_results({"results": [row]}, [task])
                self.assertFalse(valid)
                self.assertEqual(errors[task["id"]], "引用问题未对应正文原引用")
                self.assertEqual(row, before, "不得删掉真实返回字段来挽救无效结果")

    def test_mixed_source_provenance_keeps_real_original_citation_issues_independent(self):
        item = validated_items()[0]
        item["required_source_refs"].append("q2/r2")
        item["source_records"].append({"provenance": "report_internal_link", "fragment_ids": item["fragment_ids"],
            "source_refs": ["q2/r2"], "relationship": "同玩家背景材料"})
        task = admit_item(item, BODY, packet_fixture(), "规则")[0][0]
        row = result_row(task, verdict="supported", risk="high")
        row["citation_issues"] = [{"source_refs": ["q1/r2"], "reason": "合成独立原引用问题，整体原意支持不掩盖此问题"}]
        valid, errors = bind_results({"results": [row]}, [task])
        self.assertFalse(errors)
        self.assertEqual(valid[task["id"]]["citation_issues"], row["citation_issues"])
        row["citation_issues"][0]["source_refs"] = ["q2/r2"]
        valid, errors = bind_results({"results": [row]}, [task])
        self.assertFalse(valid)
        self.assertEqual(errors[task["id"]], "引用问题未对应正文原引用")

    def test_B_format_change_preserves_C_A_contracts_and_blocks_old_frozen_B_without_replacement(self):
        from app.services import report_audit_packing as packing
        upstream = {phase: stage_contract(phase) for phase in ("registration", "supplement")}
        with patch.object(packing, "RESULT_FORMAT", "合成旧版B返回契约"):
            task = self.tasks()[0]
            old_contract = stage_contract("meaning")
            self.assertEqual({phase: stage_contract(phase) for phase in upstream}, upstream)
        before = deepcopy(task)
        self.assertNotEqual(stage_contract("meaning"), old_contract)
        self.assertEqual({phase: stage_contract(phase) for phase in upstream}, upstream)
        with self.assertRaisesRegex(CapacityBlocked, "固定任务不兼容"):
            batch_request([task], "规则", task["snapshot"]["route"])
        self.assertEqual(task, before)

    def test_registration_compatibility_revision_preserves_fixed_B_and_supplement(self):
        from app.schemas.report_audit import TARGET_PROTOCOL
        from app.services import report_audit_packing as packing, report_audit_registration as registration
        old_registration = fingerprint({"protocol": TARGET_PROTOCOL, "phase": "registration",
            "format": registration.REGISTRATION_FORMAT, "revision": "20261023.1"})
        self.assertNotEqual(stage_contract("registration"), old_registration,
                            "登记材料及准入规则变化须使旧C契约不再兼容")
        unchanged = {phase: stage_contract(phase) for phase in ("meaning", "scope", "supplement")}
        # B now has an approved identity-receipt contract. Only a C-format
        # change must leave these current independent stage hashes unchanged.
        task = self.tasks()[0]
        self.assertEqual(task["snapshot"]["stage_contract_hash"], unchanged[task["snapshot"]["stage"]])
        before = deepcopy(task)
        with patch.object(registration, "REGISTRATION_FORMAT", registration.REGISTRATION_FORMAT + "\n合成C规则变体"):
            self.assertEqual({phase: stage_contract(phase) for phase in unchanged}, unchanged)
            batch_request([task], "规则", task["snapshot"]["route"])
        self.assertEqual(task, before, "C契约变化不能替换已冻结B任务")

    def test_meaning_comparison_keeps_materials_without_scope_output_instructions(self):
        item = validated_items()[0]
        item["comparison_targets"] = ["另一玩法"]
        task = admit_item(item, BODY, packet_fixture(), "原意规则")[0][0]
        before = deepcopy(task)
        request = batch_request([task], "原意规则", task["snapshot"]["route"])
        system = request["messages"][0]["content"]
        payload = json.loads(request["messages"][1]["content"])
        self.assertEqual(payload["tasks"][0]["comparison_targets"], ["另一玩法"])
        self.assertEqual(payload["source_pool"], task["snapshot"]["sources"])
        self.assertIn('"precision":"meaning"', system)
        self.assertIn("comparison_intervals=[]", system)
        self.assertNotIn("scope分片输出interval=", system)
        self.assertNotIn('"precision":"meaning|exact|rough"', system)
        self.assertEqual(task, before)

    def test_scope_batch_keeps_required_interval_instructions_and_fixed_precision(self):
        item = validated_items()[0]
        item["quantity"] = {"question_keys": ["1"], "mode": "subjective", "count_method": "semantic",
                            "population": "all", "predicate": "明确认可", "scope_text": "多数",
                            "group": None, "reported_count": 23, "comparison_targets": []}
        tasks, _ = admit_item(item, BODY, packet_fixture(), "范围规则")
        task = next(task for task in tasks if task["snapshot"]["stage"] == "scope")
        before = deepcopy(task)
        request = batch_request([task], "范围规则", task["snapshot"]["route"])
        system = request["messages"][0]["content"]
        self.assertIn('"precision":"rough"', system)
        self.assertIn("scope分片输出interval=", system)
        self.assertIn("quantity.comparison_targets", system)
        self.assertNotIn("本批只执行stage=meaning", system)
        self.assertEqual(json.loads(request["messages"][1]["content"])["source_pool"], task["snapshot"]["sources"])
        self.assertEqual(task, before)

    def test_meaning_instruction_change_does_not_rewrite_other_stage_contracts(self):
        from app.services import report_audit_packing as packing
        task = self.tasks()[0]
        before = deepcopy(task)
        other = {phase: stage_contract(phase) for phase in ("registration", "supplement", "scope")}
        with patch.object(packing, "MEANING_RESULT_RULES", packing.MEANING_RESULT_RULES + "合成规则变更"):
            self.assertEqual(other, {phase: stage_contract(phase) for phase in other})
            with self.assertRaisesRegex(CapacityBlocked, "固定任务不兼容"):
                batch_request([task], "规则", task["snapshot"]["route"])
        self.assertEqual(task, before)

    def test_malformed_independent_rows_do_not_discard_valid_results(self):
        tasks = self.tasks()
        rows = [{"task_id": ["bad-type"]}, result_row(tasks[0]), result_row(tasks[1])]
        rows[2]["citation_issues"] = [True]
        valid, errors = bind_results({"results": rows}, tasks)
        self.assertEqual(set(valid), {tasks[0]["id"]})
        self.assertIn(tasks[1]["id"], errors)

    def test_range_cannot_use_just_cited_players_or_cross_question_members(self):
        item = validated_items()[0]
        item["quantity"] = {"question_keys": ["1"], "mode": "subjective", "count_method": "semantic",
                            "population": "all", "predicate": "明确认可", "scope_text": "多数", "group": None,
                            "reported_count": 23, "comparison_targets": []}
        tasks, _ = admit_item(item, BODY, packet_fixture(), "规则")
        scope = [task for task in tasks if task["snapshot"]["stage"] == "scope"]
        self.assertEqual({player for task in scope for player in task["snapshot"]["players"]}, set(packet_fixture()["players"]))
        self.assertTrue(all(unit["question_key"] == "1" for task in scope for unit in task["snapshot"]["sources"]))
        for task in scope:
            row = result_row(task)
            row["interval"] = [1, 2]
            task["result"] = bind_results({"results": [row]}, [task])[0][task["id"]]
        result = aggregate_scope(scope)
        self.assertTrue(result["complete"])
        self.assertIn("23人未作精确核验", result["reason"])
        self.assertEqual(result["verdict"], "uncertain")

    def test_scope_gap_does_not_admit_scope_or_prevent_independent_meaning(self):
        item = validated_items()[0]
        item["quantity"] = {"question_keys": [], "mode": "subjective", "population": "all"}
        item["gaps"] = [{"gap_id": "scope", "kind": "scope_unclear", "detail": "题目待明确", "blocks": "quantity", "fields": ["question_keys"]}]
        with self.assertRaises(ValueError):
            admit_item(item, BODY, packet_fixture(), "规则")
        tasks, _ = admit_item(item, BODY, packet_fixture(), "规则", stage_filter="meaning")
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["snapshot"]["excluded_checks"], ["quantity"])
        item.update(pending_scope=True, frozen_at="synthetic", frozen_task_ids=[tasks[0]["id"]], gaps=[], quantity=None)
        with self.assertRaisesRegex(ValueError, "删除数量"):
            admit_item(item, BODY, packet_fixture(), "规则", stage_filter="quantity")


class WriterBFormatIsolation(unittest.IsolatedAsyncioTestCase):
    async def test_B08_background_binding_preserves_citation_and_uses_recorded_delivery_proof(self):
        from pathlib import Path
        import tempfile
        from app.services import report_audit_jobs as jobs
        from app.storage.report_audit_jobs import JobStore
        from tests.test_report_audit_target_jobs import create_fixture, JobTests
        phases, snapshots, ids = [], {}, []
        original_apply = jobs._apply_b_response
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()), \
             patch.object(config, 'FEISHU_LOGIN_REQUIRED', False), \
             patch.object(config, 'REPORT_AUDIT_RETRY_SECONDS', 0), \
             patch.object(jobs, '_require_binding'):
            store = JobStore(Path(folder) / 'jobs')
            job = create_fixture(store)
            async def collect(messages, **options):
                payload = json.loads(messages[1]['content'])
                answer, model = await JobTests.collector(self, messages, **options)
                if 'owner_fragments' in payload:
                    phases.append('C')
                    return answer, model
                phases.append('B')
                response = json.loads(answer)
                for index, row in enumerate(response['results']):
                    ids.append(row['task_id'])
                    row.update(execution_status='unverifiable', verdict=None, risk=None,
                               missing_context='合成缺背景，同时保留独立来源问题')
                    if index == 0:
                        row['source_refs'] = []
                    else:
                        original_refs = [ref for record in payload['tasks'][index]['source_records']
                                         if record['provenance'] == 'original_citation' for ref in record['source_refs']]
                        self.assertTrue(original_refs)
                        row['citation_issues'] = [{'source_refs': original_refs, 'reason': '合成独立错引'}]
                return json.dumps(response, ensure_ascii=False), model
            def apply_with_synthetic_omission(identifier, token, task_ids, value, *, store):
                # Inject a recorded sender omission, not a change to the frozen
                # task or materials. No real model request is made in this test.
                def omit(current):
                    snapshots.update({key: deepcopy(current['tasks'][key]['snapshot']) for key in task_ids})
                    call = next(row for row in reversed(current['calls']) if row['state'] == 'received' and row['collection'] == 'tasks')
                    payload = json.loads(call['request'][1]['content'])
                    missing = set(current['tasks'][ids[0]]['snapshot']['allowed_source_refs'])
                    payload['source_pool'] = [unit for unit in payload['source_pool'] if unit['ref'] not in missing]
                    call['request'][1]['content'] = json.dumps(payload, ensure_ascii=False)
                    call['request_hash'] = fingerprint(call['request'])
                jobs._mutate(store, identifier, omit, token=token)
                return original_apply(identifier, token, task_ids, value, store=store)
            with patch.object(jobs, '_apply_b_response', side_effect=apply_with_synthetic_omission):
                await jobs.run_job(job['id'], store=store, collect=collect, get_key=lambda _: 'synthetic')
            done = store.read(job['id'])
        self.assertEqual(phases, ['C', 'B'])
        self.assertEqual(done['state'], 'ended', done['reason'])
        self.assertTrue(done['tasks'][ids[0]]['result']['delivery_defect'])
        self.assertFalse(done['tasks'][ids[0]]['result']['material_gap'])
        self.assertFalse(done['tasks'][ids[1]]['result']['delivery_defect'])
        self.assertTrue(done['tasks'][ids[1]]['result']['citation_issues'])
        self.assertEqual({key: task['snapshot'] for key, task in done['tasks'].items()}, snapshots)
        self.assertEqual(done['frozen'], job['frozen'])
        self.assertEqual(done['body_hash'], job['body_hash'])

    async def test_B07_empty_support_retries_only_rejected_frozen_task(self):
        from pathlib import Path
        import tempfile
        from app.services import report_audit_jobs as jobs
        from app.storage.report_audit_jobs import JobStore
        from tests.test_report_audit_target_jobs import create_fixture, JobTests
        phases, batches, rejected = [], [], []
        completed_before_retry = {}
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()), \
             patch.object(config, 'FEISHU_LOGIN_REQUIRED', False), \
             patch.object(config, 'REPORT_AUDIT_RETRY_SECONDS', 0), \
             patch.object(jobs, '_require_binding'):
            store = JobStore(Path(folder) / 'jobs')
            job = create_fixture(store)
            async def collect(messages, **options):
                payload = json.loads(messages[1]['content'])
                answer, model = await JobTests.collector(self, messages, **options)
                if 'owner_fragments' in payload:
                    phases.append('C')
                    return answer, model
                phases.append('B')
                batches.append([task['task_id'] for task in payload['tasks']])
                response = json.loads(answer)
                if len(batches) == 1:
                    rejected.append(response['results'][0]['task_id'])
                    response['results'][0]['source_refs'] = []
                else:
                    self.assertEqual(batches[-1], rejected)
                    self.assertIn('缺指定材料依据', payload['tasks'][0]['response_validation_feedback']['reason'])
                    saved = store.read(job['id'])
                    completed_before_retry.update({key: deepcopy(task) for key, task in saved['tasks'].items()
                                                   if task['state'] == 'completed'})
                return json.dumps(response, ensure_ascii=False), model
            await jobs.run_job(job['id'], store=store, collect=collect, get_key=lambda _: 'synthetic-key')
            done = store.read(job['id'])
        self.assertEqual(done['state'], 'ended', done['reason'])
        self.assertEqual(phases, ['C', 'B', 'B'])
        self.assertEqual([len(batch) for batch in batches], [2, 1])
        self.assertEqual(len(completed_before_retry), 1)
        for key, task in completed_before_retry.items():
            self.assertEqual(done['tasks'][key], task)
        self.assertEqual(done['body_hash'], job['body_hash'])
        self.assertTrue(all(task['result']['source_refs'] for task in done['tasks'].values()))

    async def test_B_format_cannot_change_A_first_request_parameters_or_saved_body(self):
        from app.services import report_audit_packing as packing
        from app.services.report_postwrite_pipeline import write_target_body
        frozen = frozen_fixture()
        before = deepcopy(frozen)
        seen = []
        async def collect(request, **options):
            seen.append((deepcopy(request), {key: deepcopy(options[key]) for key in
                ("models", "max_tokens", "reasoning_effort", "max_http_attempts")}))
            return BODY, config.LLM_POSTWRITE_MODEL
        first = await write_target_body(frozen, prompts={"writer": "现有A写作要求"}, collect=collect)
        with patch.object(packing, "RESULT_FORMAT", "合成另一版B返回契约"):
            second = await write_target_body(frozen, prompts={"writer": "现有A写作要求"}, collect=collect)
        self.assertEqual(seen[0], seen[1])
        self.assertEqual(first["draft"], BODY)
        self.assertEqual(second["draft"], BODY)
        self.assertEqual(frozen, before)


class ObjectiveQuantityTests(unittest.TestCase):
    def packet(self, options):
        question = {"key": "choice", "type": "multi_choice", "selected": True,
                    "definition": {"options": options, "value_aliases": {"A": ["Alpha"]}}}
        return {"questions": [question], "players": ["P2", "P3", "P4"], "source_units": [
            {"ref": "q1/r2", "player": "P2", "question_key": "choice", "original": '["A","B"]'},
            {"ref": "q1/r3", "player": "P3", "question_key": "choice", "original": '{"A": true, "B": false}'},
            {"ref": "q1/r4", "player": "P4", "question_key": "choice", "original": "Alpha"}]}

    def task(self, **extra):
        return {"id": "objective", "question_keys": ["choice"], "mode": "objective", "count_method": "selection",
                "population": "all", "group": None, "exact_values": ["A"], "reported_count": 3, **extra}

    def test_array_dictionary_and_object_options_preserve_same_count(self):
        for options in (["A", "B"], {"rawA": "A", "rawB": "B"}, [{"value": "rawA", "label": "A"}, {"value": "rawB", "label": "B"}]):
            packet = self.packet(options)
            players, units = quantity_scope(self.task(), packet)
            result = exact_quantity(self.task(), packet, players, units)
            self.assertEqual(result["count"], 3)
            self.assertEqual(result["issues"], [])
            self.assertEqual(result["input_snapshot"]["sources"], packet["source_units"])

    def test_unknown_mapping_does_not_become_zero_count(self):
        packet = self.packet(["A", "B"])
        packet["source_units"][0]["original"] = '["unknown"]'
        players, units = quantity_scope(self.task(), packet)
        with self.assertRaisesRegex(ValueError, "已确认映射"):
            exact_quantity(self.task(), packet, players, units)
        packet["questions"][0]["definition"] = {"options": []}
        with self.assertRaisesRegex(ValueError, "不能默认0人"):
            exact_quantity(self.task(), packet, players, units)

    def test_multiselect_group_uses_declared_aliases_and_correct_denominator(self):
        packet = self.packet(["A", "B"])
        task = self.task(group={"question_key": "choice", "values": ["B"]}, exact_values=["A"], reported_count=1, reported_denominator=1)
        players, units = quantity_scope(task, packet)
        self.assertEqual(players, ["P2"])
        self.assertEqual(exact_quantity(task, packet, players, units)["issues"], [])

    def test_percentage_precision_is_exact_not_a_global_one_percent_tolerance(self):
        packet = self.packet(["A", "B"])
        task = self.task(exact_values=["B"], reported_count=1, reported_percent=33.3, precision_digits=1)
        players, units = quantity_scope(task, packet)
        self.assertFalse(exact_quantity(task, packet, players, units)["issues"])
        task["reported_percent"] = 34.0
        self.assertTrue(exact_quantity(task, packet, players, units)["issues"])

    def test_means_order_and_ties_follow_same_display_precision(self):
        packet = {"players": ["P2", "P3"], "questions": [
            {"key": key, "type": "scale", "selected": True, "definition": {}} for key in ("a", "b")],
            "source_units": [{"ref": key + player, "player": player, "question_key": key, "original": value}
                for key, player, value in (("a", "P2", "2"), ("a", "P3", "4"), ("b", "P2", "4"), ("b", "P3", "6"))]}
        task = self.task(question_keys=["a"], operation="mean", reported_value=3.0, precision_digits=2)
        players, units = quantity_scope(task, packet)
        self.assertFalse(exact_quantity(task, packet, players, units)["issues"])
        task.update(question_keys=["a", "b"], operation="rank", metric="mean", reported_order=["a", "b"], relation="descending")
        players, units = quantity_scope(task, packet)
        self.assertTrue(exact_quantity(task, packet, players, units)["issues"])
        task["reported_order"] = ["b", "a"]
        self.assertFalse(exact_quantity(task, packet, players, units)["issues"])


class IntegerOnlyPrecisionTests(unittest.TestCase):
    def count_case(self, count, *, selection=False, precision="omitted"):
        key = "1"
        question = {"key": key, "title": "合成计数题", "selected": True,
                    "type": "single_choice" if selection else "open_text",
                    "definition": {"options": ["认可", "未认可"]} if selection else {}}
        players = [f"P{row:05d}" for row in range(2, 80)]
        units = [{"ref": f"q1/r{row}", "player": player, "source_row": row, "question_key": key,
                  "original": ("认可" if n < count else "未认可") if selection else "合成完整原答",
                  "kind": "objective_selection" if selection else "open_text",
                  "question": {"original": "合成计数题", "type": question["type"]}}
                 for n, (row, player) in enumerate(zip(range(2, 80), players)) if selection or n < count]
        packet = {"questions": [question], "players": players, "source_units": units,
                  "statistics_markdown": "", "statistics": {}}
        quantity = {"operation": "count", "question_keys": [key], "mode": "objective" if selection else "subjective",
                    "count_method": "selection" if selection else "nonempty", "population": "all", "group": None,
                    "exact_values": ["认可"] if selection else [], "reported_count": count,
                    "reported_denominator": 78, "reported_percent": None, "scope_text": "", "comparison_targets": []}
        if precision != "omitted":
            quantity["precision_digits"] = precision
        body = f"# 合成计数报告\n\n共有{count}人对应这一计数。"
        raw = {"items": [{"item_id": "N", "original": body.split("\n\n")[1], "fragment_ids": ["F0002"],
            "target": "明确选项人数" if selection else "非空原答玩家人数", "kind": "quantity", "importance": "core",
            "business_role": "合成数量依据", "required_source_refs": [unit["ref"] for unit in units],
            "required_checks": ["source", "quantity"], "context_complete": True, "original_citations": [],
            "report_internal_links": [], "gaps": [], "quantity": quantity}], "coverage": [
                {"fragment_id": "F0001", "disposition": "no_claim", "item_ids": [], "reason": "标题"},
                {"fragment_id": "F0002", "disposition": "registered", "item_ids": ["N"]}], "context_requests": {}}
        return packet, body, raw

    def test_integer_count_missing_null_zero_two_admits_without_mutating_registration_or_snapshot(self):
        for count, selection in ((9, False), (35, False), (67, False), (67, True)):
            for digits in ("omitted", None, 0, 2):
                with self.subTest(count=count, selection=selection, precision=digits):
                    packet, body, raw = self.count_case(count, selection=selection, precision=digits)
                    before = deepcopy((packet, body, raw))
                    item = validate_registration(raw, body, ["F0001", "F0002"], packet,
                        delivered_refs=[unit["ref"] for unit in packet["source_units"]])["items"][0]
                    tasks, local = admit_item(item, body, packet, "规则")
                    self.assertEqual(tasks, [])
                    result = next(row["result"] for row in local if row["kind"] == "quantity")
                    self.assertEqual((result["count"], result["denominator"], result["issues"]), (count, 78, []))
                    self.assertEqual(result["input_snapshot"]["task"], {**raw["items"][0]["quantity"], "id": item["id"]})
                    self.assertEqual(result["input_hash"], fingerprint(result["input_snapshot"]))
                    self.assertEqual((packet, body, raw), before)

    def test_integer_count_explicit_invalid_precision_still_blocks(self):
        for digits in (True, False, -1, 7, 1.5, "0", [], {}):
            with self.subTest(precision=digits):
                packet, _, raw = self.count_case(9, precision=digits)
                task = {**raw["items"][0]["quantity"], "id": "bad-precision"}
                players, units = quantity_scope(task, packet)
                before = deepcopy(task)
                with self.assertRaisesRegex(ValueError, "数量显示精度"):
                    exact_quantity(task, packet, players, units)
                self.assertEqual(task, before)

    def test_integer_count_and_denominator_keep_exact_integer_checks_for_null_and_missing_precision(self):
        for count, selection in ((9, False), (35, False), (67, False), (67, True)):
            for digits in ("omitted", None, 0, 2):
                packet, _, raw = self.count_case(count, selection=selection, precision=digits)
                base = {**raw["items"][0]["quantity"], "id": "wrong-integer"}
                players, units = quantity_scope(base, packet)
                for field, actual in (("reported_count", count), ("reported_denominator", 78)):
                    for wrong in (actual - 1, actual + 1, float(actual), True):
                        with self.subTest(count=count, selection=selection, precision=digits, field=field, value=wrong):
                            task = {**deepcopy(base), field: wrong}
                            before = deepcopy(task)
                            result = exact_quantity(task, packet, players, units)
                            self.assertEqual(len(result["issues"]), 1)
                            self.assertTrue(result["issues"][0].startswith(field + ":"))
                            self.assertEqual(task, before)

    def test_percent_mean_rank_comparison_still_require_precision_and_keep_error_detection(self):
        packet, _, raw = self.count_case(67, selection=True)
        percent = {**raw["items"][0]["quantity"], "id": "percent", "reported_percent": 85.90}
        scales = {"players": ["P2", "P3"], "questions": [
            {"key": key, "type": "scale", "selected": True} for key in ("a", "b")], "source_units": [
                {"ref": key + player, "player": player, "question_key": key, "original": value}
                for key, player, value in (("a", "P2", "1"), ("a", "P3", "2"), ("b", "P2", "2"), ("b", "P3", "3"))]}
        mean = {"id": "mean", "operation": "mean", "question_keys": ["a"], "mode": "objective", "population": "all", "reported_value": 1.50}
        rank = {**mean, "operation": "rank", "question_keys": ["a", "b"], "metric": "mean", "reported_order": ["b", "a"], "relation": "descending"}
        for task, material in ((percent, packet), ({**percent, "reported_percent": 0}, packet),
                               (mean, scales), (rank, scales), ({**rank, "operation": "comparison"}, scales)):
            players, units = quantity_scope(task, material)
            for digits in ("omitted", None):
                candidate = deepcopy(task)
                if digits != "omitted":
                    candidate["precision_digits"] = digits
                with self.subTest(operation=task["operation"], percent=task.get("reported_percent"), precision=digits):
                    with self.assertRaisesRegex(ValueError, "数量显示精度"):
                        exact_quantity(candidate, material, players, units)
        for task, material, change in ((percent, packet, {"reported_percent": 85.91}),
                (mean, scales, {"reported_value": 1.51}), (rank, scales, {"reported_order": ["a", "b"]}),
                ({**rank, "operation": "comparison"}, scales, {"reported_order": ["a", "b"]})):
            task = {**task, "precision_digits": 2}
            players, units = quantity_scope(task, material)
            with self.subTest(operation=task["operation"]):
                self.assertEqual(exact_quantity(task, material, players, units)["issues"], [])
                self.assertTrue(exact_quantity({**task, **change}, material, players, units)["issues"])


class MetadataAndRestrictionQuantityTests(unittest.TestCase):
    def setUp(self):
        self.cap = patch.object(config, "REPORT_AUDIT_CAPABILITIES", capabilities())
        self.cap.start()
        self.addCleanup(self.cap.stop)

    def metadata_item(self):
        packet, body, value = metadata_quantity_fixture()
        item = validate_registration(value, body, ["F0001", "F0002"], packet,
            delivered_refs=[STATISTICS_METADATA_REF])["items"][0]
        return packet, body, item

    def test_total_and_valid_sample_fields_use_metadata_not_answer_or_player_count(self):
        packet, body, item = self.metadata_item()
        self.assertEqual(len(packet["players"]), 3)
        with patch.object(config, "REPORT_AUDIT_CAPABILITIES", "{}"):
            tasks, local = admit_item(item, body, packet, "规则")
        self.assertEqual(tasks, [], "显式样本数量由本地检查，不发送B")
        result = next(row["result"] for row in local if row["kind"] == "quantity")
        self.assertEqual(result["computed"], {"total_samples": 10, "valid_samples": 8})
        self.assertEqual(result["issues"], [])
        self.assertIsNone(result["denominator"])
        self.assertEqual(result["input_snapshot"]["players"], [])
        self.assertEqual([unit["ref"] for unit in result["input_snapshot"]["sources"]], [STATISTICS_METADATA_REF])

    def test_each_explicit_metadata_field_reports_its_own_error_without_changing_reported_values(self):
        packet, _, item = self.metadata_item()
        for field in ("total_samples", "valid_samples"):
            task = {**deepcopy(item["quantity"]), "id": item["id"]}
            row = next(row for row in task["metadata_counts"] if row["field"] == field)
            row["reported_count"] = 3
            before = deepcopy(task)
            result = exact_metadata_quantity(task, packet)
            self.assertEqual(len(result["issues"]), 1)
            self.assertIn(field, result["issues"][0])
            self.assertEqual(task, before)
            self.assertEqual(result["input_hash"], fingerprint(result["input_snapshot"]))

    def test_metadata_local_snapshot_is_frozen_and_missing_or_conflicting_source_blocks(self):
        packet, body, item = self.metadata_item()
        result = next(row["result"] for row in admit_item(item, body, packet, "规则")[1] if row["kind"] == "quantity")
        frozen = deepcopy(result)
        for markdown in ("", "<metadata>总样本: 10, 有效样本: 8</metadata>" * 2,
                         "<metadata>总样本: 10, 有效样本: 8, 全空被排除: 9 条</metadata>"):
            packet["statistics_markdown"] = markdown
            with self.assertRaises(ValueError):
                admit_item(item, body, packet, "规则")
        self.assertEqual(result, frozen)
        self.assertEqual(fingerprint(result["input_snapshot"]), result["input_hash"])

    def test_metadata_basis_does_not_fall_back_to_ordinary_question_or_inferred_total(self):
        packet, _, item = self.metadata_item()
        for change in ({"metadata_source_ref": "q1/r2"}, {"question_keys": ["1"]},
                       {"metadata_counts": [{"field": "total", "reported_count": 3}]},
                       {"metadata_counts": [{"field": "total_samples", "reported_count": True}]}):
            task = {**deepcopy(item["quantity"]), "id": item["id"], **change}
            with self.subTest(change=change), self.assertRaises(ValueError):
                exact_metadata_quantity(task, packet)

    def test_nonempty_still_uses_any_question_union_without_executing_predicate_AND(self):
        packet = packet_fixture()
        for unit in packet["source_units"]:
            if (unit["question_key"], unit["source_row"]) in {("1", 2), ("2", 3)}:
                unit["original"] = ""
        task = {"id": "union", "question_keys": ["1", "2"], "population": "all", "group": None,
            "mode": "objective", "count_method": "nonempty", "predicate": "两题同时非空", "reported_count": 3, "scope_text": ""}
        players, units = quantity_scope(task, packet)
        result = exact_quantity(task, packet, players, units)
        self.assertEqual(result["count"], 3)
        self.assertEqual(result["issues"], [])

    def test_correct_group_count_does_not_accept_exclusive_restriction_with_outside_answer(self):
        packet, body, value = exclusive_quantity_fixture()
        items = validate_registration(value, body, ["F0001", "F0002"], packet,
            delivered_refs=[unit["ref"] for unit in packet["source_units"]])["items"]
        count, restriction = items
        tasks, local = admit_item(count, body, packet, "规则")
        self.assertEqual(tasks, [])
        result = next(row["result"] for row in local if row["kind"] == "quantity")
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["excluded_checks"], ["exclusive_scope"])
        self.assertEqual(result["scope_restriction_item_ids"], ["ONLY"])
        restriction_tasks, _ = admit_item(restriction, body, packet, "规则")
        self.assertEqual(len(restriction_tasks), 1)
        snapshot = restriction_tasks[0]["snapshot"]
        self.assertEqual(snapshot["stage"], "meaning")
        self.assertIn("q1/r4", snapshot["allowed_source_refs"], "组外实际作答必须交独立B，不随组内计数过滤")
        row = result_row(restriction_tasks[0], verdict="issue", risk="high")
        valid, errors = bind_results({"results": [row]}, restriction_tasks)
        self.assertFalse(errors)
        self.assertEqual(valid[restriction_tasks[0]["id"]]["verdict"], "issue")

    def test_pending_restriction_sources_are_not_completed_by_correct_local_count(self):
        packet, body, value = exclusive_quantity_fixture()
        value["context_requests"] = {"source_refs": ["q1/r4"]}
        items = validate_registration(value, body, ["F0001", "F0002"], packet,
            delivered_refs=[unit["ref"] for unit in packet["source_units"] if unit["ref"] != "q1/r4"])["items"]
        self.assertFalse(admit_item(items[0], body, packet, "规则")[0])
        with self.assertRaisesRegex(ValueError, "必要材料尚未完整"):
            admit_item(items[1], body, packet, "规则")
        self.assertTrue(items[1]["gaps"])
