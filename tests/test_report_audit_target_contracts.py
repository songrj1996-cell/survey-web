"""Contract controls for A protection, C responsibility and source provenance."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from app.core import config
from app.services.report_postwrite_inputs import fingerprint
from app.services.report_postwrite_audit import messages
from app.services.report_postwrite_pipeline import write_target_body
from app.services.report_audit_registration import (
    fragments, registration_payload, validate_registration, supplement_request, apply_supplement,
    frozen_registration_reference,
    preserve_disclosed_scope,
    registration_sources, statistics_metadata, STATISTICS_METADATA_REF, REGISTRATION_CONTRACT, REGISTRATION_FORMAT,
)


BODY = "# 合成报告\n\nR2玩家认可玩法。\n\nR3玩家不愿继续参与。"


def representativeness_material_fixture(refs=None):
    body = '# 合成报告\n\nR2提出这个看法，这是个别观点。\n\nR3玩家不愿继续参与。'
    packet = packet_fixture()
    raw = registration_fixture(body)
    raw['items'][0].update(importance='supplementary', business_role='案例的代表性限定，不影响主要结论',
        target='R2提出的看法是个别观点',
        required_source_refs=list(refs) if refs is not None else ['@question/1', '@question/2'])
    return body, packet, raw


class B15OccurrenceContracts(unittest.TestCase):
    def fixture(self, *, separate=False):
        sentence = 'R2玩家认可玩法。'
        body = '# 🎮合成报告\n\n' + sentence + ('\n\n' if separate else '随后再次记录：') + sentence
        raw = registration_fixture(body)
        raw['items'] = raw['items'][:1]
        raw['items'][0].update(original=sentence, target=sentence,
            fragment_ids=[row['id'] for row in fragments(body) if not row['text'].startswith('#')])
        for row in raw['coverage']:
            if row['disposition'] == 'registered': row['item_ids'] = [raw['items'][0]['item_id']]
        return body, raw

    def validate(self, body, raw, **options):
        packet = packet_fixture()
        return validate_registration(raw, body, [row['id'] for row in fragments(body)], packet,
            delivered_refs=[row['ref'] for row in registration_sources(packet)], **options)

    def test_B15_same_paragraph_repetition_is_rejected_without_unique_selection(self):
        body, raw = self.fixture()
        before = deepcopy(raw)
        with self.assertRaisesRegex(ValueError, '唯一位置'):
            self.validate(body, raw)
        self.assertEqual(raw, before)

    def test_B15_explicit_second_occurrence_uses_unicode_codepoints(self):
        body, raw = self.fixture()
        start = body.rfind(raw['items'][0]['original'])
        span = {'start': start, 'end': start + len(raw['items'][0]['original']), 'offset_unit': 'unicode_codepoints'}
        raw['items'][0]['original_span'] = span
        item = self.validate(body, raw)['items'][0]
        self.assertEqual(item['original_span'], span)
        self.assertEqual(item['locations'], [{**span, 'fragment_ids': ['F0002']}])

    def test_B15_selected_paragraph_alone_can_make_repeated_sentence_unique(self):
        body, raw = self.fixture(separate=True)
        raw['items'][0]['fragment_ids'] = ['F0003']
        raw['coverage'][1] = {'fragment_id': 'F0002', 'disposition': 'no_claim', 'item_ids': [], 'reason': '本条另指下一段'}
        item = self.validate(body, raw)['items'][0]
        self.assertEqual(len(item['locations']), 1)
        self.assertEqual(item['locations'][0]['start'], body.rfind(item['original']))

    def test_B15_invalid_or_outside_span_never_falls_back_to_first_match(self):
        body, raw = self.fixture(separate=True)
        start = body.rfind(raw['items'][0]['original']); end = start + len(raw['items'][0]['original'])
        good = {'start': start, 'end': end, 'offset_unit': 'unicode_codepoints'}
        for span in (None, {}, {**good, 'start': True}, {**good, 'start': float(start)},
                     {**good, 'end': end + 1}, {**good, 'start': start + 1},
                     {**good, 'offset_unit': 'utf16'}, {**good, 'extra': 'untrusted'}):
            with self.subTest(span=span):
                raw['items'][0]['original_span'] = span
                with self.assertRaisesRegex(ValueError, '原句位置'):
                    self.validate(body, raw)
        raw['items'][0].update(original_span=good, fragment_ids=['F0002'])
        raw['coverage'][2] = {'fragment_id': 'F0003', 'disposition': 'no_claim', 'item_ids': [], 'reason': '辅助范围'}
        with self.assertRaisesRegex(ValueError, '原句位置'):
            self.validate(body, raw)

    def test_B15_unique_context_and_unchanged_frozen_reference_remain_usable(self):
        body, raw = self.fixture()
        raw['items'][0]['original'] = fragments(body)[1]['text']
        item = self.validate(body, raw)['items'][0]
        self.assertEqual(len(item['locations']), 1)
        owners = [row['id'] for row in fragments(body)]
        item.update(frozen_at='synthetic', registration_batch_id=fingerprint(owners)[:24])
        prior = deepcopy(item)
        raw['items'] = [frozen_registration_reference(item, body, owners)]
        self.assertEqual(self.validate(body, raw, frozen_items=[item])['items'][0]['locations'], prior['locations'])
        self.assertEqual(item, prior)


class RepresentativenessMaterialContracts(unittest.TestCase):
    def validate(self, body, packet, raw):
        return validate_registration(raw, body, [b['id'] for b in fragments(body)], packet,
            delivered_refs=[u['ref'] for u in registration_sources(packet)])

    def test_ordinary_comparison_preserves_all_explicit_question_materials(self):
        body, packet, raw = representativeness_material_fixture()
        before = deepcopy(raw)
        checked = self.validate(body, packet, raw)
        self.assertEqual(set(checked['items'][0]['required_source_refs']), {u['ref'] for u in packet['source_units']})
        self.assertEqual(checked['items'][0]['importance'], 'supplementary')
        self.assertEqual(checked['items'][0]['target'], raw['items'][0]['target'])
        self.assertEqual(raw, before)

    def test_keyword_does_not_make_program_guess_reject_or_expand_the_C_range(self):
        body, packet, raw = representativeness_material_fixture(['q1/r2'])
        checked = self.validate(body, packet, raw)
        # Structural acceptance is not semantic adequacy. The real C selection
        # needs a model effect test; the program must not infer a group by word.
        self.assertEqual(checked['items'][0]['required_source_refs'], ['q1/r2'])
        self.assertEqual(checked['items'][0]['importance'], 'supplementary')


class BusinessRoleImportanceContracts(unittest.TestCase):
    def test_explicit_core_action_fact_keeps_C_grade_and_target(self):
        body, packet, raw = representativeness_material_fixture(['q1/r2'])
        raw['items'][0].update(importance='core',
            business_role='直接影响是否保留该设计的事实前提，不是建议动作本身')
        before = deepcopy(raw)
        checked = validate_registration(raw, body, [b['id'] for b in fragments(body)], packet,
            delivered_refs=[u['ref'] for u in registration_sources(packet)])
        self.assertEqual(checked['items'][0]['importance'], 'core')
        self.assertEqual(checked['items'][0]['target'], raw['items'][0]['target'])
        self.assertEqual(checked['items'][0]['required_source_refs'], ['q1/r2'])
        self.assertEqual(raw, before)

    def test_action_direction_words_do_not_upgrade_general_background_by_program(self):
        body, packet, raw = representativeness_material_fixture(['q1/r2'])
        raw['items'][0].update(importance='supplementary',
            business_role='仅与行动方向同主题的一般背景，修正不改变业务选择，不是必要依赖')
        checked = validate_registration(raw, body, [b['id'] for b in fragments(body)], packet,
            delivered_refs=[u['ref'] for u in registration_sources(packet)])
        self.assertEqual(checked['items'][0]['importance'], 'supplementary')
        self.assertEqual(checked['items'][0]['supports_core_ids'], [])


class PlatformSourceDeliveryContracts(unittest.TestCase):
    def test_pre_delivery_is_complete_material_not_a_forged_C_request(self):
        packet = packet_fixture(); before = deepcopy(packet)
        body = "# 概括\n\n玩家认可玩法。"
        legacy = registration_payload(body, ["F0002"], packet)
        refs = [unit['ref'] for unit in registration_sources(packet)]
        delivered = registration_payload(body, ["F0002"], packet, delivery_source_refs=refs)
        self.assertTrue(all(unit['kind'] != 'open_text' for unit in legacy['source_units']))
        self.assertEqual(delivered['source_units'], registration_sources(packet))
        self.assertEqual(delivered['source_index'], legacy['source_index'])
        self.assertEqual(delivered['previous_registration'], None)
        self.assertNotIn('context_requests', delivered)
        self.assertEqual(packet, before)

    def test_pre_delivery_never_accepts_an_unknown_or_malformed_source(self):
        for refs in (['q1/r999'], 'q1/r2', [None]):
            with self.subTest(refs=refs), self.assertRaises(ValueError):
                registration_payload(BODY, ['F0002'], packet_fixture(), delivery_source_refs=refs)


class LosslessCSourceTests(unittest.TestCase):
    def frozen_context_payload(self):
        payload = self.context_payload();body = payload['readonly_report'];ids = payload['owner_fragment_ids']
        raw = registration_fixture(body)
        raw['items'][0]['required_source_refs'] = ['@question/1']
        packet = packet_fixture()
        items = validate_registration(raw, body, ids, packet,
            delivered_refs=[u['ref'] for u in registration_sources(packet)])['items']
        for item in items:item.update(frozen_at='fixed', registration_batch_id=fingerprint(ids)[:24])
        return registration_payload(body, ids, packet, previous=raw, registered_index=items,
                                    registration_batch_id=fingerprint(ids)[:24])

    def test_frozen_protected_fields_share_only_exact_prior_values_and_complete_source_groups(self):
        from app.services.report_audit_registration import encode_registration_context,decode_registration_context
        payload = self.frozen_context_payload();before = deepcopy(payload)
        encoded = encode_registration_context(payload)
        rows = encoded['readonly_frozen_registration']['items']
        self.assertTrue(all('protected_fields_from_previous' in row for row in rows))
        self.assertIn('required_source_refs',rows[0]['protected_fields_from_previous']['fields'])
        self.assertEqual(decode_registration_context(encoded),before)
        self.assertEqual(payload,before)
        self.assertEqual(encoded['source_units'],payload['source_units'])
        self.assertEqual('registration_reuse_template' in encoded,'registration_reuse_template' in payload)
        self.assertEqual(encoded.get('registration_reuse_template'),payload.get('registration_reuse_template'))
        for old,new in zip(payload['readonly_frozen_registration']['items'],rows):
            self.assertEqual(old['reuse_reference'],new['reuse_reference'])

    def test_frozen_field_references_reject_cross_item_parent_missing_duplicate_and_forbidden_fields(self):
        from app.services.report_audit_registration import encode_registration_context,decode_registration_context
        encoded = encode_registration_context(self.frozen_context_payload())
        for case in ('index','item','parent','missing','duplicate','forbidden','unknown_group'):
            with self.subTest(case=case):
                bad = deepcopy(encoded);row = bad['readonly_frozen_registration']['items'][0]
                ref = row['protected_fields_from_previous']
                if case=='index':ref['item_index']=999
                elif case=='item':row['item_id']='other'
                elif case=='parent':row['registration_batch_id']='other'
                elif case=='missing':ref['fields'].append('not_a_field')
                elif case=='duplicate':row['protected_fields']['target']='duplicate'
                elif case=='forbidden':ref['fields'].append('result')
                else:bad['previous_registration']['items'][ref['item_index']]['required_source_refs']=['@question/999']
                with self.assertRaises(ValueError):decode_registration_context(bad)

    def test_changed_frozen_source_selection_remains_explicit_never_borrowed_or_trimmed(self):
        from app.services.report_audit_registration import encode_registration_context,decode_registration_context
        payload = self.frozen_context_payload()
        payload['readonly_frozen_registration']['items'][0]['protected_fields']['required_source_refs']=['q1/r2','q2/r3']
        encoded = encode_registration_context(payload);row = encoded['readonly_frozen_registration']['items'][0]
        self.assertNotIn('required_source_refs',row['protected_fields_from_previous']['fields'])
        self.assertEqual(row['protected_fields']['required_source_refs'],['q1/r2','q2/r3'])
        self.assertEqual(decode_registration_context(encoded),payload)

    def rejected_payload(self):
        payload=self.context_payload();candidate=deepcopy(payload['previous_registration'])
        candidate['items'][0]['importance']='invalid'
        previous={'platform_feedback':[{'stage':'registration_validation','accepted':False,
            'body_hash':payload['body_hash'],'owner_fragment_ids':payload['owner_fragment_ids'],
            'registration_batch_id':fingerprint(payload['owner_fragment_ids'])[:24],
            'candidate_hash':fingerprint(candidate),'candidate':candidate,'reason':'登记等级不合法'}]}
        return registration_payload(payload['readonly_report'],payload['owner_fragment_ids'],packet_fixture(),previous=previous)

    def compact_rejected(self,payload):
        candidate=deepcopy(payload['previous_registration']['platform_feedback'][0]['candidate'])
        candidate['registration_template_hash']=payload['registration_reuse_template']['hash']
        candidate['items']=[{'item_id':i['item_id'],'reuse_previous_registration':True} for i in candidate['items']]
        return candidate

    def test_unaccepted_reuse_stays_rejected_until_C_explicitly_fixes_fields(self):
        from app.services.report_audit_registration import decode_registration_reuse,encode_registration_context,decode_registration_context
        payload=self.rejected_payload();before=deepcopy(payload);wire=self.compact_rejected(payload)
        self.assertEqual(payload['registration_reuse_template']['baseline_status'],'unaccepted_candidate')
        kwargs={'previous_registration':payload['previous_registration'],'reuse_template':payload['registration_reuse_template'],
                'delivered_refs':[u['ref'] for u in packet_fixture()['source_units']]}
        with self.assertRaises(ValueError):
            validate_registration(wire,payload['readonly_report'],payload['owner_fragment_ids'],packet_fixture(),**kwargs)
        wire['items'][0]['changes']={'importance':'core','scope_clarification_checks':[]}
        good=validate_registration(wire,payload['readonly_report'],payload['owner_fragment_ids'],packet_fixture(),**kwargs)
        self.assertEqual(good['items'][0]['importance'],'core')
        expanded=decode_registration_reuse(wire,payload['readonly_report'],payload['owner_fragment_ids'],packet_fixture(),
            previous=payload['previous_registration'],template=payload['registration_reuse_template'])
        self.assertNotIn('reuse_previous_registration',expanded['items'][0])
        self.assertEqual(payload,before)
        self.assertEqual(decode_registration_context(encode_registration_context(payload)),payload)
        self.assertEqual(payload['previous_registration']['platform_feedback'][0]['candidate']['items'][0]['importance'],'invalid')

    def test_rejected_template_and_patch_reject_stale_parent_hash_unknown_or_frozen_changes(self):
        from app.services.report_audit_registration import decode_registration_reuse,registration_template_hash
        for case in ('body','parent','candidate','hash','unknown_patch','runtime_patch','frozen'):
            with self.subTest(case=case):
                payload=self.rejected_payload();wire=self.compact_rejected(payload)
                previous=payload['previous_registration'];template=payload['registration_reuse_template']
                if case=='body':previous['platform_feedback'][0]['body_hash']='bad'
                elif case=='parent':previous['platform_feedback'][0]['owner_fragment_ids']=['F9999']
                elif case=='candidate':previous['platform_feedback'][0]['candidate']['items'][0]['target']='changed'
                elif case=='hash':wire['registration_template_hash']='old'
                elif case=='unknown_patch':wire['items'][0]['changes']={'unknown':True}
                elif case=='runtime_patch':wire['items'][0]['changes']={'frozen_at':'forged'}
                elif case=='frozen':
                    template['frozen_item_ids']=[wire['items'][0]['item_id']]
                    template['hash']=registration_template_hash(payload['readonly_report'],payload['owner_fragment_ids'],packet_fixture(),previous,template['frozen_item_ids'])
                    wire['registration_template_hash']=template['hash']
                with self.assertRaises(ValueError):
                    decode_registration_reuse(wire,payload['readonly_report'],payload['owner_fragment_ids'],packet_fixture(),previous=previous,template=template)

    def test_previously_issued_accepted_template_hash_is_exactly_compatible(self):
        from app.services.report_audit_registration import registration_template_hash
        payload=self.context_payload();frozen=payload['registration_reuse_template']['frozen_item_ids']
        legacy=fingerprint({'body_hash':fingerprint(payload['readonly_report']),'owner_ids':payload['owner_fragment_ids'],
            'packet_hash':fingerprint(packet_fixture()),'items':payload['previous_registration']['items'],'frozen_item_ids':frozen})
        self.assertEqual(registration_template_hash(payload['readonly_report'],payload['owner_fragment_ids'],packet_fixture(),payload['previous_registration'],frozen),legacy)

    def test_context_requests_validate_independently_but_never_select_valid_subset_of_bad_requests(self):
        from app.services.report_audit_registration import registration_context_requests
        raw=registration_fixture();raw['items'][0]['importance']='invalid'
        raw['context_requests']={'source_refs':['@question/1'],'question_keys':['1'],'fragment_ids':['F0002']}
        before=deepcopy(raw);requested=registration_context_requests(raw,BODY,packet_fixture())
        self.assertEqual(requested['source_refs'],['q1/r2','q1/r3','q1/r4'])
        self.assertEqual(raw,before)
        for bad in ({'source_refs':['q1/r2','q999/r0']},{'question_keys':['1','bad']},
                    {'fragment_ids':['F9999']},{'external_url':['https://example.invalid']}):
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                registration_context_requests({'context_requests':bad},BODY,packet_fixture())

    def test_C_cannot_inject_runtime_state_or_omit_pure_quantity_object(self):
        for field in ('frozen_at','frozen_task_ids','state','result','results','local_results','scope_result','pending_scope'):
            raw=registration_fixture();raw['items'][0][field]='forged'
            with self.subTest(field=field),self.assertRaisesRegex(ValueError,'平台执行状态'):
                validate_registration(raw,BODY,[b['id'] for b in fragments(BODY)],packet_fixture(),delivered_refs=[u['ref'] for u in packet_fixture()['source_units']])
        for quantity in (None,{}):
            raw=registration_fixture();raw['items'][0].update(kind='quantity',quantity=quantity)
            with self.subTest(quantity=quantity),self.assertRaisesRegex(ValueError,'完整数量对象'):
                validate_registration(raw,BODY,[b['id'] for b in fragments(BODY)],packet_fixture(),delivered_refs=[u['ref'] for u in packet_fixture()['source_units']])

    def test_author_research_framing_may_be_unregistered_while_its_factual_premise_stays_core(self):
        frame='这些分歧本身就是设计取舍的关键。'
        body='# 合成报告\n\n## 核心结论\n\nR2认可玩法。\n\n'+frame
        raw=registration_fixture(body);raw['items']=[i for i in raw['items'] if i['original']!=frame]
        last=raw['coverage'][-1];last.update(disposition='no_claim',item_ids=[],reason='作者研究价值框定，事实前提另行登记')
        valid=validate_registration(raw,body,[b['id'] for b in fragments(body)],packet_fixture(),delivered_refs=[u['ref'] for u in packet_fixture()['source_units']])
        self.assertEqual(len(valid['items']),1)
        self.assertEqual(valid['items'][0]['importance'],'core')
        self.assertEqual(valid['coverage'][-1]['disposition'],'no_claim')

    def test_transport_reuse_and_full_objects_validate_identically(self):
        payload = self.context_payload()
        full = deepcopy(payload["previous_registration"])
        reused = deepcopy(full)
        reused["registration_template_hash"] = payload["registration_reuse_template"]["hash"]
        reused["items"] = [{"item_id": row["item_id"], "reuse_previous_registration": True} for row in full["items"]]
        kwargs = {"delivered_refs": [u["ref"] for u in registration_sources(packet_fixture())],
                  "previous_registration": full, "reuse_template": payload["registration_reuse_template"]}
        self.assertEqual(validate_registration(full, payload["readonly_report"], payload["owner_fragment_ids"], packet_fixture(), **kwargs),
                         validate_registration(reused, payload["readonly_report"], payload["owner_fragment_ids"], packet_fixture(), **kwargs))

    def test_reuse_rejects_stale_hash_unknown_item_and_hidden_changes(self):
        from app.services.report_audit_registration import decode_registration_reuse
        payload = self.context_payload()
        good = {"items": [{"item_id": "C2", "reuse_previous_registration": True}],
                "registration_contract": REGISTRATION_CONTRACT,
                "registration_template_hash": payload["registration_reuse_template"]["hash"]}
        for kind in ("hash", "unknown", "changes", "false", "packet", "contract"):
            with self.subTest(kind=kind):
                bad = deepcopy(good);packet = packet_fixture()
                if kind == "hash": bad["registration_template_hash"] = "0" * 64
                elif kind == "unknown": bad["items"][0]["item_id"] = "C999"
                elif kind == "changes": bad["items"][0]["importance"] = "supplementary"
                elif kind == "false": bad["items"][0]["reuse_previous_registration"] = False
                elif kind == "contract": bad.pop("registration_contract")
                else: packet["source_units"][0]["original"] = "不同的冻结材料"
                with self.assertRaises(ValueError):
                    decode_registration_reuse(bad, payload["readonly_report"], payload["owner_fragment_ids"], packet,
                        previous=payload["previous_registration"], template=payload["registration_reuse_template"])

    def test_frozen_items_require_original_frozen_reference(self):
        from app.services.report_audit_registration import decode_registration_reuse
        payload = self.context_payload();body = payload["readonly_report"];ids = payload["owner_fragment_ids"]
        items = validated_items(body)
        for item in items:item["registration_batch_id"] = fingerprint(ids)[:24]
        items[0]["frozen_at"] = "synthetic"
        payload = registration_payload(body, ids, packet_fixture(), previous=registration_fixture(body),
            registered_index=items, registration_batch_id=fingerprint(ids)[:24])
        self.assertIn("C2", payload["registration_reuse_template"]["frozen_item_ids"])
        with self.assertRaises(ValueError):
            decode_registration_reuse({"items": [{"item_id": "C2", "reuse_previous_registration": True}],
                "registration_template_hash": payload["registration_reuse_template"]["hash"]}, body, ids, packet_fixture(),
                previous=payload["previous_registration"], template=payload["registration_reuse_template"])

    def context_payload(self, *, include_grades=False):
        body = BODY.replace("# 合成报告", "# 合成报告" + "完整标题" * 250)
        prior = registration_fixture(body)
        ids = [part["id"] for part in fragments(body)]
        batch = fingerprint(ids)[:24]
        index = [{"id": fingerprint(item), "item_id": item["item_id"], "original": item["original"],
                  "target": item["target"], "fragment_ids": item["fragment_ids"], "registration_batch_id": batch}
                 for item in prior["items"]]
        if include_grades:
            for item in index:
                item.update(importance="core", business_role="主要判断的必要限定",
                            result={"verdict": "issue", "risk": "high"})
        return registration_payload(body, ids, packet_fixture(), previous=prior, registered_index=index)

    def test_prior_importance_and_role_survive_context_encoding_without_B_judgment(self):
        from app.services.report_audit_registration import encode_registration_context, decode_registration_context
        payload = self.context_payload(include_grades=True)
        before = deepcopy(payload)
        for entry in payload["readonly_registered_index"]:
            self.assertEqual(entry["importance"], "core")
            self.assertEqual(entry["business_role"], "主要判断的必要限定")
            self.assertNotIn("result", entry)
            self.assertNotIn("verdict", entry)
            self.assertNotIn("risk", entry)
        encoded = encode_registration_context(payload)
        self.assertTrue(all("previous_registration_item_index" in row for row in encoded["readonly_registered_index"]))
        self.assertTrue(all(row["importance"] == "core" for row in encoded["readonly_registered_index"]))
        self.assertEqual(decode_registration_context(encoded), before)
        self.assertEqual(payload, before)
        contaminated = deepcopy(encoded)
        contaminated["readonly_registered_index"][0]["result"] = {"verdict": "supported"}
        with self.assertRaisesRegex(ValueError, "索引引用混入未知字段"):
            decode_registration_context(contaminated)

    def test_unknown_prior_grade_and_role_are_explicit_null_not_supplementary(self):
        payload = self.context_payload()
        self.assertTrue(payload["readonly_registered_index"])
        for entry in payload["readonly_registered_index"]:
            self.assertIsNone(entry["importance"])
            self.assertIsNone(entry["business_role"])

    def test_followup_body_and_index_roundtrip_preserves_all_text_and_context(self):
        from app.services.report_audit_registration import encode_registration_context, decode_registration_context
        payload = self.context_payload()
        before = deepcopy(payload)
        encoded = encode_registration_context(payload)
        self.assertIn("registration_context_format", encoded)
        self.assertTrue(all("previous_registration_item_index" in row for row in encoded["readonly_registered_index"]))
        self.assertEqual(decode_registration_context(encoded), before)
        self.assertEqual(payload, before)
        self.assertEqual(encoded["readonly_report_fragments"], payload["readonly_report_fragments"])
        self.assertEqual(encoded["owner_fragments"], payload["owner_fragments"])

    def test_followup_layout_gap_position_hash_and_index_tampering_are_rejected(self):
        from app.services.report_audit_registration import encode_registration_context, decode_registration_context
        encoded = encode_registration_context(self.context_payload())
        for kind in ("gap", "position", "hash", "index", "parent"):
            with self.subTest(kind=kind):
                bad = deepcopy(encoded)
                if kind == "gap": bad["readonly_report"]["gaps"].pop()
                elif kind == "position": bad["readonly_report_fragments"][0]["start"] += 1
                elif kind == "hash": bad["body_hash"] = "0" * 64
                elif kind == "index": bad["readonly_registered_index"][0]["previous_registration_item_index"] = 999
                else: bad["readonly_registered_index"][0]["registration_batch_id"] = "other-parent"
                with self.assertRaises(ValueError): decode_registration_context(bad)

    def test_initial_C_and_all_B_context_are_unchanged(self):
        from app.services.report_audit_registration import encode_registration_context, encode_registration_sources
        from app.services.report_audit_packing import request_messages
        payload = self.context_payload()
        payload["previous_registration"] = None
        self.assertEqual(encode_registration_context(payload), payload)
        self.assertEqual(json.loads(request_messages("C", payload, REGISTRATION_FORMAT)[1]["content"]), encode_registration_sources(payload))
        self.assertEqual(json.loads(request_messages("B", payload, "B固定规则")[1]["content"]), payload)

    def test_previous_item_from_another_parent_remains_a_full_record(self):
        from app.services.report_audit_registration import encode_registration_context, decode_registration_context
        payload = self.context_payload()
        payload["readonly_registered_index"][0]["registration_batch_id"] = "different-parent"
        encoded = encode_registration_context(payload)
        self.assertNotIn("previous_registration_item_index", encoded["readonly_registered_index"][0])
        self.assertEqual(decode_registration_context(encoded), payload)

    def test_explicit_groups_expand_exactly_without_selecting_a_subset_or_metadata(self):
        from app.services.report_audit_registration import registration_source_groups, expand_registration_source_groups
        packet = packet_fixture()
        groups = registration_source_groups(packet)
        raw = {"items": [{"required_source_refs": ["@question/1", "q2/r2"]}],
               "context_requests": {"source_refs": ["@question/2"]}}
        before = deepcopy(raw)
        result = expand_registration_source_groups(raw, packet)
        self.assertEqual(result["items"][0]["required_source_refs"], ["q1/r2", "q1/r3", "q1/r4", "q2/r2"])
        self.assertEqual(result["context_requests"]["source_refs"], groups["@question/2"])
        self.assertTrue(all(not ref.startswith("metadata/") for group in groups.values() for ref in group))
        self.assertEqual(raw, before)

    def test_unknown_group_and_alias_in_original_citation_are_rejected(self):
        from app.services.report_audit_registration import expand_registration_source_groups
        with self.assertRaisesRegex(ValueError, "整题来源引用"):
            expand_registration_source_groups({"items": [{"required_source_refs": ["@question/999"]}]}, packet_fixture())
        raw = registration_fixture()
        raw["items"][0]["original_citations"][0]["source_refs"] = ["@question/1"]
        with self.assertRaises(ValueError):
            validate_registration(raw, BODY, [b["id"] for b in fragments(BODY)], packet_fixture(),
                delivered_refs=[u["ref"] for u in registration_sources(packet_fixture())])

    def test_group_and_explicit_IDs_produce_identical_canonical_registration(self):
        packet = packet_fixture()
        explicit = registration_fixture()
        explicit["items"][0]["required_source_refs"] = ["q1/r2", "q1/r3", "q1/r4"]
        compact = deepcopy(explicit)
        compact["items"][0]["required_source_refs"] = ["@question/1"]
        kwargs = {"delivered_refs": [u["ref"] for u in registration_sources(packet)]}
        ids = [b["id"] for b in fragments(BODY)]
        self.assertEqual(validate_registration(explicit, BODY, ids, packet, **kwargs),
                         validate_registration(compact, BODY, ids, packet, **kwargs))

    def source_payload(self):
        question = {"original": "很长的原题与完整说明" * 40, "type": "matrix", "definition": {"choices": ["A", "B"]}}
        return {"source_units": [{"ref": f"q1/r{n}", "player": f"R{n}", "question_key": "1",
            "original": "原答\n保留全部：\"字词\"" if n else "", "kind": "open_text", "source_row": n,
            "column_index": n % 2, "question": dict(question, column=n % 2)} for n in range(30)]}

    def test_roundtrip_preserves_every_field_and_distinct_matrix_context(self):
        from app.services.report_audit_registration import encode_registration_sources, decode_registration_sources
        payload = self.source_payload()
        payload["source_units"][2]["original"] = None
        payload["source_units"].append({"kind": "statistics_metadata", "original": "完整统计", "ref": "meta"})
        payload["source_units"][4]["extra"] = {"question_ref": "must stay literal"}
        before = deepcopy(payload)
        encoded = encode_registration_sources(payload)
        self.assertIn("source_unit_format", encoded)
        self.assertEqual(len(encoded["source_unit_question_contexts"]), 2)
        self.assertEqual(decode_registration_sources(encoded), payload["source_units"])
        self.assertEqual(payload, before)
        self.assertIsInstance(encoded["source_units"][4], dict)
        self.assertEqual(decode_registration_sources(payload), payload["source_units"])

    def test_unknown_format_columns_reference_and_row_length_are_rejected(self):
        from app.services.report_audit_registration import encode_registration_sources, decode_registration_sources
        encoded = encode_registration_sources(self.source_payload())
        for kind in ("format", "columns", "reference", "row"):
            with self.subTest(kind=kind):
                bad = deepcopy(encoded)
                if kind == "format": bad["source_unit_format"] = "unknown"
                elif kind == "columns": bad["source_unit_columns"] = []
                elif kind == "reference": bad["source_units"][0][-1] = "missing"
                else: bad["source_units"][0].pop()
                with self.assertRaises(ValueError): decode_registration_sources(bad)

    def test_only_c_wire_is_encoded_never_b_or_canonical_payload(self):
        from app.services.report_audit_packing import request_messages
        from app.services.report_audit_registration import decode_registration_sources
        payload = self.source_payload()
        before = deepcopy(payload)
        wire = json.loads(request_messages("C", payload, REGISTRATION_FORMAT)[1]["content"])
        self.assertEqual(decode_registration_sources(wire), before["source_units"])
        self.assertLess(len(json.dumps(wire)), len(json.dumps(payload)))
        self.assertEqual(json.loads(request_messages("B", payload, "B固定规则")[1]["content"]), payload)
        self.assertEqual(payload, before)

    def test_metadata_only_request_keeps_legacy_shape(self):
        from app.services.report_audit_registration import encode_registration_sources
        payload = {"source_units": [{"kind": "question_definition", "original": "题目原文"}]}
        self.assertEqual(encode_registration_sources(payload), payload)

METADATA_BODY = "# 合成报告\n\n本次样本均为有效样本。"


def packet_fixture():
    questions = [{"key": "1", "title": "玩法评价", "type": "open_text", "selected": True, "definition": {}},
                 {"key": "2", "title": "参与意愿", "type": "open_text", "selected": True, "definition": {}}]
    units = []
    for row in (2, 3, 4):
        for key in ("1", "2"):
            units.append({"ref": f"q{key}/r{row}", "player": f"P{row:05d}", "source_row": row,
                          "question_key": key, "original": "我认可玩法" if key == "1" else "我不愿继续参与，因为奖励太少",
                          "question": {"original": questions[int(key) - 1]["title"], "type": "open_text"}, "kind": "open_text"})
    return {"questions": questions, "source_units": units, "players": [f"P{n:05d}" for n in (2, 3, 4)],
            "statistics": {}, "statistics_markdown": "", "research_task": {"goal": "理解体验和意愿"}}


def frozen_fixture():
    packet = packet_fixture()
    return {"report_engine": "postwrite-v1", "postwrite_packet": packet, "packet_fingerprint": fingerprint(packet)}


def metadata_packet_fixture():
    packet = packet_fixture()
    packet["statistics_markdown"] = "<metadata>总样本: 3, 有效样本: 3</metadata>\n\n# 其他统计"
    return packet


def metadata_registration_fixture():
    blocks = fragments(METADATA_BODY)
    return {"registration_contract": REGISTRATION_CONTRACT, "coverage": [{"fragment_id": blocks[0]["id"], "disposition": "no_claim", "item_ids": [], "reason": "标题"},
                         {"fragment_id": blocks[1]["id"], "disposition": "registered", "item_ids": ["M1"]}],
            "items": [{"item_id": "M1", "original": blocks[1]["text"], "fragment_ids": [blocks[1]["id"]],
                       "target": "冻结统计说明中有效样本与总样本相同", "kind": "fact", "importance": "core",
                       "business_role": "样本范围说明", "original_citations": [],
                       "report_internal_links": [{"fragment_ids": [blocks[1]["id"]],
                           "source_refs": [STATISTICS_METADATA_REF], "relationship": "对应现有冻结样本统计说明"}],
                       "required_source_refs": [STATISTICS_METADATA_REF], "required_checks": ["source", "meaning"],
                       "context_complete": True, "required_context_fragment_ids": [], "gaps": [], "quantity": None}],
            "context_requests": {}}


def validated_metadata_item(packet=None):
    return validate_registration(metadata_registration_fixture(), METADATA_BODY,
        [block["id"] for block in fragments(METADATA_BODY)], packet or metadata_packet_fixture(),
        delivered_refs=[STATISTICS_METADATA_REF])["items"][0]


def question_definition_fixture():
    body = "# 问卷范围\n\n问卷包含玩法评价题。"
    packet = packet_fixture()
    packet["questions"][0]["definition"] = {"prompt": "如何评价玩法？🎮", "options": ["喜欢", "不喜欢"]}
    value = metadata_registration_fixture()
    item = value["items"][0]
    item.update(original="问卷包含玩法评价题。", target="问卷包含玩法评价题。",
                importance="supplementary", business_role="题目范围", report_internal_links=[],
                required_source_refs=["metadata/question/1"])
    return body, packet, value


def metadata_quantity_fixture(*, total=10, valid=8):
    packet = packet_fixture()
    packet["statistics_markdown"] = f"<metadata>总样本: {total}, 有效样本: {valid}, 全空被排除: {total - valid} 条</metadata>\n\n# 统计"
    body = f"# 样本\n\n总样本{total}份，有效样本{valid}份。"
    value = metadata_registration_fixture()
    block = fragments(body)[1]
    value["items"][0].update(original=block["text"], fragment_ids=[block["id"]], target=block["text"], kind="quantity",
        required_checks=["source", "quantity"], quantity={"basis": "statistics_metadata", "metadata_source_ref": STATISTICS_METADATA_REF,
            "metadata_counts": [{"field": "total_samples", "reported_count": total}, {"field": "valid_samples", "reported_count": valid}]})
    return packet, body, value


def exclusive_quantity_fixture():
    packet = packet_fixture()
    packet["questions"].append({"key": "3", "title": "参与分组", "type": "single_choice", "selected": True,
                                "definition": {"options": ["参与", "未参与"]}})
    for row, option in ((2, "参与"), (3, "参与"), (4, "未参与")):
        packet["source_units"].append({"ref": f"q3/r{row}", "player": f"P{row:05d}", "source_row": row,
            "question_key": "3", "original": option, "kind": "single_choice", "question": {"original": "参与分组", "type": "single_choice"}})
    body = "# 分支\n\n2位参与玩家回答了评价题，该题仅由参与玩家作答。"
    block = fragments(body)[1]
    raw = registration_fixture()["items"][0]
    raw.update(item_id="N", original=block["text"], fragment_ids=[block["id"]], target="参与玩家回答评价题2人", kind="quantity",
        original_citations=[], required_source_refs=["q1/r2", "q1/r3", "q3/r2", "q3/r3", "q3/r4"],
        required_checks=["source", "quantity"], quantity={"question_keys": ["1"], "mode": "objective", "count_method": "nonempty",
            "population": "all", "group": {"question_key": "3", "values": ["参与"]}, "reported_count": 2,
            "scope_text": "", "scope_restriction_item_ids": ["ONLY"]})
    restriction = deepcopy(raw)
    restriction.update(item_id="ONLY", original="该题仅由参与玩家作答。", kind="fact", target="评价题仅由参与玩家作答", quantity=None,
        required_checks=["source", "meaning"], required_source_refs=[unit["ref"] for unit in packet["source_units"] if unit["question_key"] in {"1", "3"}])
    return packet, body, {"registration_contract": REGISTRATION_CONTRACT, "items": [raw, restriction], "coverage": [
        {"fragment_id": "F0001", "disposition": "no_claim", "item_ids": [], "reason": "标题"},
        {"fragment_id": block["id"], "disposition": "registered", "item_ids": ["N", "ONLY"]}], "context_requests": {}}


def registration_fixture(body=BODY):
    blocks = fragments(body)
    items, coverage = [], []
    for block in blocks:
        if block["text"].startswith("#"):
            coverage.append({"fragment_id": block["id"], "disposition": "no_claim", "item_ids": [], "reason": "纯标题"})
            continue
        row = 2 if "R2" in block["text"] else 3
        key = "1" if row == 2 else "2"
        local = "C" + str(row)
        items.append({"item_id": local, "original": block["text"], "fragment_ids": [block["id"]], "target": block["text"],
                      "kind": "fact", "importance": "core", "business_role": "核心体验判断的必要支撑", "supports_core_ids": [],
                      "original_citations": [{"raw_citation": f"R{row}", "source_refs": [f"q{key}/r{row}"]}],
                      "report_internal_links": [], "required_source_refs": [f"q{key}/r{row}"], "required_checks": ["source", "meaning"],
                      "required_context_fragment_ids": [], "context_complete": True, "gaps": [], "quantity": None})
        coverage.append({"fragment_id": block["id"], "disposition": "registered", "item_ids": [local]})
    return {"registration_contract": REGISTRATION_CONTRACT, "coverage": coverage, "items": items, "context_requests": {}}


def validated_items(body=BODY):
    packet = packet_fixture()
    return validate_registration(registration_fixture(body), body, [row["id"] for row in fragments(body)], packet,
                                 delivered_refs=[unit["ref"] for unit in packet["source_units"]])["items"]


def component_material_fixture():
    body = "# 合成报告\n\nR2玩家认可玩法，并愿意继续参与。"
    packet = packet_fixture()
    raw = registration_fixture(body)
    raw['items'][0]['report_internal_links'] = [
        {'fragment_ids': ['F0002'], 'source_refs': ['q1/r2'],
         'relationship': '对应原句认可玩法；该玩家的体验回答'},
        {'fragment_ids': ['F0002'], 'source_refs': ['q2/r2'],
         'relationship': '对应原句愿意继续参与；同一玩家措辞不同，交B解释'}]
    return body, packet, raw


class ComponentMaterialRegistrationContracts(unittest.TestCase):
    def test_opposing_complete_answer_in_component_link_is_admitted_not_a_C_verdict(self):
        body, packet, raw = component_material_fixture()
        before = deepcopy(raw)
        accepted = validate_registration(raw, body, [x['id'] for x in fragments(body)], packet,
            delivered_refs=[x['ref'] for x in packet['source_units']])['items'][0]
        self.assertEqual(set(accepted['required_source_refs']), {'q1/r2', 'q2/r2'})
        self.assertTrue(accepted['context_complete'])
        self.assertEqual(accepted['gaps'], [])
        self.assertEqual(accepted['original'], raw['items'][0]['original'])
        self.assertTrue(all(r['provenance'] != 'a_posthoc_supplement' for r in accepted['source_records']))
        self.assertEqual(raw, before)

    def test_unclear_component_relationship_does_not_create_a_material_gap(self):
        body, packet, raw = component_material_fixture()
        raw['items'][0]['report_internal_links'][1]['relationship'] = '对应原句愿意继续参与；解释尚不确定，原答完整交B'
        accepted = validate_registration(raw, body, [x['id'] for x in fragments(body)], packet,
            delivered_refs=[x['ref'] for x in packet['source_units']])['items'][0]
        self.assertEqual(accepted['gaps'], [])
        self.assertTrue(accepted['context_complete'])
        self.assertEqual(accepted['importance'], 'core')

    def test_existing_single_claim_without_component_links_still_admits(self):
        self.assertTrue(all(not item['report_internal_links'] for item in validated_items()))


def bounded_scope_fixture():
    body = "# 范围\n\n多数玩家认可玩法。"
    raw = registration_fixture(body)
    item = raw["items"][0]
    item.update(item_id="SCOPE", kind="quantity", target="认可玩法的玩家占多数", original_citations=[],
        required_source_refs=[unit["ref"] for unit in packet_fixture()["source_units"]],
        required_checks=["source", "quantity"], context_complete=False,
        gaps=[{"gap_id": "Q", "kind": "scope_unclear", "fields": ["question_keys"], "blocks": "quantity",
               "detail": "作者未披露按哪题计数"}],
        quantity={"question_keys": [], "population": "all", "mode": "subjective", "count_method": "semantic",
                  "group": None, "predicate": "认可玩法", "scope_text": "多数", "operation": "count"})
    raw["coverage"][1]["item_ids"] = ["SCOPE"]
    return body, packet_fixture(), raw


class BoundedScopeRegistrationContracts(unittest.TestCase):
    def test_raw_C_unknown_original_count_questions_remains_unknown(self):
        body, packet, raw = bounded_scope_fixture()
        before = deepcopy(raw)
        item = validate_registration(raw, body, [b["id"] for b in fragments(body)], packet,
            delivered_refs=[u["ref"] for u in packet["source_units"]])["items"][0]
        self.assertEqual(raw, before)
        self.assertEqual(item["quantity"]["question_keys"], [])
        self.assertFalse(item["context_complete"])
        self.assertEqual(item["gaps"][0]["fields"], ["question_keys"])


class RegistrationRecommendationScope(unittest.TestCase):
    def test_actual_C_message_contains_recommendation_scope_and_counter_limits(self):
        packet = packet_fixture()
        before = deepcopy(packet)
        payload = registration_payload(BODY, [x["id"] for x in fragments(BODY)], packet)
        request = messages("仅登记完整准确，不裁定观点", payload, protocol=REGISTRATION_FORMAT)
        text = "\n".join(x["content"] for x in request)
        for boundary in (
            "产品建议的动作及预期效果不新增核验目标",
            "建议中的新增事实前提仍须登记",
            "已有事实前提关联复用并保留该处位置、对象和条件",
            "混合段落中的玩家事实、数量、研究判断及核心必要限定仍按原范围和业务作用登记",
            "不以免查掩盖材料缺失或难核验判断",
            "不能按材料是否赞同结论删依赖或降等级",
        ):
            self.assertIn(boundary, text)
        self.assertEqual(packet, before)

    def test_recommendation_no_claim_coexists_with_registered_facts_and_core_limits(self):
        body = "# 建议\n\nR2玩家认可玩法。建议保留玩法以提高留存。\n\nR3玩家不愿继续参与。\n\n建议调整奖励以提高参与意愿。"
        packet = packet_fixture()
        value = registration_fixture(body)
        blocks = fragments(body)
        # These are explicit supplied C dispositions, not programmatic semantic classification.
        value["items"] = value["items"][:2]
        value["items"][0].update(original="R2玩家认可玩法。", target="R2玩家认可玩法。",
                                 business_role="建议承接的已有玩家事实")
        value["items"][1].update(business_role="意愿不等于行为的必要限定", supports_core_ids=["C2"])
        value["coverage"][-1] = {"fragment_id": blocks[-1]["id"], "disposition": "no_claim",
                                  "item_ids": [], "reason": "纯建议动作及预期效果，没有新增事实前提"}
        before = deepcopy(value)
        accepted = validate_registration(value, body, [x["id"] for x in blocks], packet,
                                         delivered_refs=[x["ref"] for x in packet["source_units"]])
        self.assertEqual(len(accepted["items"]), 2)
        self.assertEqual([x["target"] for x in accepted["items"]], ["R2玩家认可玩法。", "R3玩家不愿继续参与。"])
        self.assertEqual(accepted["items"][1]["importance"], "core")
        self.assertEqual(accepted["items"][1]["supports_core_ids"], ["C2"])
        self.assertEqual(value, before)
        # A recommendation heading does not make a registered necessary dependency optional.
        downgraded = deepcopy(value)
        downgraded["items"][1]["importance"] = "supplementary"
        with self.assertRaises(ValueError):
            validate_registration(downgraded, body, [x["id"] for x in blocks], packet,
                                  delivered_refs=[x["ref"] for x in packet["source_units"]])


class ScopeIntentFirstHandoffTests(unittest.TestCase):
    def scope_value(self, body, facts):
        blocks = fragments(body)
        value = {"registration_contract": REGISTRATION_CONTRACT, "items": deepcopy(facts),
                 "coverage": [], "context_requests": {}}
        for item in value["items"]:
            block = next(block for block in blocks if item["original"] in block["text"])
            item["fragment_ids"] = [block["id"]]
        for block in blocks:
            ids = [item["item_id"] for item in value["items"] if block["id"] in item["fragment_ids"]]
            value["coverage"].append({"fragment_id": block["id"],
                "disposition": "registered" if ids else "no_claim", "item_ids": ids,
                "reason": "实质事实另行保留；组织标题或方案动作及预期效果不另核验"})
        return value

    def first_B_targets(self, body, packet, value):
        from app.services.report_audit_packing import admit_item, batch_request, route_for
        before = deepcopy((packet, value))
        owners = [block["id"] for block in fragments(body)]
        checked = validate_registration(value, body, owners, packet,
            delivered_refs=[unit["ref"] for unit in registration_sources(packet)])
        payload = registration_payload(body, owners, packet,
            delivery_source_refs=[unit["ref"] for unit in registration_sources(packet)])
        self.assertEqual(payload["readonly_report"], body)
        with patch.object(config, "REPORT_AUDIT_CAPABILITIES", capabilities()):
            tasks = []
            for item in checked["items"]:
                emitted, _ = admit_item(item, body, packet, "独立核验")
                tasks.extend(emitted)
            request = batch_request(tasks, "独立核验", route_for("meaning"))
        self.assertEqual((packet, value), before)
        return checked, tasks, json.loads(request["messages"][1]["content"])

    def test_core_section_actions_and_forecasts_need_no_extra_B_while_facts_remain(self):
        body = ("# 核心结论\n\nR2玩家认可玩法。\n\n"
                "因此不少问题可以通过信息层级和引导解决，未必需要新增功能。\n\n"
                "后续差异化需要依靠混沌乱斗中没有的卡牌效果和局内事件。\n\n"
                "**图标分类与重抽机制。**\n\n"
                "### 6.2 问题一：战斗中读卡、选卡太难\n\n"
                "R3玩家不愿继续参与。\n\n"
                "这提示简略与详细需要真正分层，而不是简单删减。")
        value = self.scope_value(body, registration_fixture()["items"])
        checked, tasks, payload = self.first_B_targets(body, packet_fixture(), value)
        self.assertEqual([item["target"] for item in checked["items"]],
                         ["R2玩家认可玩法。", "R3玩家不愿继续参与。"])
        self.assertEqual(len(tasks), 2)
        self.assertTrue(all(item["importance"] == "core" for item in checked["items"]))
        self.assertEqual(sum(row["disposition"] == "no_claim" for row in checked["coverage"]), 6)
        self.assertEqual({target["target"] for target in payload["tasks"]},
                         {"R2玩家认可玩法。", "R3玩家不愿继续参与。"})

    def test_organization_number_does_not_hide_an_actual_qualitative_priority_claim(self):
        body = ("# 核心结论\n\n### 6.2 问题一：战斗中读卡、选卡太难\n\n"
                "R2玩家认可玩法。\n\n负面体验中最集中的问题是战斗中选卡。\n\nR3玩家不愿继续参与。")
        facts = registration_fixture()["items"]
        priority = deepcopy(facts[0])
        priority.update(item_id="PRIORITY", original="负面体验中最集中的问题是战斗中选卡。",
            target="负面体验中最集中的问题是战斗中选卡。", kind="inference", original_citations=[],
            required_source_refs=[unit["ref"] for unit in packet_fixture()["source_units"]
                                  if unit["question_key"] == "1"],
            business_role="实际写出的研究主次，材料是否支持仍交B")
        facts.append(priority)
        checked, tasks, payload = self.first_B_targets(body, packet_fixture(), self.scope_value(body, facts))
        self.assertEqual(len(tasks), 3)
        self.assertIn(priority["target"], [target["target"] for target in payload["tasks"]])
        self.assertFalse(any("首要" in target["target"] for target in payload["tasks"]))
        heading = next(row for row in checked["coverage"] if row["fragment_id"] == "F0002")
        self.assertEqual(heading["disposition"], "no_claim")
        self.assertEqual(next(item for item in checked["items"] if item["item_id"] == "PRIORITY")["importance"], "core")

    def test_player_request_and_mixed_advice_facts_stay_source_bound(self):
        body = ("# 建议\n\nR2希望给更多选卡时间。建议给更多选卡时间以减少干扰。\n\n"
                "R3不愿继续参与，因为奖励太少。\n\n优先处理交互，再考虑内容新增。")
        packet = packet_fixture()
        next(unit for unit in packet["source_units"] if unit["ref"] == "q1/r2")["original"] = "我希望给更多选卡时间。"
        facts = registration_fixture()["items"]
        for item, text in zip(facts, ["R2希望给更多选卡时间。", "R3不愿继续参与，因为奖励太少。"]):
            item.update(original=text, target=text, business_role="建议所承接的实际玩家诉求或意愿原因")
        checked, tasks, payload = self.first_B_targets(body, packet, self.scope_value(body, facts))
        self.assertEqual(len(tasks), 2)
        self.assertEqual({target["target"] for target in payload["tasks"]},
                         {"R2希望给更多选卡时间。", "R3不愿继续参与，因为奖励太少。"})
        self.assertEqual({unit["ref"] for unit in payload["source_pool"]}, {"q1/r2", "q2/r3"})
        self.assertEqual(checked["coverage"][-1]["disposition"], "no_claim")
        self.assertTrue(all(item["importance"] == "core" for item in checked["items"]))


class ApprovedScopeBoundaryTests(unittest.TestCase):
    def validate(self, raw, body, packet=None):
        packet = packet or packet_fixture()
        return validate_registration(raw, body, [b['id'] for b in fragments(body)], packet,
            delivered_refs=[u['ref'] for u in registration_sources(packet)])

    def test_standard_presentation_no_claim_keeps_actual_player_claim(self):
        body = '# 报告\n\n> 原始回答以英文和印尼文为主，文中引语均为中文意译。\n\nR2玩家认可玩法。'
        raw = registration_fixture(body)
        raw['items'] = raw['items'][1:]
        raw['coverage'][1].update(disposition='no_claim', item_ids=[], reason='标准语种及意译阅读说明')
        before = deepcopy(raw)
        checked = self.validate(raw, body)
        self.assertEqual(raw, before)
        self.assertEqual(len(checked['items']), 1)
        self.assertEqual(checked['items'][0]['original'], 'R2玩家认可玩法。')
        self.assertEqual(checked['items'][0]['required_source_refs'], ['q1/r2'])
        self.assertEqual(checked['items'][0]['importance'], 'core')
        self.assertEqual(checked['coverage'][1]['disposition'], 'no_claim')

    def test_presentation_exemption_does_not_remove_explicit_sample_quantity(self):
        packet, original_body, raw = metadata_quantity_fixture()
        body = original_body.replace('\n\n', '\n\n> 文中引语均为中文意译。\n\n', 1)
        blocks = fragments(body)
        item = raw['items'][0]
        item.update(fragment_ids=[blocks[-1]['id']], original=blocks[-1]['text'])
        raw['coverage'] = [
            {'fragment_id': blocks[0]['id'], 'disposition': 'no_claim', 'item_ids': [], 'reason': '标题'},
            {'fragment_id': blocks[1]['id'], 'disposition': 'no_claim', 'item_ids': [], 'reason': '标准阅读说明'},
            {'fragment_id': blocks[-1]['id'], 'disposition': 'registered', 'item_ids': [item['item_id']]}]
        checked = self.validate(raw, body, packet)['items'][0]
        self.assertEqual(checked['quantity'], item['quantity'])
        self.assertEqual(checked['required_checks'], ['source', 'quantity'])
        self.assertIn(STATISTICS_METADATA_REF, checked['required_source_refs'])

    def test_unconfirmed_cost_estimate_exemption_preserves_mixed_facts_and_core_dependencies(self):
        body = '# 建议\n\nR2玩家认可玩法。改动成本相对可控，可以先评估。\n\n完全分榜实现难度较大，需要评估。\n\nR3玩家不愿继续参与。'
        raw = registration_fixture(body)
        raw['items'] = [raw['items'][0], raw['items'][2]]
        raw['items'][0].update(original='R2玩家认可玩法。', target='R2玩家认可玩法。')
        raw['items'][1]['supports_core_ids'] = ['C2']
        raw['coverage'][2].update(disposition='no_claim', item_ids=[], reason='未声称研发确认的方案估计')
        checked = self.validate(raw, body)
        self.assertEqual(len(checked['items']), 2)
        self.assertEqual(checked['items'][1]['importance'], 'core')
        self.assertEqual(checked['items'][1]['supports_core_ids'], ['C2'])
        self.assertEqual(checked['items'][1]['required_source_refs'], ['q2/r3'])
        self.assertEqual(checked['coverage'][2]['disposition'], 'no_claim')

    def test_confirmed_engineering_fact_still_retains_actual_evidence_gap(self):
        from app.services.report_audit_packing import admit_item
        body = '# 建议\n\n研发已确认只需两周。'
        raw = registration_fixture(body)
        item = raw['items'][0]
        item.update(original_citations=[], required_source_refs=[], context_complete=False,
            gaps=[{'gap_id': 'E', 'kind': 'core_source_unclear', 'detail': '未取得所声称研发确认的记录', 'blocks': 'all'}])
        checked = self.validate(raw, body)['items'][0]
        self.assertEqual(checked['gaps'][0]['detail'], item['gaps'][0]['detail'])
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
            with self.assertRaises(ValueError):
                admit_item(checked, body, packet_fixture(), '固定规则')

    def test_C_scope_instructions_keep_metadata_actual_claims_and_material_responsibility(self):
        for text in ('研究者的质性主次归纳', '不能因未统计严格第一而留材料缺口或补造quantity任务',
                     '正文中的实际观点、案例和引语仍照常登记来源、原意及必要限定',
                     '新增数据事实仍须登记', '全部译文均经专业译员复核',
                     '未声称经过研发确认的实施成本、难度和推进顺序',
                     '同段玩家诉求、现状、机制及其他新增事实前提仍照常登记',
                     '已评估成本为某金额', '未取得必要材料时保留真实缺口'):
            self.assertIn(text, REGISTRATION_FORMAT)
        self.assertNotIn('若本条核验对象是针对报告内容全体的事实声明（如“文中玩家引述和经历均为中文意译”）', REGISTRATION_FORMAT)
        self.assertNotIn('正文直接断言“改动成本相对可控”等当前成本', REGISTRATION_FORMAT)


def registration_notes_fixture():
    body = "# 合成核心判断\n\n部分玩家表达保留旧玩法。\n\n最受认可的是变化和强化。"
    raw = registration_fixture()
    blocks = fragments(body)
    for item, block in zip(raw["items"], blocks[1:]):
        item.update(original=block["text"], target=block["text"], fragment_ids=[block["id"]],
                    original_citations=[], required_source_refs=[u["ref"] for u in packet_fixture()["source_units"]],
                    verification_notes=[{"field": "comparison_basis", "detail": "原句未明说按人数排列或研究归纳，交B结合完整原答核验"}])
    raw["items"][1].update(kind="comparison", comparison_targets=["变化", "强化", "其他认可点"])
    return body, raw


class ApprovedSummaryRoleBoundaryTests(unittest.TestCase):
    def test_same_topic_summary_can_be_ordinary_while_direct_necessary_case_stays_core(self):
        body = "# 一般街机期待\n\nR2提到解压、短局和玩法变化等多类期待。\n\nR3因为短局方便任务而选择该模式。"
        packet = packet_fixture()
        raw = registration_fixture(body)
        raw['items'][0].update(importance='supplementary', business_role='一般期待分类，不承担后文核心选择判断的必要支撑')
        raw['items'][1].update(importance='core', business_role='模式选择的直接必要案例')
        before = deepcopy(raw)
        checked = validate_registration(raw, body, [b['id'] for b in fragments(body)], packet,
            delivered_refs=[u['ref'] for u in packet['source_units']])
        self.assertEqual([i['importance'] for i in checked['items']], ['supplementary', 'core'])
        self.assertEqual(checked['items'][0]['required_source_refs'], ['q1/r2'])
        self.assertEqual(raw, before)
        invalid = deepcopy(raw)
        invalid['items'][0].update(supports_core_ids=['C3'], business_role='明确为核心选择判断的必要支撑')
        with self.assertRaisesRegex(ValueError, '核心必要支撑'):
            validate_registration(invalid, body, [b['id'] for b in fragments(body)], packet,
                delivered_refs=[u['ref'] for u in packet['source_units']])


class RegistrationOnlyBoundaryTests(unittest.TestCase):
    def cross_paragraph_fixture(self, *, combined):
        body = '# 合成报告\n\n归纳来看，主要有两类体验：\n\n- 认可玩法；\n- 参与意愿不足。'
        blocks = fragments(body)
        seed = registration_fixture()['items'][0]
        seed.update(item_id='SUMMARY', kind='inference', original_citations=[],
                    required_source_refs=['q1/r2', 'q2/r3'], verification_notes=[],
                    target='将玩法体验与参与意愿归为两类', report_internal_links=[])
        summary = deepcopy(seed)
        summary.update(original=blocks[1]['text'], fragment_ids=[blocks[1]['id']],
                       required_context_fragment_ids=[blocks[2]['id']])
        if combined:
            summary.update(original=body[blocks[1]['start']:blocks[2]['end']],
                           fragment_ids=[blocks[1]['id'], blocks[2]['id']], required_context_fragment_ids=[])
            items = [summary]
        else:
            detail = deepcopy(seed)
            detail.update(item_id='DETAIL', original=blocks[2]['text'], fragment_ids=[blocks[2]['id']],
                          required_context_fragment_ids=[blocks[1]['id']])
            items = [summary, detail]
        coverage = [{'fragment_id': blocks[0]['id'], 'disposition': 'no_claim', 'item_ids': [], 'reason': '标题'}]
        for block in blocks[1:]:
            coverage.append({'fragment_id': block['id'], 'disposition': 'registered',
                             'item_ids': [item['item_id'] for item in items if block['id'] in item['fragment_ids']]})
        return body, {'registration_contract': REGISTRATION_CONTRACT, 'items': items,
                      'coverage': coverage, 'context_requests': {}}

    def test_combined_intro_and_list_preserves_complete_contiguous_original_and_both_anchors(self):
        body, raw = self.cross_paragraph_fixture(combined=True)
        original = deepcopy(raw)
        item = self.validate(raw, body)['items'][0]
        self.assertEqual(item['original'], body[fragments(body)[1]['start']:])
        self.assertEqual(item['locations'][0]['fragment_ids'], ['F0002', 'F0003'])
        self.assertFalse(item['gaps'])
        self.assertEqual(raw, original)

    def test_split_intro_and_list_designate_the_other_paragraph_without_semantic_verdict(self):
        from app.services.report_audit_packing import admit_item
        body, raw = self.cross_paragraph_fixture(combined=False)
        items = self.validate(raw, body)['items']
        for item in items:
            with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
                tasks, _ = admit_item(item, body, packet_fixture(), '只按指定材料独立核验')
            self.assertEqual(len(tasks), 1)
            self.assertEqual({block['id'] for block in tasks[0]['snapshot']['report_context']}, {'F0002', 'F0003'})
            self.assertNotIn('verdict', item)
            self.assertNotIn('risk', item)
            self.assertFalse(item['gaps'])

    def test_context_delivery_still_rejects_unknown_ids_and_never_borrows_a_neighbor_implicitly(self):
        from app.services.report_audit_packing import admit_item
        body, raw = self.cross_paragraph_fixture(combined=False)
        invalid = deepcopy(raw)
        invalid['items'][0]['required_context_fragment_ids'] = ['F9999']
        with self.assertRaisesRegex(ValueError, '必要正文上下文不存在'):
            self.validate(invalid, body)
        # The C must explicitly designate needed background. General associations
        # do not authorize the platform to invent a context or use another task.
        raw['items'][0]['required_context_fragment_ids'] = []
        raw['items'][0]['report_internal_links'] = [{'fragment_ids': ['F0003'], 'source_refs': [], 'relationship': '主题相关'}]
        item = self.validate(raw, body)['items'][0]
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
            tasks, _ = admit_item(item, body, packet_fixture(), '独立核验')
        self.assertEqual([block['id'] for block in tasks[0]['snapshot']['report_context']], ['F0002'])

    def validate(self, raw, body):
        return validate_registration(raw, body, [b["id"] for b in fragments(body)], packet_fixture(),
                                     delivered_refs=[u["ref"] for u in packet_fixture()["source_units"]])

    def test_notes_preserve_full_materials_and_do_not_create_support_judgments(self):
        body, raw = registration_notes_fixture()
        before = deepcopy(raw)
        checked = self.validate(raw, body)
        self.assertEqual(raw, before)
        for item in checked["items"]:
            self.assertFalse(item["gaps"])
            self.assertEqual(item["verification_notes"], raw["items"][0]["verification_notes"])
            self.assertEqual(len(item["required_source_refs"]), 6)
            self.assertNotIn("verdict", item)

    def test_notes_cannot_hide_unread_answers_or_missing_context(self):
        body, raw = registration_notes_fixture()
        raw["items"][0]["context_complete"] = False
        checked = validate_registration(raw, body, [b["id"] for b in fragments(body)], packet_fixture(), delivered_refs=[])
        self.assertEqual({g["gap_id"] for g in checked["items"][0]["gaps"]}, {"unread", "context"})

    def test_attribution_note_is_preserved_in_frozen_B_without_a_C_verdict(self):
        from app.services.report_audit_packing import admit_item
        body, raw = registration_notes_fixture()
        note = {"field": "attribution", "detail": "两位玩家分别表达不同侧面；集合概括及原句归属交B按完整材料核对"}
        raw["items"][0]["verification_notes"] = [note]
        before = deepcopy(raw)
        item = self.validate(raw, body)["items"][0]
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
            tasks, _ = admit_item(item, body, packet_fixture(), '独立核验，不把C备注当结论')
        self.assertEqual(raw, before)
        self.assertEqual(item["verification_notes"], [note])
        self.assertEqual(tasks[0]["snapshot"]["verification_notes"], [note])
        self.assertEqual(tasks[0]["snapshot"]["original"], raw["items"][0]["original"])
        self.assertEqual(set(tasks[0]["snapshot"]["allowed_source_refs"]), set(item["required_source_refs"]))
        self.assertNotIn("verdict", item)
        self.assertNotIn("risk", item)

    def test_attribution_note_does_not_admit_C_verdict_or_risk_fields(self):
        body, raw = registration_notes_fixture()
        for note in ({"field": "verdict", "detail": "supported"},
                     {"field": "risk", "detail": "high"},
                     {"field": "attribution", "detail": "待核对", "verdict": "supported"},
                     {"field": "attribution", "detail": "待核对", "risk": "none"}):
            candidate = deepcopy(raw)
            candidate["items"][0]["verification_notes"] = [note]
            with self.assertRaisesRegex(ValueError, "核验备注|C不得输出"):
                self.validate(candidate, body)

    def test_notes_and_quantity_only_gaps_have_strict_structure(self):
        body, raw = registration_notes_fixture()
        for bad in ([{"field": "comparison_basis", "detail": "待核", "verdict": "supported"}],
                    [{"field": "unsupported", "detail": "C判为不支持"}], "不是数组"):
            candidate = deepcopy(raw)
            candidate["items"][0]["verification_notes"] = bad
            with self.assertRaises(ValueError):
                self.validate(candidate, body)
        raw["items"][0]["gaps"] = [{"gap_id": "q", "kind": "registration_missing", "detail": "缺原答", "blocks": "quantity"}]
        with self.assertRaisesRegex(ValueError, "仅数量阻断"):
            self.validate(raw, body)

    def test_legacy_gap_is_not_reclassified_using_its_chinese_detail(self):
        raw = registration_fixture()
        raw.pop("registration_contract")
        raw["items"][0]["gaps"] = [{"gap_id": "old", "kind": "scope_unclear", "detail": "部分未入词表，案例不能证明主次", "fields": ["population"]}]
        item = self.validate(raw, BODY)["items"][0]
        self.assertEqual(item["gaps"], raw["items"][0]["gaps"])
        self.assertNotIn("verification_notes", item)
        raw["items"][0]["registration_contract"] = REGISTRATION_CONTRACT
        with self.assertRaisesRegex(ValueError, "伪造"):
            self.validate(raw, BODY)


def capabilities():
    result = {}
    for phase in ("registration", "supplement", "meaning", "scope"):
        model = config.LLM_AUDIT_REGISTRATION_MODEL if phase == "registration" else config.LLM_POSTWRITE_MODEL if phase == "supplement" else config.LLM_AUDIT_VERIFIER_MODEL
        reasoning = config.LLM_AUDIT_REGISTRATION_REASONING if phase == "registration" else config.LLM_POSTWRITE_REASONING if phase == "supplement" else config.LLM_AUDIT_VERIFIER_REASONING
        result[phase] = {"model": model, "reasoning": reasoning, "protocol": "messages", "context_tokens": 100000,
                         "output_tokens": 1024, "margin_tokens": 256, "counter": "utf8_bytes",
                         "calibration_id": "synthetic-test-only", "gateway_fingerprint": fingerprint(config.LLM_API_BASE)}
        if phase == "registration":
            result[phase]["max_owner_fragments"] = 20
    return json.dumps(result)


class RegistrationContracts(unittest.TestCase):
    def test_misplaced_question_group_feedback_identifies_citation_field_without_repairing_it(self):
        value = registration_fixture()
        value['items'][0]['original_citations'][0]['source_refs'] = ['@question/1']
        before = deepcopy(value)
        with self.assertRaises(ValueError) as caught:
            validate_registration(value, BODY, [r['id'] for r in fragments(BODY)], packet_fixture(), delivered_refs=[])
        self.assertIn('C条目C2', str(caught.exception))
        self.assertIn('original_citations[0].source_refs=@question/1', str(caught.exception))
        self.assertIn('程序不会代选来源', str(caught.exception))
        self.assertEqual(value, before)

    def test_internal_question_group_is_an_exact_C_association_not_an_original_citation(self):
        value = registration_fixture()
        value['items'][0]['report_internal_links'] = [
            {'fragment_ids': ['F0002'], 'source_refs': ['@question/1'], 'relationship': '相关材料'}]
        before = deepcopy(value)
        packet = packet_fixture()
        from app.services.report_audit_registration import registration_source_groups
        group = registration_source_groups(packet)['@question/1']
        explicit = deepcopy(value)
        explicit['items'][0]['report_internal_links'][0]['source_refs'] = group
        kwargs = {'delivered_refs': [s['ref'] for s in registration_sources(packet)]}
        ids = [r['id'] for r in fragments(BODY)]
        accepted = validate_registration(value, BODY, ids, packet, **kwargs)
        self.assertEqual(accepted, validate_registration(explicit, BODY, ids, packet, **kwargs))
        item = accepted['items'][0]
        link = next(r for r in item['source_records'] if r['provenance'] == 'report_internal_link')
        self.assertEqual(link['source_refs'], group)
        self.assertEqual(item['original_citations'], before['items'][0]['original_citations'])
        self.assertNotIn('historical_usage_verified', link)
        self.assertEqual(value, before)

    def test_internal_question_group_does_not_hide_unread_or_unknown_material(self):
        packet = packet_fixture(); value = registration_fixture()
        value['items'][0]['report_internal_links'] = [
            {'fragment_ids': ['F0002'], 'source_refs': ['@question/1'], 'relationship': '明确整题关联'}]
        checked = validate_registration(value, BODY, [r['id'] for r in fragments(BODY)], packet,
            delivered_refs=['q1/r2'])['items'][0]
        unread = next(g for g in checked['gaps'] if g['gap_id'] == 'unread')
        self.assertTrue({'q1/r3', 'q1/r4'} <= set(unread['source_refs']))
        value['items'][0]['report_internal_links'][0]['source_refs'] = ['@question/999']
        with self.assertRaisesRegex(ValueError, '冻结目录外的整题来源引用'):
            validate_registration(value, BODY, [r['id'] for r in fragments(BODY)], packet, delivered_refs=[])

    def test_legal_required_question_group_stays_complete_and_does_not_expand_original_citation(self):
        from app.services.report_audit_registration import registration_source_groups
        packet = packet_fixture(); value = registration_fixture(); before = deepcopy(value)
        value['items'][0]['required_source_refs'] = ['@question/1']
        expected = set(registration_source_groups(packet)['@question/1'])
        accepted = validate_registration(value, BODY, [r['id'] for r in fragments(BODY)], packet,
            delivered_refs=[s['ref'] for s in registration_sources(packet)])['items'][0]
        self.assertEqual(set(accepted['required_source_refs']), expected)
        self.assertEqual(accepted['original_citations'], before['items'][0]['original_citations'])

    def test_anaphoric_original_citation_is_not_rejected_for_lacking_a_repeated_player_number(self):
        body = '# 合成报告\n\nR2玩家认可玩法。该玩家觉得有趣。'
        value = registration_fixture(body)
        value['items'][0]['original_citations'][0]['raw_citation'] = '该玩家'
        accepted = validate_registration(value, body, [r['id'] for r in fragments(body)], packet_fixture(),
            delivered_refs=[s['ref'] for s in registration_sources(packet_fixture())])['items'][0]
        self.assertEqual(accepted['original_citations'][0]['raw_citation'], '该玩家')
        self.assertEqual(accepted['original_citations'][0]['source_refs'], ['q1/r2'])

    def test_question_definition_delivery_is_complete_located_and_not_a_player(self):
        body, packet, value = question_definition_fixture()
        before = deepcopy(packet)
        payload = registration_payload(body, ["F0002"], packet)
        units = [u for u in payload["source_units"] if u.get("kind") == "question_definition"]
        self.assertEqual(len(units), len(packet["questions"]))
        for unit, question in zip(units, packet["questions"]):
            self.assertEqual(json.loads(unit["original"]), question)
            self.assertEqual(unit["frozen_locator"]["document_hash"], fingerprint(question))
            self.assertIsNone(unit["player"])
            self.assertIsNone(unit["source_row"])
        accepted = validate_registration(value, body, ["F0001", "F0002"], packet,
            delivered_refs=[u["ref"] for u in payload["source_units"]])["items"][0]
        self.assertFalse(accepted["gaps"])
        self.assertFalse(accepted["a_supplements"])
        self.assertEqual(packet, before)

    def test_question_definition_must_be_explicitly_delivered_and_cannot_be_fabricated(self):
        body, packet, value = question_definition_fixture()
        item = validate_registration(value, body, ["F0001", "F0002"], packet, delivered_refs=[])["items"][0]
        self.assertTrue(any(gap["gap_id"] == "unread" for gap in item["gaps"]))
        value["items"][0]["required_source_refs"] = ["metadata/question/999"]
        with self.assertRaisesRegex(ValueError, "不存在的来源编号"):
            validate_registration(value, body, ["F0001", "F0002"], packet, delivered_refs=[])
        packet["source_units"][0]["ref"] = "metadata/question/1"
        with self.assertRaisesRegex(ValueError, "编号重复或与原回答冲突"):
            registration_sources(packet)

    def test_question_definition_cannot_replace_or_misattribute_named_player_evidence(self):
        packet = packet_fixture()
        raw = registration_fixture()
        raw["items"][0].update(original_citations=[], required_source_refs=["metadata/question/1"])
        delivered = [u["ref"] for u in registration_sources(packet)]
        with self.assertRaisesRegex(ValueError, "玩家事实不能"):
            validate_registration(raw, BODY, [b["id"] for b in fragments(BODY)], packet, delivered_refs=delivered)
        raw["items"][0]["required_source_refs"].append("q1/r3")
        with self.assertRaisesRegex(ValueError, "明确玩家不一致"):
            validate_registration(raw, BODY, [b["id"] for b in fragments(BODY)], packet, delivered_refs=delivered)
        raw["items"][0]["required_source_refs"] = ["metadata/question/1", "q1/r2"]
        accepted = validate_registration(raw, BODY, [b["id"] for b in fragments(BODY)], packet, delivered_refs=delivered)
        self.assertFalse(accepted["items"][0]["gaps"])

    def test_full_context_map_is_lossless_without_expanding_owner_or_sources(self):
        report = "# 🎮标题\n\nR2玩家认可玩法。\n\n同一句。\n\n同一句。\n\nR3玩家不愿继续参与。"
        packet, previous = packet_fixture(), {"items": [{"item_id": "old", "gaps": []}]}
        before = deepcopy((packet, previous))
        payload = registration_payload(report, ["F0002"], packet, previous=previous)
        blocks = payload["readonly_report_fragments"]
        self.assertEqual(payload["readonly_report"], report)
        self.assertEqual(payload["body_hash"], fingerprint(report))
        self.assertEqual([row["id"] for row in blocks], ["F0001", "F0002", "F0003", "F0004", "F0005"])
        for row in blocks:
            self.assertEqual(report[row["start"]:row["end"]], row["text"])
        self.assertNotEqual(blocks[2]["start"], blocks[3]["start"])
        self.assertEqual(payload["owner_fragment_ids"], ["F0002"])
        self.assertEqual(payload["owner_fragments"], [blocks[1]])
        self.assertEqual([u for u in payload["source_units"] if u.get("kind") != "question_definition"],
                         [u for u in packet["source_units"] if u["source_row"] == 2])
        self.assertEqual(payload["previous_registration"], previous)
        self.assertEqual((packet, previous), before)

    def test_requested_body_context_resolves_outside_owner_without_material_mutation(self):
        packet = packet_fixture()
        previous = registration_fixture()
        plain = registration_payload(BODY, ["F0002"], packet, previous=previous)
        requested = registration_payload(BODY, ["F0002"], packet, previous=previous,
                                         requested={"fragment_ids": ["F0003", "F0001", "F0003"]})
        self.assertEqual(requested["requested_context_fragment_ids"], ["F0001", "F0003"])
        self.assertEqual({k: v for k, v in requested.items() if k != "requested_context_fragment_ids"},
                         {k: v for k, v in plain.items() if k != "requested_context_fragment_ids"})
        value = registration_fixture()
        with self.assertRaisesRegex(ValueError, "仅位于辅助范围"):
            validate_registration(value, BODY, ["F0002"], packet,
                                  delivered_refs=[u["ref"] for u in packet["source_units"]])

    def test_requested_body_context_rejects_unknown_and_malformed_ids(self):
        for ids in (["F9999"], "F0003", [3], {}, None):
            with self.subTest(ids=ids), self.assertRaisesRegex(ValueError, "正文段落"):
                registration_payload(BODY, ["F0002"], packet_fixture(), requested={"fragment_ids": ids})

    def test_lossless_unicode_offsets_and_repeated_sentence(self):
        report = "# 标题\n\n同一句。\n\n同一句。\n\n末尾"
        blocks = fragments(report)
        for block in blocks:
            self.assertEqual(report[block["start"]:block["end"]], block["text"])
        self.assertNotEqual(blocks[1]["start"], blocks[2]["start"])

    def test_c_cannot_output_verdict_or_risk_even_nested(self):
        for field in ("verdict", "risk", "historical_usage_verified"):
            value = registration_fixture()
            value["items"][0][field] = "supported"
            with self.assertRaisesRegex(ValueError, "C不得"):
                validate_registration(value, BODY, [row["id"] for row in fragments(BODY)], packet_fixture(), delivered_refs=[])

    def test_c_readonly_registered_index_never_exposes_b_results_or_risk(self):
        registered = validated_items()[0]
        registered.update(results=[{"verdict": "issue", "risk": "high", "reason": "B不能回流C"}], state="completed")
        payload = registration_payload(BODY, ["F0003"], packet_fixture(), registered_index=[registered])
        index = payload["readonly_registered_index"]
        self.assertEqual(index[0]["original"], registered["original"])
        self.assertNotIn("results", index[0])
        self.assertNotIn("state", index[0])
        self.assertNotIn("B不能回流C", json.dumps(payload, ensure_ascii=False))

    def test_missing_actual_source_is_a_registration_gap(self):
        value = registration_fixture()
        result = validate_registration(value, BODY, [row["id"] for row in fragments(BODY)], packet_fixture(), delivered_refs=[])
        self.assertTrue(all(item["gaps"] for item in result["items"]))
        payload = registration_payload(BODY, ["F0002"], packet_fixture())
        self.assertEqual({unit["source_row"] for unit in payload["source_units"]
                          if unit.get("kind") != "question_definition"}, {2})

    def test_statistical_metadata_is_delivered_from_exact_frozen_span_without_mutating_players(self):
        packet = metadata_packet_fixture()
        packet["statistics_markdown"] = "🎮统计\n<metadata>\n  总样本: 3, 有效样本: 3  \n</metadata>"
        before = deepcopy(packet)
        payload = registration_payload(METADATA_BODY, ["F0002"], packet)
        metadata = [unit for unit in payload["source_units"] if unit.get("kind") == "statistics_metadata"]
        self.assertEqual(len(metadata), 1)
        unit = metadata[0]
        self.assertEqual(unit["ref"], STATISTICS_METADATA_REF)
        self.assertEqual(unit["original"], "总样本: 3, 有效样本: 3")
        self.assertEqual(unit["kind"], "statistics_metadata")
        self.assertIsNone(unit["player"])
        location = unit["frozen_locator"]
        self.assertEqual(packet["statistics_markdown"][location["start"]:location["end"]], unit["original"])
        self.assertEqual(location["document_hash"], fingerprint(packet["statistics_markdown"]))
        self.assertIn([STATISTICS_METADATA_REF, None, None, None], payload["source_index"])
        self.assertEqual(packet, before)

    def test_empty_or_missing_statistics_metadata_does_not_fabricate_a_source(self):
        for markdown in ("", "# 只有统计图表", "<metadata>  </metadata>"):
            packet = packet_fixture()
            packet["statistics_markdown"] = markdown
            self.assertEqual([u for u in registration_sources(packet) if u.get("kind") != "question_definition"],
                             packet["source_units"])

    def test_metadata_registration_is_complete_and_does_not_create_an_A_source_gap(self):
        item = validated_metadata_item()
        self.assertFalse(item["gaps"])
        self.assertEqual(item["required_source_refs"], [STATISTICS_METADATA_REF])
        self.assertFalse(item["a_supplements"])
        with self.assertRaisesRegex(ValueError, "没有核心来源缺口"):
            supplement_request(item, metadata_packet_fixture())

    def test_statistics_metadata_cannot_replace_a_player_or_hide_wrong_player_binding(self):
        packet = metadata_packet_fixture()
        value = registration_fixture()
        value["items"][0]["original_citations"] = []
        value["items"][0]["required_source_refs"] = [STATISTICS_METADATA_REF]
        delivered = [unit["ref"] for unit in registration_sources(packet)]
        with self.assertRaisesRegex(ValueError, "玩家事实不能"):
            validate_registration(value, BODY, [b["id"] for b in fragments(BODY)], packet, delivered_refs=delivered)
        value["items"][0]["required_source_refs"].append("q1/r3")
        with self.assertRaisesRegex(ValueError, "明确玩家不一致"):
            validate_registration(value, BODY, [b["id"] for b in fragments(BODY)], packet, delivered_refs=delivered)
        value["items"][0]["required_source_refs"] = [STATISTICS_METADATA_REF, "q1/r2"]
        result = validate_registration(value, BODY, [b["id"] for b in fragments(BODY)], packet, delivered_refs=delivered)
        self.assertFalse(result["items"][0]["gaps"])

    def test_statistics_source_collision_or_unavailable_reference_is_rejected(self):
        packet = metadata_packet_fixture()
        packet["source_units"][0]["ref"] = STATISTICS_METADATA_REF
        with self.assertRaisesRegex(ValueError, "编号与原回答冲突"):
            registration_sources(packet)
        with self.assertRaisesRegex(ValueError, "不存在的来源编号"):
            validated_metadata_item(packet_fixture())

    def test_core_support_cannot_be_silently_downgraded(self):
        value = registration_fixture()
        value["items"][0].update(importance="supplementary", supports_core_ids=["K1"])
        with self.assertRaisesRegex(ValueError, "核心必要支撑"):
            validate_registration(value, BODY, [row["id"] for row in fragments(BODY)], packet_fixture(), delivered_refs=[])

    def test_needed_argument_dependency_retains_importance_even_when_source_disagrees(self):
        packet = packet_fixture()
        packet["source_units"][0]["original"] = "我不认可这个玩法"
        for level in ("core", "undetermined"):
            with self.subTest(level=level):
                value = registration_fixture()
                value["items"][0].update(importance=level, supports_core_ids=["C3"])
                before = deepcopy(value)
                accepted = validate_registration(value, BODY, [row["id"] for row in fragments(BODY)], packet,
                    delivered_refs=[unit["ref"] for unit in packet["source_units"]])
                item = accepted["items"][0]
                self.assertEqual((item["importance"], item["supports_core_ids"]), (level, ["C3"]))
                self.assertEqual(item["required_source_refs"], ["q1/r2"])
                self.assertEqual(accepted["coverage"], value["coverage"])
                self.assertEqual(len(accepted["items"]), len(value["items"]))
                self.assertEqual(value, before, "不能为通过机械检查删依赖、改来源或改原候选")
                self.assertFalse({"risk", "verdict", "supported"}.intersection(item))
                for judgment in ("verdict", "risk"):
                    invalid = deepcopy(value)
                    invalid["items"][0][judgment] = "issue" if judgment == "verdict" else "high"
                    with self.assertRaisesRegex(ValueError, "C不得输出报告正确性"):
                        validate_registration(invalid, BODY, [row["id"] for row in fragments(BODY)], packet,
                                              delivered_refs=[unit["ref"] for unit in packet["source_units"]])
                invalid = deepcopy(value)
                invalid["items"][0]["importance"] = "supplementary"
                with self.assertRaisesRegex(ValueError, "核心必要支撑"):
                    validate_registration(invalid, BODY, [row["id"] for row in fragments(BODY)], packet,
                                          delivered_refs=[unit["ref"] for unit in packet["source_units"]])

    def test_general_background_link_can_remain_supplementary_without_necessary_dependency(self):
        body = "# 研究背景\n\nR2玩家认可玩法。\n\n# 核心结论\n\nR3玩家不愿继续参与。"
        value = registration_fixture(body)
        blocks = fragments(body)
        background = value["items"][0]
        background.update(importance="supplementary", business_role="一般背景说明", supports_core_ids=[],
            report_internal_links=[{"fragment_ids": [blocks[3]["id"]], "source_refs": ["q1/r2"],
                                    "relationship": "同一玩法的背景关联，不是核心判断必不可少的论据"}])
        original = deepcopy(value)
        packet = packet_fixture()
        accepted = validate_registration(value, body, [row["id"] for row in blocks], packet,
            delivered_refs=[unit["ref"] for unit in packet["source_units"]])
        item = accepted["items"][0]
        self.assertEqual((item["importance"], item["supports_core_ids"]), ("supplementary", []))
        self.assertEqual(item["report_internal_links"], background["report_internal_links"])
        self.assertTrue(any(row["provenance"] == "report_internal_link" for row in item["source_records"]))
        self.assertEqual(value, original)

    def test_substantive_core_range_is_not_background_even_without_explicit_dependencies(self):
        body = "# 核心结论\n\nR2玩家认可玩法。\n\n# 研究背景\n\nR3玩家不愿继续参与。"
        packet = packet_fixture()
        value = registration_fixture(body)
        value["items"][0].update(importance="supplementary", supports_core_ids=[])
        original = deepcopy(value)
        with self.assertRaisesRegex(ValueError, "核心结论范围的实质判断"):
            validate_registration(value, body, [row["id"] for row in fragments(body)], packet,
                                  delivered_refs=[unit["ref"] for unit in packet["source_units"]])
        self.assertEqual(value, original, "拒收不能自动升降级或删除登记内容")
        for level in ("core", "undetermined"):
            with self.subTest(level=level):
                corrected = deepcopy(value)
                corrected["items"][0]["importance"] = level
                accepted = validate_registration(corrected, body, [row["id"] for row in fragments(body)], packet,
                    delivered_refs=[unit["ref"] for unit in packet["source_units"]])
                self.assertEqual(accepted["items"][0]["importance"], level)
                self.assertEqual(accepted["items"][0]["supports_core_ids"], [])
                self.assertEqual(len(accepted["items"]), len(corrected["items"]))

    def test_controlled_sample_fields_have_distinct_values_and_exact_frozen_locations(self):
        packet, body, _ = metadata_quantity_fixture()
        before = deepcopy(packet)
        payload = registration_payload(body, ["F0002"], packet)
        metadata = payload["statistics_metadata"]
        self.assertTrue(metadata["available"])
        self.assertEqual({key: row["value"] for key, row in metadata["fields"].items()}, {"total_samples": 10, "valid_samples": 8})
        for row in metadata["fields"].values():
            locator = row["frozen_locator"]
            self.assertEqual(packet["statistics_markdown"][locator["start"]:locator["end"]], str(row["value"]))
            self.assertEqual(locator["document_hash"], fingerprint(packet["statistics_markdown"]))
        source = next(unit for unit in payload["source_units"] if unit["ref"] == STATISTICS_METADATA_REF)
        self.assertEqual(metadata["source_hash"], fingerprint(source["original"]))
        self.assertEqual(packet, before)

    def test_sample_metadata_missing_duplicate_unsupported_or_conflicting_never_guesses(self):
        packet, body, value = metadata_quantity_fixture()
        for markdown in ("", "<metadata>总样本: 10, 有效样本: 8</metadata>" * 2,
                         "<metadata>总样本: 10, 有效样本: 11</metadata>",
                         "<metadata>总样本: 10, 有效样本: 8, 全空被排除: 1 条</metadata>",
                         "<metadata>总样本: 10, 总样本: 9, 有效样本: 8</metadata>",
                         "<metadata>total: 10, valid: 8</metadata>", "随文引用<metadata>总样本: 10, 有效样本: 8</metadata>"):
            with self.subTest(markdown=markdown):
                packet["statistics_markdown"] = markdown
                self.assertFalse(statistics_metadata(packet)["available"])
                with self.assertRaises(ValueError):
                    validate_registration(value, body, ["F0001", "F0002"], packet, delivered_refs=[STATISTICS_METADATA_REF])

    def test_metadata_quantity_explicit_fields_are_preserved_without_C_verdict(self):
        packet, body, value = metadata_quantity_fixture()
        value["items"][0]["quantity"]["metadata_counts"][1]["reported_count"] = 7
        before = deepcopy(value)
        accepted = validate_registration(value, body, ["F0001", "F0002"], packet, delivered_refs=[STATISTICS_METADATA_REF])
        self.assertEqual(accepted["items"][0]["quantity"], value["items"][0]["quantity"])
        self.assertFalse(accepted["items"][0]["gaps"])
        self.assertEqual(value, before, "报告值即使错误也不能由C校验器悄悄纠正")
        for change in ({"metadata_counts": [{"field": "total_samples", "reported_count": True}]},
                       {"metadata_counts": [{"field": "total", "reported_count": 10}]},
                       {"metadata_counts": [{"field": "total_samples", "reported_count": 10}] * 2},
                       {"question_keys": ["1"]}, {"metadata_source_ref": "q1/r2"}):
            with self.subTest(change=change):
                candidate = deepcopy(value)
                candidate["items"][0]["quantity"].update(change)
                with self.assertRaises(ValueError):
                    validate_registration(candidate, body, ["F0001", "F0002"], packet, delivered_refs=[STATISTICS_METADATA_REF])

    def test_quantity_group_and_range_labels_rejected_before_B_without_autocorrection(self):
        packet, body, value = exclusive_quantity_fixture()
        for change in ({"group": "仅参与玩家"}, {"group": {}}, {"group": {"question_key": "3", "values": "参与"}},
                       {"group": {"question_key": "1", "values": ["参与"]}}, {"scope_text": "3年以上"}, {"scope_text": "神话不朽"},
                       {"question_keys": []}, {"question_keys": ["unknown"]}):
            candidate = deepcopy(value)
            candidate["items"][0]["quantity"].update(change)
            before = deepcopy(candidate)
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_registration(candidate, body, ["F0001", "F0002"], packet,
                    delivered_refs=[unit["ref"] for unit in packet["source_units"]])
            self.assertEqual(candidate, before)
        accepted = validate_registration(value, body, ["F0001", "F0002"], packet,
            delivered_refs=[unit["ref"] for unit in packet["source_units"]])
        self.assertEqual(accepted["items"][0]["quantity"], value["items"][0]["quantity"])
        unknown = deepcopy(value)
        unknown["items"][0]["quantity"].update(question_keys=[], scope_restriction_item_ids=[])
        unknown["items"][0]["original"] = "2位参与玩家回答了评价题"
        unknown["items"][0]["gaps"] = [{"gap_id": "scope", "kind": "scope_unclear", "detail": "被计数题目待确认", "fields": ["question_keys"]}]
        accepted = validate_registration(unknown, body, ["F0001", "F0002"], packet,
            delivered_refs=[unit["ref"] for unit in packet["source_units"]])
        self.assertTrue(accepted["items"][0]["gaps"], "明确未知范围可以正常保留待补，不自动猜题目")

    def test_only_group_count_requires_independent_complete_restriction_and_can_request_unread_sources(self):
        packet, body, value = exclusive_quantity_fixture()
        bad = deepcopy(value)
        bad["items"][0]["quantity"].pop("scope_restriction_item_ids")
        with self.assertRaisesRegex(ValueError, "另登记独立"):
            validate_registration(bad, body, ["F0001", "F0002"], packet, delivered_refs=[])
        for link in (["N"], ["missing"]):
            bad = deepcopy(value)
            bad["items"][0]["quantity"]["scope_restriction_item_ids"] = link
            with self.assertRaisesRegex(ValueError, "同批独立"):
                validate_registration(bad, body, ["F0001", "F0002"], packet, delivered_refs=[])
        missing = deepcopy(value)
        missing["items"][1]["required_source_refs"].remove("q1/r4")
        with self.assertRaisesRegex(ValueError, "完整原答"):
            validate_registration(missing, body, ["F0001", "F0002"], packet,
                delivered_refs=[unit["ref"] for unit in packet["source_units"]])
        value["context_requests"] = {"source_refs": ["q1/r4"]}
        pending = validate_registration(value, body, ["F0001", "F0002"], packet,
            delivered_refs=[unit["ref"] for unit in packet["source_units"] if unit["ref"] != "q1/r4"])
        self.assertEqual(pending["context_requests"]["source_refs"], ["q1/r4"])
        self.assertTrue(pending["items"][1]["gaps"])
        self.assertEqual(pending["items"][0]["quantity"]["scope_restriction_item_ids"], ["ONLY"])

    def test_single_player_cannot_be_bound_to_another_players_answer(self):
        value = registration_fixture()
        value["items"][0]["required_source_refs"] = ["q1/r3"]
        value["items"][0]["original_citations"][0]["source_refs"] = ["q1/r3"]
        with self.assertRaisesRegex(ValueError, "正文明确玩家"):
            validate_registration(value, BODY, [row["id"] for row in fragments(BODY)], packet_fixture(), delivered_refs=[])

    def test_one_named_counterexample_allows_complete_group_background(self):
        body = "# 网络问题\n\n这部分与测试环境有关，但R2的对比提示不能完全归因于服务器。"
        packet = packet_fixture()
        packet["source_units"][0]["original"] = "其他模式不卡，只有这个模式卡。"
        value = registration_fixture(body)
        item = value["items"][0]
        item["required_source_refs"] = ["q1/r2", "q1/r3", "q1/r4"]
        item["report_internal_links"] = [{"fragment_ids": ["F0002"], "source_refs": ["q1/r3", "q1/r4"],
                                          "relationship": "同段被概括的群体背景，并非R2个人经历"}]
        before = deepcopy(value)
        accepted = validate_registration(value, body, [b["id"] for b in fragments(body)], packet,
                                        delivered_refs=[u["ref"] for u in packet["source_units"]])["items"][0]
        self.assertEqual(accepted["original"], before["items"][0]["original"])
        self.assertEqual(accepted["required_source_refs"], ["q1/r2", "q1/r3", "q1/r4"])
        self.assertEqual(accepted["source_records"][0]["source_refs"], ["q1/r2"])
        self.assertFalse(accepted["gaps"])

    def test_wrong_direct_named_citation_cannot_hide_behind_own_background(self):
        value = registration_fixture()
        value["items"][0]["required_source_refs"] = ["q1/r2", "q1/r3"]
        value["items"][0]["original_citations"][0]["source_refs"] = ["q1/r3"]
        with self.assertRaisesRegex(ValueError, "条目C2.*q1/r3"):
            validate_registration(value, BODY, [b["id"] for b in fragments(BODY)], packet_fixture(),
                                  delivered_refs=[u["ref"] for u in packet_fixture()["source_units"]])

    def test_other_player_background_is_unread_material_not_wrong_attribution(self):
        value = registration_fixture()
        value["items"][0]["required_source_refs"] = ["q1/r2", "q1/r4"]
        accepted = validate_registration(value, BODY, [b["id"] for b in fragments(BODY)], packet_fixture(),
                                        delivered_refs=["q1/r2", "q2/r3"])["items"][0]
        self.assertEqual(accepted["required_source_refs"], ["q1/r2", "q1/r4"])
        gap = next(g for g in accepted["gaps"] if g["gap_id"] == "unread")
        self.assertEqual(gap["source_refs"], ["q1/r4"])

    def test_literal_wrong_player_reference_stays_for_independent_B(self):
        body = "# 错引对照\n\nR2玩家认可玩法。[q1/r3]"
        value = registration_fixture(body)
        value["items"][0]["required_source_refs"] = ["q1/r3"]
        value["items"][0]["original_citations"] = [{"raw_citation": "q1/r3", "source_refs": ["q1/r3"]}]
        accepted = validate_registration(value, body, [b["id"] for b in fragments(body)], packet_fixture(),
                                        delivered_refs=["q1/r3"])["items"][0]
        self.assertEqual(accepted["source_records"][0]["source_refs"], ["q1/r3"])
        self.assertEqual(accepted["original"], value["items"][0]["original"])

    def test_same_original_with_different_references_is_not_silently_merged(self):
        value = registration_fixture()
        extra = deepcopy(value["items"][0])
        extra["item_id"] = "second-citation"
        extra["original_citations"][0]["source_refs"] = ["q2/r2"]
        extra["required_source_refs"] = ["q2/r2"]
        value["items"].append(extra)
        value["coverage"][1]["item_ids"].append(extra["item_id"])
        packet = packet_fixture()
        items = validate_registration(value, BODY, [row["id"] for row in fragments(BODY)], packet,
                                      delivered_refs=[unit["ref"] for unit in packet["source_units"]])["items"]
        self.assertEqual(len({item["id"] for item in items}), 3)
        self.assertNotEqual(items[0]["id"], items[-1]["id"])

    def test_original_wrong_reference_is_preserved(self):
        body = BODY.replace("R2玩家认可玩法。", "R2玩家认可玩法。[q99/r2]")
        value = registration_fixture(body)
        value["items"][0]["original_citations"][0]["raw_citation"] = "q99/r2"
        value["items"][0]["original_citations"][0]["source_refs"] = ["q99/r2"]
        item = validate_registration(value, body, [row["id"] for row in fragments(body)], packet_fixture(),
                                     delivered_refs=[unit["ref"] for unit in packet_fixture()["source_units"]])["items"][0]
        self.assertEqual(item["source_defects"], ["q99/r2"])
        self.assertEqual(item["source_records"][0]["source_refs"], ["q99/r2"])

    def test_fabricated_unknown_source_is_registration_error_not_report_error(self):
        value = registration_fixture()
        value["items"][0]["original_citations"][0]["source_refs"] = ["invented-ref"]
        with self.assertRaisesRegex(ValueError, "未知来源应留缺口"):
            validate_registration(value, BODY, [row["id"] for row in fragments(BODY)], packet_fixture(), delivered_refs=[])

    def test_core_unknown_source_triggers_independent_disclosure_gap(self):
        value = registration_fixture()
        value["items"][0]["original_citations"] = []
        value["items"][0]["required_source_refs"] = []
        item = validate_registration(value, BODY, [row["id"] for row in fragments(BODY)], packet_fixture(), delivered_refs=[])["items"][0]
        self.assertTrue(any(gap["kind"] == "core_source_unclear" for gap in item["gaps"]))

    def test_supplement_cannot_change_scope_and_never_proves_historical_usage(self):
        item = validated_items()[0]
        item["gaps"] = [{"gap_id": "G1", "kind": "core_source_unclear", "detail": "意愿来源未明"}]
        request = supplement_request(item, packet_fixture())
        answer = {"supplement_id": request["supplement_id"], "disclosure_status": "provided", "source_refs": ["q2/r2"],
                  "relationship": "该题涉及意愿", "known_scope": request["known_scope"]}
        revised = apply_supplement(item, request, answer, packet_fixture())
        self.assertEqual(revised["original_citations"], item["original_citations"])
        self.assertFalse(revised["a_supplements"][0]["historical_usage_verified"])
        answer["known_scope"] = {"population": "only_supporters"}
        with self.assertRaisesRegex(ValueError, "口径"):
            apply_supplement(item, request, answer, packet_fixture())
        revised["frozen_task_ids"] = ["task"]
        with self.assertRaisesRegex(ValueError, "已冻结"):
            apply_supplement(revised, request, answer, packet_fixture())


    def test_unknown_scope_disclosure_requires_original_anchor_and_c_verification(self):
        item = validated_items()[0]
        item["quantity"] = {"question_keys": [], "population": "all"}
        item["gaps"] = [{"gap_id": "source", "kind": "core_source_unclear", "detail": "未明确来源"},
                        {"gap_id": "scope", "kind": "scope_unclear", "detail": "题目未知", "fields": ["question_keys"]}]
        request = supplement_request(item, packet_fixture())
        self.assertEqual(request["unknown_scope_fields"], ["question_keys"])
        answer = {"supplement_id": request["supplement_id"], "known_scope": request["known_scope"],
                  "disclosure_status": "provided", "source_refs": ["q1/r2"], "relationship": "玩法题回答",
                  "scope_clarifications": [{"field": "question_keys", "value": ["1"],
                    "original_anchor": "认可玩法", "explanation": "原句判断的是玩法评价"}]}
        old = apply_supplement(item, request, answer, packet_fixture())
        self.assertEqual(old["quantity"], item["quantity"])
        revised = deepcopy(old)
        revised["quantity"]["question_keys"] = ["1"]
        with self.assertRaisesRegex(ValueError, "未知字段"):
            preserve_disclosed_scope(old, revised)
        revised["scope_clarification_checks"] = [{"field": "question_keys", "accepted": True, "reason": "原句玩法与原题一致"}]
        preserve_disclosed_scope(old, revised)
        revised["quantity"]["population"] = "answered"
        with self.assertRaisesRegex(ValueError, "既定口径"):
            preserve_disclosed_scope(old, revised)
        for wrong in ({"field": "population", "value": "answered", "original_anchor": "认可玩法", "explanation": "变更"},
                      {"field": "question_keys", "value": ["1"], "original_anchor": "原句中没有这一句", "explanation": "变更"}):
            with self.assertRaisesRegex(ValueError, "未知口径"):
                apply_supplement(item, request, {**answer, "scope_clarifications": [wrong]}, packet_fixture())



class QuantityAssertionShapeContracts(unittest.TestCase):
    def fixture(self, text="有几位玩家给了正面评价。"):
        body = "# 合成报告\n\n" + text
        raw = registration_fixture(body)
        item = raw["items"][0]
        item.update(kind="quantity", original_citations=[], required_source_refs=["q1/r2", "q1/r3", "q1/r4"],
                    required_checks=["source", "quantity"], quantity={"question_keys": ["1"],
                    "mode": "objective", "count_method": "nonempty", "population": "all", "group": None,
                    "reported_count": None, "reported_denominator": 3, "reported_percent": None, "scope_text": ""})
        return body, raw

    def validate(self, body, raw, delivered=None):
        return validate_registration(raw, body, [b["id"] for b in fragments(body)], packet_fixture(),
            delivered_refs=delivered if delivered is not None else ["q1/r2", "q1/r3", "q1/r4"])

    def test_denominator_only_cannot_fake_a_qualitative_assertion_even_when_gap_removed(self):
        for gaps in ([], [{"gap_id": "p", "kind": "scope_unclear", "detail": "正面口径未明说",
                          "fields": ["predicate"], "blocks": "quantity"}]):
            body, raw = self.fixture()
            raw["items"][0]["gaps"] = gaps
            with self.subTest(gaps=gaps), self.assertRaisesRegex(ValueError, "仅有上下文分母"):
                self.validate(body, raw)

    def test_qualitative_registration_hands_same_original_and_full_sources_to_B(self):
        from app.services.report_audit_packing import admit_item
        body, raw = self.fixture()
        item = raw["items"][0]
        item.update(kind="fact", quantity=None, required_checks=["source", "meaning"],
                    verification_notes=[{"field": "interpretation", "detail": "几位的程度和正面的解释交B"}])
        before = deepcopy(raw)
        accepted = self.validate(body, raw)["items"][0]
        with patch.object(config, "REPORT_AUDIT_CAPABILITIES", capabilities()):
            tasks, local = admit_item(accepted, body, packet_fixture(), "规则")
        self.assertEqual(raw, before)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["snapshot"]["original"], item["original"])
        self.assertEqual(tasks[0]["snapshot"]["target"], item["target"])
        self.assertEqual(set(tasks[0]["snapshot"]["allowed_source_refs"]), set(item["required_source_refs"]))
        self.assertFalse(any(row["kind"] == "quantity" for row in local))

    def test_qualitative_note_does_not_hide_actual_undelivered_sources(self):
        from app.services.report_audit_packing import admit_item
        body, raw = self.fixture()
        raw["items"][0].update(kind="fact", quantity=None, required_checks=["source", "meaning"],
            verification_notes=[{"field": "wording", "detail": "几位交B"}])
        accepted = self.validate(body, raw, delivered=["q1/r2"])["items"][0]
        self.assertTrue(any(gap["gap_id"] == "unread" for gap in accepted["gaps"]))
        with self.assertRaisesRegex(ValueError, "尚未完整"):
            admit_item(accepted, body, packet_fixture(), "规则")

    def test_real_count_percent_fixed_quantifier_and_legacy_shape_remain_available(self):
        from app.services.report_audit_packing import admit_item
        for text, update in [("有0人认可玩法。", {"reported_count": 0}),
                             ("认可比例为0%。", {"reported_percent": 0, "precision_digits": 0}),
                             ("多数玩家认可玩法。", {"scope_text": "多数"})]:
            body, raw = self.fixture(text)
            raw["items"][0]["quantity"].update(update)
            with self.subTest(text=text):
                accepted = self.validate(body, raw)["items"][0]
                tasks, local = admit_item(accepted, body, packet_fixture(), "规则")
                self.assertFalse(tasks)
                result = next(row["result"] for row in local if row["kind"] == "quantity")
                self.assertEqual(result["computed"]["denominator"], 3)
                self.assertEqual(bool(result["issues"]), "0" in text)
        body, raw = self.fixture()
        raw.pop("registration_contract")
        self.assertEqual(self.validate(body, raw)["items"][0]["quantity"], raw["items"][0]["quantity"])


class FrozenRegistrationMetadataContracts(unittest.TestCase):
    OWNER_IDS = [row["id"] for row in fragments(BODY)]
    BATCH_ID = fingerprint(OWNER_IDS)[:24]

    @classmethod
    def frozen_item(cls, owner_ids=None, *, pending_scope=False, local_id="C2"):
        owner_ids = cls.OWNER_IDS if owner_ids is None else owner_ids
        value = registration_fixture()
        value["items"] = [item for item in value["items"] if set(item["fragment_ids"]).intersection(owner_ids)]
        value["coverage"] = [row for row in value["coverage"] if row["fragment_id"] in owner_ids]
        raw = value["items"][0]
        former_id = raw["item_id"]
        raw["item_id"] = local_id
        for row in value["coverage"]:
            row["item_ids"] = [local_id if key == former_id else key for key in row["item_ids"]]
        item = validate_registration(value, BODY, owner_ids, packet_fixture(),
            delivered_refs=[unit["ref"] for unit in packet_fixture()["source_units"]])["items"][0]
        item.update(registration_batch_id=fingerprint(owner_ids)[:24],
                    frozen_at="2026-10-25T17:00:00+08:00", pending_scope=pending_scope)
        return item

    def test_frozen_metadata_matches_parent_exactly_without_mixing_same_local_ids(self):
        own = self.frozen_item()
        other = self.frozen_item(["F0001", "F0002"])
        prefix = self.frozen_item(["F0002"])
        unfinished = self.frozen_item(local_id="U")
        unfinished.update(frozen_at=None)
        no_parent = self.frozen_item()
        no_parent["registration_batch_id"] = None
        index = [other, unfinished, own, prefix, no_parent]
        before = deepcopy(index)
        payload = registration_payload(BODY, self.OWNER_IDS, packet_fixture(),
            registered_index=index, registration_batch_id=self.BATCH_ID)
        metadata = payload["readonly_frozen_registration"]
        self.assertIsInstance(metadata["notice"], str)
        self.assertTrue(metadata["notice"])
        self.assertEqual(set(metadata), {"notice", "items"})
        self.assertEqual(len(metadata["items"]), 1)
        row = metadata["items"][0]
        self.assertEqual(set(row), {"id", "item_id", "registration_batch_id", "protected_fields", "scope_completion_allowed", "reuse_reference"})
        self.assertEqual((row["id"], row["item_id"], row["registration_batch_id"]),
            (own["id"], own["item_id"], self.BATCH_ID))
        expected = {key: deepcopy(own.get(key)) for key in
            ("original", "target", "kind", "original_citations", "report_internal_links", "required_source_refs", "verification_notes", "comparison_targets", "quantity")}
        self.assertEqual(row["protected_fields"], expected)
        self.assertFalse(row["scope_completion_allowed"])
        self.assertEqual(len(payload["readonly_registered_index"]), len(index))
        self.assertEqual(index, before)

    def test_missing_parent_id_never_guesses_frozen_identity_from_local_id(self):
        own = self.frozen_item()
        no_parent = self.frozen_item()
        no_parent["registration_batch_id"] = None
        index = [own, no_parent]
        for options in ({}, {"registration_batch_id": None}):
            with self.subTest(options=options):
                payload = registration_payload(BODY, self.OWNER_IDS, packet_fixture(), registered_index=index, **options)
                self.assertEqual(payload["readonly_frozen_registration"]["items"], [])
                self.assertEqual(payload["readonly_registered_index"], [{key: deepcopy(item.get(key)) for key in
                    ("id", "item_id", "original", "fragment_ids", "target", "registration_batch_id", "importance", "business_role")} for item in index])

    def test_pending_scope_exports_only_current_locks_and_leaves_quantity_completion_open(self):
        pending = self.frozen_item(pending_scope=True)
        pending.update(quantity={"question_keys": [], "population": "all"}, context_complete=False,
            required_context_fragment_ids=["F0001"], scope_context_complete=False,
            scope_context_fragment_ids=["F0003"])
        complete = self.frozen_item(local_id="Q")
        complete.update(quantity={"question_keys": ["1"],
            "operation": "count", "reported_count": 3, "precision_digits": None})
        payload = registration_payload(BODY, self.OWNER_IDS, packet_fixture(),
            registered_index=[pending, complete], registration_batch_id=self.BATCH_ID)
        first, second = payload["readonly_frozen_registration"]["items"]
        self.assertTrue(first["scope_completion_allowed"])
        self.assertEqual(set(first["protected_fields"]), {"original", "target", "kind", "original_citations",
            "report_internal_links", "required_source_refs", "verification_notes", "comparison_targets"})
        self.assertFalse(second["scope_completion_allowed"])
        self.assertEqual(second["protected_fields"]["quantity"], complete["quantity"])
        self.assertNotIn("context_complete", first["protected_fields"])
        self.assertNotIn("required_context_fragment_ids", first["protected_fields"])
        self.assertNotIn("scope_context_complete", first["protected_fields"])
        self.assertNotIn("scope_context_fragment_ids", first["protected_fields"])

    def test_frozen_metadata_is_detached_and_never_exposes_b_or_ledger_fields(self):
        own = self.frozen_item()
        own.update(quantity={"question_keys": ["1"], "group": {"question_key": "2", "values": ["参与"]}},
            results=[{"verdict": "issue", "risk": "high", "reason": "PRIVATE_B_RESULT"}],
            tasks={"PRIVATE_B_TASK": {"snapshot_hash": "PRIVATE_B_SNAPSHOT"}},
            frozen_task_ids=["PRIVATE_B_TASK"], local_result={"verdict": "supported"},
            scope_result={"risk": "high"}, ledger={"cost": "PRIVATE_COST"}, state="completed")
        before = deepcopy(own)
        payload = registration_payload(BODY, self.OWNER_IDS, packet_fixture(),
            registered_index=[own], registration_batch_id=self.BATCH_ID)
        serialized = json.dumps(payload, ensure_ascii=False)
        for marker in ("PRIVATE_B_RESULT", "PRIVATE_B_TASK", "PRIVATE_B_SNAPSHOT", "PRIVATE_COST"):
            self.assertNotIn(marker, serialized)
        row = payload["readonly_frozen_registration"]["items"][0]
        protected = row["protected_fields"]
        protected["original_citations"][0]["source_refs"].append("payload-only")
        protected["required_source_refs"].append("payload-only")
        protected["quantity"]["group"]["values"].append("payload-only")
        self.assertEqual(own, before)
        self.assertEqual(payload["readonly_report"], BODY)
        own["report_internal_links"].append({"source_refs": ["original-only"]})
        self.assertEqual(protected["report_internal_links"], before["report_internal_links"])


    def test_explicit_parent_identity_must_match_exact_current_owner_scope(self):
        for wrong in ("unknown-parent", fingerprint(["F0002"])[:24], self.BATCH_ID + "extra"):
            with self.subTest(parent=wrong):
                with self.assertRaisesRegex(ValueError, "登记父项.*身份"):
                    registration_payload(BODY, self.OWNER_IDS, packet_fixture(),
                        registered_index=[], registration_batch_id=wrong)

    def test_frozen_metadata_rejects_stale_body_wrong_global_id_or_missing_local_id(self):
        stale = self.frozen_item()
        stale["body_hash"] = fingerprint(BODY + "\n\n旧版本正文")
        stale["id"] = fingerprint({"body": stale["body_hash"], "owner_ids": self.OWNER_IDS,
            "local_id": stale["item_id"]})[:24]
        wrong_global = self.frozen_item()
        wrong_global["id"] = "0" * 24
        missing_local = self.frozen_item()
        missing_local["item_id"] = None
        missing_local["id"] = fingerprint({"body": missing_local["body_hash"], "owner_ids": self.OWNER_IDS,
            "local_id": None})[:24]
        for bad in (stale, wrong_global, missing_local):
            with self.subTest(item_id=bad["id"]):
                before = deepcopy(bad)
                with self.assertRaisesRegex(ValueError, "冻结登记.*身份"):
                    registration_payload(BODY, self.OWNER_IDS, packet_fixture(),
                        registered_index=[bad], registration_batch_id=self.BATCH_ID)
                self.assertEqual(bad, before)


class FrozenRegistrationReuseContracts(unittest.TestCase):
    def setUp(self):
        self.owners = [row["id"] for row in fragments(BODY)]
        self.old = FrozenRegistrationMetadataContracts.frozen_item()
        self.old["verification_notes"] = [{"field": "wording", "detail": "紧接原答；卡顿延迟"}]
        self.old["result"] = {"verdict": "supported", "reason": "B私有判断"}

    def value(self):
        value = registration_fixture()
        value["items"][0] = frozen_registration_reference(self.old, BODY, self.owners)
        return value

    def validate(self, value, **options):
        return validate_registration(value, BODY, self.owners, packet_fixture(),
            delivered_refs=[unit["ref"] for unit in packet_fixture()["source_units"]],
            frozen_items=options.get("frozen_items", [self.old]))

    def test_reuse_preserves_exact_C_fields_without_B_or_execution_state(self):
        before = deepcopy(self.old)
        result = self.validate(self.value())["items"][0]
        for field in ("original", "target", "required_source_refs", "verification_notes", "importance"):
            self.assertEqual(result[field], self.old[field])
        self.assertNotIn("result", result)
        self.assertNotIn("frozen_at", result)
        self.assertNotIn("B私有判断", json.dumps(result, ensure_ascii=False))
        self.assertEqual(self.old, before)

    def test_reuse_is_stable_after_B_result_and_execution_changes(self):
        reference = frozen_registration_reference(self.old, BODY, self.owners)
        self.old.update(state="completed", completed_at="later", result={"verdict": "uncertain"})
        self.assertEqual(frozen_registration_reference(self.old, BODY, self.owners), reference)

    def test_stale_hash_or_injected_fields_are_not_silently_ignored(self):
        for update in ({"frozen_registration_hash": "stale"}, {"target": "替换目标"},
                       {"required_source_refs": ["q2/r2"]}, {"reuse_frozen_registration": "true"}):
            value = self.value(); value["items"][0].update(update)
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.validate(value)

    def test_reference_cannot_cross_parent_body_or_unfinished_scope(self):
        value = self.value()
        for update in ({"registration_batch_id": "other"}, {"body_hash": "other"},
                       {"pending_scope": True}, {"frozen_at": None}):
            old = deepcopy(self.old); old.update(update)
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.validate(value, frozen_items=[old])
        with self.assertRaises(ValueError):
            self.validate(value, frozen_items=[])

    def test_duplicate_reference_and_changed_frozen_notes_are_rejected(self):
        value = self.value(); value["items"].append(deepcopy(value["items"][0]))
        with self.assertRaises(ValueError): self.validate(value)
        value = self.value()
        self.old["verification_notes"][0]["detail"] = "后接原答；卡顿和延迟"
        with self.assertRaises(ValueError): self.validate(value)


class LiteralSourceDeliveryContracts(unittest.TestCase):
    @staticmethod
    def fixture():
        body = "# 卡牌案例\n\nUnstable Potion、Berserker、One Against Five 被提到过强。"
        packet = packet_fixture()
        texts = {"q1/r2": "Berserker is too strong.", "q1/r3": "Berserker is not too strong.",
                 "q1/r4": "Unstable Potion changes size.", "q2/r3": "One against Five is hard to eliminate.",
                 "q2/r4": "SuperBerserker is another name."}
        for unit in packet["source_units"]:
            unit["original"] = texts.get(unit["ref"], "其他回答。")
        item = registration_fixture(body)["items"][0]
        item.update(item_id="L1", original_citations=[], required_source_refs=[], importance="supplementary",
            context_complete=False, gaps=[{"gap_id": "G1", "kind": "core_source_unclear", "detail": "没有找到这些卡牌的原答"}],
            body_hash=fingerprint(body), registration_batch_id=fingerprint(["F0002"])[:24])
        item["id"] = fingerprint({"body": item["body_hash"], "owner_ids": ["F0002"], "local_id": "L1"})[:24]
        return body, packet, item

    def test_all_literal_hits_deliver_complete_opposing_answers_without_judgment(self):
        body, packet, item = self.fixture()
        before = deepcopy((packet, item))
        payload = registration_payload(body, ["F0002"], packet, registered_index=[item], registration_batch_id=item["registration_batch_id"])
        info = payload["literal_source_candidates"]
        self.assertEqual(info["additional_source_refs"], ["q1/r2", "q1/r3", "q1/r4", "q2/r3"])
        supplied = {u["ref"]: u for u in payload["source_units"]}
        for unit in packet["source_units"]:
            if unit["ref"] in info["additional_source_refs"]:
                self.assertEqual(supplied[unit["ref"]], unit)
        self.assertNotIn("q2/r4", supplied)
        self.assertIn("不代表支持", info["notice"])
        self.assertEqual((packet, item), before)

    def test_frozen_foreign_stale_or_no_gap_items_never_expand_delivery(self):
        for update in ({"frozen_at": "fixed", "pending_scope": True}, {"body_hash": "stale"},
                       {"registration_batch_id": "other"}, {"gaps": []}, {"original": "正文中没有的 Berserker"}):
            with self.subTest(update=update):
                body, packet, item = self.fixture()
                batch = item["registration_batch_id"]
                item.update(update)
                payload = registration_payload(body, ["F0002"], packet, registered_index=[item], registration_batch_id=batch)
                self.assertNotIn("literal_source_candidates", payload)
                self.assertFalse(any(u.get("player") for u in payload["source_units"]))

    def test_new_names_in_target_or_gap_and_B_results_never_become_search_queries(self):
        body, packet, item = self.fixture()
        body = body.replace("Unstable Potion、Berserker、One Against Five", "这些卡牌")
        item.update(original=fragments(body)[1]["text"], body_hash=fingerprint(body),
                    target="Berserker", result={"reason": "B私有结论 Unstable Potion"})
        item["gaps"][0]["detail"] = "One Against Five"
        payload = registration_payload(body, ["F0002"], packet, registered_index=[item], registration_batch_id=item["registration_batch_id"])
        self.assertNotIn("literal_source_candidates", payload)
        self.assertNotIn("B私有结论", json.dumps(payload, ensure_ascii=False))

    def test_already_delivered_hits_do_not_duplicate_or_change_payload(self):
        body, packet, item = self.fixture()
        payload = registration_payload(body, ["F0002"], packet, registered_index=[item], registration_batch_id=item["registration_batch_id"],
            requested={"question_keys": ["1", "2"]})
        self.assertNotIn("literal_source_candidates", payload)
        self.assertEqual(len(payload["source_units"]), len({u["ref"] for u in payload["source_units"]}))


class WriterProtection(unittest.IsolatedAsyncioTestCase):
    async def test_target_writer_exactly_reuses_original_request_and_parameters(self):
        captured = []
        async def collect(request, **options):
            captured.append((deepcopy(request), options))
            return BODY, config.LLM_POSTWRITE_MODEL
        prompts = {"writer": "原有用户权威写作要求"}
        frozen = frozen_fixture()
        result = await write_target_body(frozen, prompts=prompts, instruction="原始补充", collect=collect)
        self.assertEqual(result["draft"], BODY)
        self.assertEqual(captured[0][0], messages(prompts["writer"], {**frozen["postwrite_packet"], "instruction": "原始补充"}, ""))
        options = captured[0][1]
        self.assertEqual(options["models"], [config.LLM_POSTWRITE_MODEL])
        self.assertEqual(options["max_tokens"], config.POSTWRITE_WRITER_OUTPUT_TOKENS)
        self.assertEqual(options["max_http_attempts"], 1)
        self.assertNotIn("登记", captured[0][0][0]["content"])

    async def test_empty_writer_does_not_become_formal_body(self):
        async def collect(*args, **kwargs):
            return " ", config.LLM_POSTWRITE_MODEL
        result = await write_target_body(frozen_fixture(), prompts={"writer": "保持原样"}, collect=collect)
        self.assertEqual(result["draft"], "")
        self.assertIn("stop_reason", result)

    async def test_truncated_writer_is_not_saved_as_complete_body(self):
        async def collect(*args, **options):
            event = options["on_attempt_event"]
            await event({"status": "started", "call_id": "truncated-A"})
            await event({"status": "completed", "call_id": "truncated-A", "finish_reason": "max_tokens"})
            return "# 半份报告\n\n未完整", config.LLM_POSTWRITE_MODEL
        result = await write_target_body(frozen_fixture(), prompts={"writer": "保持原样"}, collect=collect)
        self.assertEqual(result["draft"], "")
        self.assertIn("stop_reason", result)
