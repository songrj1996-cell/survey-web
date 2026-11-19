"""Short references must preserve per-item acceptance and frozen evidence."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import unittest
import uuid
from unittest.mock import patch

from scripts.run_report_audit_offline_tests import ensure_offline_environment
ensure_offline_environment()
from app.services import report_audit_registration as registration, report_audit_packing as packing
from app.services import report_audit_jobs as jobs
from app.services.report_postwrite_inputs import validate_frozen, target_rule_descriptor, target_protocol_options, fingerprint
from app.storage.report_audit_jobs import JobStore
from tests import test_report_audit_m1_b3 as b3, test_report_audit_m1_b5 as b5, test_report_audit_m1_b6 as b6


VERSION='target-rules-v1.3.6'
PARTS=('R002认为玩法清楚。','R003认为反馈直观。')
BODY=''.join(PARTS)


def fixture(version=VERSION):
    frozen=b3.frozen(version)
    packet=validate_frozen(frozen)
    options=target_protocol_options('postwrite-target-v1.3',target_rule_descriptor(frozen['target_protocol_contract']))
    raw=b6.receipt(BODY,segments=[(p,{}) for p in PARTS])
    owners=[b['id'] for b in registration.fragments(BODY)]
    payload=registration.registration_payload(BODY,owners,packet,previous=raw,
        body_manifest=registration.registration_manifest(BODY,protocol_contract=options['protocol_contract']),**options)
    return frozen,packet,options,raw,payload


def compact(raw,payload,*,changes=None,locals=None):
    value={k:deepcopy(v) for k,v in raw.items() if k!='items'}
    value['registration_contract']=registration.REGISTRATION_CONTRACT
    value['registration_template_hash']=payload['registration_reuse_template']['hash']
    value['items']=[{'item_id':row['item_id'],'reuse_previous_registration':True,
        **({'changes':deepcopy(changes)} if changes is not None else {})}
        for row in raw['items'] if locals is None or row['item_id'] in locals]
    return value


def legacy_wire_hashes():
    result={}
    for version in ('v1.2','target-rules-v1.3.1'):
        if version=='v1.2':
            frozen=b3.frozen_fixture();options={}
        else:
            frozen=b3.frozen(version)
            options=target_protocol_options('postwrite-target-v1.3',target_rule_descriptor(frozen['target_protocol_contract']))
        packet=validate_frozen(frozen);raw=b3.receipt(BODY)
        payload=registration.registration_payload(BODY,[b['id'] for b in registration.fragments(BODY)],packet,previous=raw,**options)
        messages=packing.request_messages('synthetic C policy',payload,registration.REGISTRATION_FORMAT)
        result[version]=fingerprint(messages)
    return result


def replay_saved_sonnet(source, output):
    """Revalidate the saved C3 wire verbatim; never invoke a model or rewrite it."""
    source=Path(source).resolve();output=Path(output)
    if '.verification' not in source.parts or 'data' in source.parts:
        raise ValueError('replay accepts saved verification artifacts only')
    files=('frozen.json','final-job.json','call-03-registration/request.json','call-03-registration/response.txt')
    hashes={p:hashlib.sha256((source/p).read_bytes()).hexdigest() for p in files}
    saved=json.loads((source/'final-job.json').read_text('utf-8'))
    request=json.loads((source/'call-03-registration/request.json').read_text('utf-8'))
    payload=registration.decode_registration_context(packing.registration_request_payload(request['messages'],saved['routes']['registration']))
    wire=jobs.parse_json((source/'call-03-registration/response.txt').read_text('utf-8'))
    accepted=deepcopy(list(saved['items'].values()));before=deepcopy(accepted)
    options=target_protocol_options(saved['protocol'],saved['protocol_contract'])
    result=registration.validate_registration_items(wire,saved['body'],payload['owner_fragment_ids'],
        validate_frozen(json.loads((source/'frozen.json').read_text('utf-8'))),
        delivered_refs=[u['ref'] for u in registration.decode_registration_sources(payload)],
        accepted_items=accepted,correction_targets=payload['correction_targets'],accepted_coverage=saved['coverage'],
        body_manifest=payload['fixed_body_manifest'],previous_registration=payload['previous_registration'],
        reuse_template=payload['registration_reuse_template'],**options)
    c3=next(r for r in result['rejected_items'] if r.get('item_id')=='C3') if any(r.get('item_id')=='C3' for r in result['rejected_items']) else None
    value={'source':str(source),'source_sha256':hashes,'real_model_calls':0,'original_wire_unmodified':True,
        'source_unchanged':all(hashlib.sha256((source/p).read_bytes()).hexdigest()==h for p,h in hashes.items()),
        'accepted_rows_unchanged':accepted==before,
        'newly_accepted_ids':[r['item_id'] for r in result['items']],
        'readonly_rejected_ids':[r['candidate'].get('item_id') for r in result['readonly_rejections']],
        'item_errors':result['item_errors'],'expanded_C3_draft':c3,
        'remaining_errors_are_not_smoke_pass':True}
    output.mkdir(parents=True,exist_ok=False)
    (output/'result.json').write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
    return value


class ReuseContractTests(unittest.TestCase):
    def decode(self,value,payload,packet,options):
        return registration.decode_registration_reuse(value,BODY,payload['owner_fragment_ids'],packet,
            previous=payload['previous_registration'],template=payload['registration_reuse_template'],**options)

    def test_four_v136_classification_arrays_can_be_explicitly_replaced(self):
        _,packet,options,raw,payload=fixture()
        for field in ('numeric_mentions','quantifier_mentions','identity_mentions','ranking_mentions'):
            replacement=deepcopy(raw['items'][0].get(field,[]))
            value=compact(raw,payload,changes={field:replacement},locals={'C1'})
            with self.subTest(field=field):
                try:decoded=self.decode(value,payload,packet,options)
                except ValueError as exc:self.fail(str(exc))
                self.assertEqual(decoded['items'][0][field],replacement)
                self.assertNotIn('reuse_previous_registration',decoded['items'][0])

    def test_full_and_short_rows_have_identical_per_item_results_and_one_template_check(self):
        _,packet,options,raw,payload=fixture()
        kwargs={'delivered_refs':[u['ref'] for u in registration.registration_sources(packet)],
            'body_manifest':registration.registration_manifest(BODY,protocol_contract=options['protocol_contract']),
            'previous_registration':raw,'reuse_template':payload['registration_reuse_template'],**options}
        full=registration.validate_registration_items(raw,BODY,payload['owner_fragment_ids'],packet,**kwargs)
        with patch.object(registration,'registration_template_hash',wraps=registration.registration_template_hash) as hashed:
            reused=registration.validate_registration_items(compact(raw,payload),BODY,payload['owner_fragment_ids'],packet,**kwargs)
        self.assertEqual(reused,full)
        self.assertEqual(hashed.call_count,1,'共享正文/材料模板不能按条目重复计算')

    def test_frozen_item_cannot_be_replaced_even_by_a_valid_complete_row(self):
        _,packet,options,raw,payload=fixture()
        kwargs={'delivered_refs':[u['ref'] for u in registration.registration_sources(packet)],**options}
        valid=registration.validate_registration_items(raw,BODY,payload['owner_fragment_ids'],packet,**kwargs)
        self.assertEqual(len(valid['items']),2)
        frozen=deepcopy(valid['items'][0]);frozen['frozen_at']='synthetic-fixed'
        changed=deepcopy(raw);changed['items']=[changed['items'][0]];changed['items'][0]['target']='未经批准改写已接收的判断'
        result=registration.validate_registration_items(changed,BODY,payload['owner_fragment_ids'],packet,accepted_items=[frozen],**kwargs)
        self.assertEqual(result['items'],[])
        self.assertTrue(result['readonly_rejections'])
        self.assertEqual(frozen['target'],raw['items'][0]['target'])

    def test_patch_array_availability_follows_each_frozen_contract(self):
        for version,allowed in [('target-rules-v1.3.3',{'numeric_mentions','quantifier_mentions'}),
                ('target-rules-v1.3.4',{'numeric_mentions','quantifier_mentions','identity_mentions'}),
                ('target-rules-v1.3.5',{'numeric_mentions','quantifier_mentions','identity_mentions','ranking_mentions'})]:
            _,packet,options,raw,payload=fixture(version)
            for field in ('numeric_mentions','quantifier_mentions','identity_mentions','ranking_mentions'):
                wire=compact(raw,payload,changes={field:[]},locals={'C2'})
                with self.subTest(version=version,field=field):
                    if field in allowed:
                        try:decoded=self.decode(wire,payload,packet,options)
                        except ValueError as exc:self.fail(str(exc))
                        self.assertEqual(decoded['items'][0][field],[])
                    else:
                        with self.assertRaises(ValueError):self.decode(wire,payload,packet,options)

    def test_new_arrays_are_not_opened_in_legacy_or_unpublished_rule_versions(self):
        for version in ('v1.2','target-rules-v1.3.1','target-rules-v1.3.2'):
            if version=='v1.2':
                packet=validate_frozen(b3.frozen_fixture());options={};raw=b3.receipt(BODY)
                payload=registration.registration_payload(BODY,['F0001'],packet,previous=raw)
            else:_,packet,options,raw,payload=fixture(version)
            for field in ('numeric_mentions','identity_mentions','ranking_mentions'):
                with self.subTest(version=version,field=field),self.assertRaises(ValueError):
                    self.decode(compact(raw,payload,changes={field:[]}),payload,packet,options)

    def test_hash_body_packet_owner_and_contract_binding_remain_required(self):
        _,packet,options,raw,payload=fixture()
        for case in ('hash','body','packet','owner','contract','runtime_state','unknown_id','duplicate_baseline'):
            p=deepcopy(payload);data=deepcopy(packet);opts=deepcopy(options);value=compact(raw,p,locals={'C2'});body=BODY
            if case=='hash':value['registration_template_hash']='0'*64
            elif case=='body':body+='额外正文'
            elif case=='packet':data['source_units'][0]['original']='不同材料'
            elif case=='owner':p['owner_fragment_ids']=['F9999']
            elif case=='contract':opts=target_protocol_options('postwrite-target-v1.3',target_rule_descriptor(b3.frozen('target-rules-v1.3.2')['target_protocol_contract']))
            elif case=='runtime_state':value['items'][0]['changes']={'state':'completed'}
            elif case=='unknown_id':value['items'][0]['item_id']='unknown'
            else:p['previous_registration']['items'].append(deepcopy(raw['items'][0]))
            with self.subTest(case=case),self.assertRaises(ValueError):
                registration.decode_registration_reuse(value,body,p['owner_fragment_ids'],data,
                    previous=p['previous_registration'],template=p['registration_reuse_template'],**opts)

    def test_item_notice_excludes_accepted_rows_and_lists_versioned_patch_fields(self):
        _,_,_,_,payload=fixture()
        message=packing.request_messages('C',payload,registration.REGISTRATION_FORMAT)[0]['content']
        self.assertIn('已接收条目不重报',message)
        self.assertIn('identity_mentions',message)
        self.assertIn('ranking_mentions',message)
        _,_,_,_,old=fixture('target-rules-v1.3.1')
        legacy=packing.request_messages('C',old,registration.REGISTRATION_FORMAT)[0]['content']
        self.assertTrue(legacy.endswith(registration.REGISTRATION_REUSE_NOTICE))


class ReuseCoordinatorTests(unittest.IsolatedAsyncioTestCase):
    setUp=b3.ItemAcceptanceTests.setUp

    def create(self):
        frozen,_,_,raw,_=fixture()
        job=jobs.create_job({'report_md':BODY,'input_snapshot':frozen,'version':1},history_id='synthetic-reuse-items',
            login=None,prompts={'registration':'C','supplement':'A','verifier':'B'},writer_state={'draft':BODY,'calls':[]},store=self.store)
        return job,jobs.claim_job(job['id'],store=self.store),next(iter(job['registrations'])),raw

    async def step(self,job,token,parent,response):
        async def collect(messages,**options):
            self.assertEqual(options['max_http_attempts'],1)
            self.sent.append(deepcopy(messages))
            payload=packing.registration_request_payload(messages,job['routes']['registration'])
            result=response(payload) if callable(response) else response
            event=options['on_attempt_event'];call_id=uuid.uuid4().hex
            await event({'status':'started','call_id':call_id,'protocol':'messages'})
            await event({'status':'completed','call_id':call_id,'protocol':'messages','finish_reason':'end_turn',
                'usage_complete':True,'usage':{'input_tokens':3,'output_tokens':2,'total_tokens':5}})
            return json.dumps(result,ensure_ascii=False),options['models'][0]
        await jobs._registration_step(job['id'],token,parent,store=self.store,collect=collect,get_key=lambda _: 'synthetic')
        return self.store.read(job['id'])

    async def initial(self):
        job,token,parent,raw=self.create();bad=deepcopy(raw);bad['items'][1].pop('target')
        first=await self.step(job,token,parent,bad)
        self.assertEqual(len(first['items']),1)
        return job,token,parent,raw,first

    async def test_pending_short_reference_is_expanded_before_sibling_overlap_check(self):
        job,token,parent,raw,first=await self.initial();kept=deepcopy(first['items']);tasks=deepcopy(first['tasks'])
        def reply(payload):return compact(payload['previous_registration'],payload,locals={'C2'},changes={'target':PARTS[1]})
        final=await self.step(job,token,parent,reply)
        self.assertEqual(len(final['items']),2,str(final['registrations'][parent].get('previous')))
        self.assertTrue(jobs.job_view(final)['registration_complete'])
        self.assertTrue(all(final['items'][k]==v for k,v in kept.items()))
        self.assertTrue(all(final['tasks'][k]==v for k,v in tasks.items()))
        self.assertEqual(len(final['ledger']),2)

    async def test_bad_short_hash_does_not_discard_a_good_full_sibling(self):
        job,token,parent,raw=self.create()
        first_raw=deepcopy(raw)
        for row in first_raw['items']:row.pop('target')
        first=await self.step(job,token,parent,first_raw);self.assertEqual(first['items'],{})
        def reply(payload):
            wire=compact(payload['previous_registration'],payload,locals={'C2'},changes={'target':PARTS[1]})
            wire['registration_template_hash']='bad';wire['items'].insert(0,deepcopy(raw['items'][0]));return wire
        final=await self.step(job,token,parent,reply)
        self.assertEqual({i['item_id'] for i in final['items'].values()},{'C1'})
        errors=final['registrations'][parent]['previous']['platform_feedback']
        self.assertTrue(any('哈希' in x['reason'] for x in errors))

    async def test_invalid_reuse_changes_are_local_and_frozen_rows_stay_protected(self):
        job,token,parent,raw,first=await self.initial();kept=deepcopy(first['items']);tasks=deepcopy(first['tasks'])
        def reply(payload):
            wire=compact(payload['previous_registration'],payload,locals={'C2'},changes={'target':PARTS[1]})
            wire['items'].insert(0,{'item_id':'C1','reuse_previous_registration':True,'changes':{'target':'偷偷改写'}})
            return wire
        final=await self.step(job,token,parent,reply)
        self.assertEqual(len(final['items']),2)
        self.assertTrue(all(final['items'][k]==v for k,v in kept.items()))
        self.assertTrue(all(final['tasks'][k]==v for k,v in tasks.items()))
        self.assertTrue(final['calls'][-1]['readonly_rejections'])

    async def test_changed_classification_is_revalidated_and_retry_baseline_stays_full(self):
        job,token,parent,raw,first=await self.initial()
        def bad(payload):return compact(payload['previous_registration'],payload,locals={'C2'},changes={'target':PARTS[1],'identity_mentions':[{'text':'R999'}]})
        second=await self.step(job,token,parent,bad)
        self.assertEqual(len(second['items']),1)
        baseline=second['registrations'][parent]['previous']['items']
        self.assertEqual(len(baseline),1)
        self.assertIn('original',baseline[0]);self.assertNotIn('reuse_previous_registration',baseline[0])
        # Reopen the durable store, keeping the same fixed-position counters.
        before={k:deepcopy(v) for k,v in second['registration_item_budgets'].items()}
        self.store=JobStore(self.store.root)
        def good(payload):return compact(payload['previous_registration'],payload,locals={'C2'},changes={
            'identity_mentions':deepcopy(raw['items'][1]['identity_mentions'])})
        final=await self.step(job,token,parent,good)
        self.assertEqual(len(final['items']),2)
        for key,value in before.items():
            self.assertTrue(set(value['attempt_ids'])<=set(final['registration_item_budgets'][key]['attempt_ids']))
        self.assertEqual(len(final['ledger']),3)

    async def test_new_classification_arrays_pass_through_full_native_validation(self):
        job,token,parent,raw,first=await self.initial()
        changes={f:deepcopy(raw['items'][1][f]) for f in ('numeric_mentions','quantifier_mentions','identity_mentions','ranking_mentions')}
        changes['target']=PARTS[1]
        def reply(payload):return compact(payload['previous_registration'],payload,locals={'C2'},changes=changes)
        final=await self.step(job,token,parent,reply)
        self.assertEqual(len(final['items']),2)
        self.assertTrue(jobs.job_view(final)['registration_complete'])

    async def test_completed_B_result_and_real_delivery_proof_are_not_repeated(self):
        job,token,parent,raw,first=await self.initial()
        batch=packing.pack_tasks(list(first['tasks'].values()),first['prompts']['verifier'],first['routes']['meaning'])[0][0]
        async def verifier(messages,**options):
            event=options['on_attempt_event'];identifier=uuid.uuid4().hex
            await event({'status':'started','call_id':identifier,'protocol':'messages'})
            await event({'status':'completed','call_id':identifier,'protocol':'messages','finish_reason':'end_turn',
                'usage_complete':True,'usage':{'input_tokens':3,'output_tokens':2,'total_tokens':5}})
            values=[b5.response(first['tasks'][k]['snapshot'],first['tasks'][k]['snapshot_hash']) for k in batch['task_ids']]
            return json.dumps({'results':values},ensure_ascii=False),options['models'][0]
        await jobs._b_step(job['id'],token,batch,store=self.store,collect=verifier,get_key=lambda _: 'synthetic')
        completed=self.store.read(job['id']);tasks=deepcopy(completed['tasks']);old=deepcopy(completed['items'])
        self.assertTrue(all(t['state']=='completed' for t in tasks.values()))
        proofs={k:deepcopy(jobs._accepted_item_delivery(completed,v)) for k,v in old.items()}
        def reply(payload):return compact(payload['previous_registration'],payload,locals={'C2'},changes={'target':PARTS[1]})
        final=await self.step(job,token,parent,reply)
        self.assertEqual(len(final['items']),2)
        self.assertTrue(all(final['tasks'][k]==v for k,v in tasks.items()))
        self.assertTrue(all(final['items'][k]==v for k,v in old.items()))
        self.assertEqual({k:jobs._accepted_item_delivery(final,final['items'][k]) for k in old},proofs)
        self.assertEqual(len(final['ledger']),3)


if __name__=='__main__':unittest.main()
