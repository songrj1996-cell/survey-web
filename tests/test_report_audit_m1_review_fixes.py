"""Claude M1 receipt T1-T3: isolate malformed rows and protect real paths."""
from copy import deepcopy
import json
import multiprocessing
import unittest
import uuid

from app.services import report_audit_jobs as jobs, report_audit_registration as registration
from app.services.report_postwrite_inputs import fingerprint, target_rule_contract, target_rule_descriptor, validate_frozen
from tests import test_report_audit_m1_b3 as b3, test_report_audit_m1_b4 as b4, test_report_audit_m1_b6 as b6


VERSIONS=('target-rules-v1.3.3','target-rules-v1.3.4','target-rules-v1.3.5')


def frozen(version=VERSIONS[-1]):
    value=b6.frozen();contract=target_rule_contract(version)
    value.update(target_protocol_contract=contract,target_protocol_contract_hash=fingerprint(contract))
    return value


def options(version=VERSIONS[-1]):
    return {'target_protocol':'postwrite-target-v1.3','protocol_contract':target_rule_descriptor(frozen(version)['target_protocol_contract'])}


def checked(body,raw,version=VERSIONS[-1]):
    packet=validate_frozen(frozen(version));opts=options(version)
    return registration.validate_registration_items(raw,body,[b['id'] for b in registration.fragments(body)],packet,
        delivered_refs=[u['ref'] for u in registration.registration_sources(packet)],
        body_manifest=registration.registration_manifest(body,protocol_contract=opts['protocol_contract']),**opts)


def receipt(body):
    raw=b6.receipt(body)
    for row in raw['items']:
        if '多数' not in row['original']:continue
        at=body.index('多数',row['original_span']['start'])
        row.update(kind='quantity',quantity={'question_keys':['1'],'mode':'subjective','population':'all',
            'predicate':'认可玩法','reported_count':None,'reported_percent':None,'reported_denominator':None,
            'scope_text':'多数','comparison_targets':[],'precision_digits':0})
        row['required_source_refs']=sorted(u['ref'] for u in frozen()['postwrite_packet']['source_units'] if u['question_key']=='1')
        row['quantifier_mentions']=[{'mention_id':'scope-'+str(at),'span':{'start':at,'end':at+2,'offset_unit':'unicode_codepoints'},
            'text':'多数','kind':'scope','quantity_item_id':row['item_id'],'category_label':'A','population_id':'all'}]
    return raw


def omitted(body,*,include_good=True):
    raw=receipt(body)
    raw['items']=[r for r in raw['items'] if '多数' not in r['original']] if include_good else []
    for row in raw['coverage']:
        if row['fragment_id']=='F0002':row.update(disposition='no_claim',item_ids=[],reason='本轮未登记该段，平台仍须发现字面缺口')
    if not include_good:raw['coverage']=[r for r in raw['coverage'] if r['fragment_id']=='F0002']
    return raw


class ReviewFixTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):b3.ItemAcceptanceTests.setUp(self)

    def create(self,body,*,version=VERSIONS[-1],claim=True):
        job=jobs.create_job({'report_md':body,'input_snapshot':frozen(version),'version':1},history_id='synthetic-m1-review',login=None,
            prompts={'registration':'C','supplement':'A','verifier':'B'},writer_state={'draft':body,'calls':[]},store=self.store)
        return job,jobs.claim_job(job['id'],store=self.store) if claim else None,next(iter(job['registrations']))

    async def step(self,*args):
        try:return await b3.ItemAcceptanceTests.step(self,*args)
        except AttributeError as exc:self.fail('分类位置类型错误不得使登记步骤崩溃：'+str(exc))

    def validate(self,*args):
        try:return checked(*args)
        except AttributeError as exc:self.fail('分类位置类型错误应成为单条缺口：'+str(exc))

    def test_T1_numeric_invalid_span_types_reject_only_the_bad_item_in_all_D1_versions(self):
        body='# 报告\n\n数值23。\n\n独立观点甲。'
        for version in VERSIONS:
            for value in ('bad span',None,[],7,True):
                with self.subTest(version=version,value=value):
                    raw=receipt(body);raw['items'][0]['numeric_mentions'][0]['span']=value
                    output=self.validate(body,raw,version)
                    self.assertEqual([r['original'] for r in output['items']],['独立观点甲。'])
                    self.assertTrue(output['item_errors'])
                    self.assertIn('位置',output['item_errors'][0]['reason'])

    def test_T1_quantifier_invalid_span_types_reject_only_the_bad_item_in_all_D1_versions(self):
        body='# 报告\n\n多数认可玩法。\n\n独立观点甲。'
        for version in VERSIONS:
            for value in ('bad span',None,[],7,True):
                with self.subTest(version=version,value=value):
                    raw=receipt(body);raw['items'][0]['quantifier_mentions'][0]['span']=value
                    output=self.validate(body,raw,version)
                    self.assertEqual([r['original'] for r in output['items']],['独立观点甲。'])
                    self.assertTrue(output['item_errors'])

    def test_T1_no_claim_numeric_and_quantifier_bad_spans_do_not_lose_good_items(self):
        for word,field in (('23','numeric_mentions'),('多数','quantifier_mentions')):
            body='# '+word+'结构标题\n\n独立观点甲。'
            for value in ('bad span',None,[],7):
                with self.subTest(field=field,value=value):
                    raw=receipt(body);at=body.index(word)
                    row=b4.numeric(body,word,at=at,category='other',role='structure') if word=='23' else {
                        'mention_id':'heading-quantifier','text':word,'kind':'scope','quantity_item_id':None,
                        'category_label':'A','population_id':'all'}
                    row['span']=value;raw['coverage'][0][field]=[row]
                    output=self.validate(body,raw)
                    self.assertEqual([r['original'] for r in output['items']],['独立观点甲。'])
                    self.assertTrue(output['item_errors'])
                    self.assertTrue(all(e['block_id']=='F0001' for e in output['item_errors']))

    async def test_T1_received_bad_numeric_response_preserves_good_delivery_and_targeted_retry(self):
        body='# 报告\n\n数值23。\n\n独立观点甲。';raw=receipt(body)
        raw['items'][0]['numeric_mentions'][0]['span']='bad span'
        job,token,parent=self.create(body);first=await self.step(job,token,parent,raw)
        self.assertEqual([r['original'] for r in first['items'].values()],['独立观点甲。'])
        self.assertNotEqual(first['registrations'][parent]['state'],'running')
        self.assertFalse(jobs.job_view(first)['registration_complete'])
        saved=deepcopy(first['items']);proof={k:jobs._accepted_item_delivery(first,i) for k,i in first['items'].items()}
        self.assertTrue(all(p is not None for p in proof.values()))
        correction=receipt(body);correction['items']=correction['items'][:1];correction['coverage']=[correction['coverage'][1]]
        corrected=await self.step(job,token,parent,correction)
        self.assertEqual(len(corrected['items']),2)
        self.assertTrue(jobs.job_view(corrected)['registration_complete'])
        self.assertTrue(all(corrected['items'][k]==item for k,item in saved.items()))
        self.assertEqual({k:jobs._accepted_item_delivery(corrected,corrected['items'][k]) for k in saved},proof)
        self.assertEqual(len(corrected['ledger']),2)

    async def test_T1_three_malformed_quantifier_receipts_keep_siblings_and_cannot_dispatch_a_fourth(self):
        body='# 报告\n\n多数认可玩法。\n\n独立观点甲。';raw=receipt(body)
        raw['items'][0]['quantifier_mentions'][0]['span']='bad span'
        job,token,parent=self.create(body);first=await self.step(job,token,parent,raw)
        self.assertEqual(len(first['items']),1);saved=deepcopy(first['items'])
        for number in (2,3):
            retry=deepcopy(raw);retry['items']=retry['items'][:1];retry['items'][0]['item_id']='bad-'+str(number)
            retry['coverage']=[retry['coverage'][1]];retry['coverage'][0]['item_ids']=[retry['items'][0]['item_id']]
            current=await self.step(job,token,parent,retry)
        quant=[r for r in current['registration_item_budgets'].values() if r['registration_type']=='quantifier']
        self.assertEqual(len(quant),1);self.assertEqual(quant[0]['total_attempts'],3)
        self.assertEqual(current['items'],saved)
        final=await self.step(job,token,parent,retry)
        self.assertEqual(len(final['ledger']),3);self.assertEqual(len(final['calls']),3)
        self.assertNotEqual(final['registrations'][parent]['state'],'running')
        self.assertFalse(jobs.job_view(final)['registration_complete'])

    async def test_T1_coordinator_runs_good_B_work_despite_a_malformed_C_sibling(self):
        body='# 报告\n\n数值23。\n\n独立观点甲。';raw=receipt(body);raw['items'][0]['numeric_mentions'][0]['span']='bad span'
        job,_,parent=self.create(body,claim=False);c_calls=0;b_calls=0
        async def collect(messages,**kwargs):
            nonlocal c_calls,b_calls
            call=uuid.uuid4().hex;event=kwargs['on_attempt_event']
            await event({'status':'started','call_id':call,'protocol':'messages'})
            await event({'status':'completed','call_id':call,'protocol':'messages','finish_reason':'end_turn','usage_complete':True,
                'usage':{'input_tokens':3,'output_tokens':2,'total_tokens':5}})
            content=messages[1]['content'];payload=json.loads(''.join(p['text'] for p in content) if isinstance(content,list) else content)
            if 'tasks' in payload:
                b_calls+=1;value={'results':[b6.B_result({'snapshot':t,'snapshot_hash':t['task_snapshot_hash']}) for t in payload['tasks']]}
            else:
                c_calls+=1;value=deepcopy(raw)
                if c_calls>1:value['items']=value['items'][:1];value['coverage']=[value['coverage'][1]]
            return json.dumps(value,ensure_ascii=False),kwargs['models'][0]
        try:await jobs.run_job(job['id'],store=self.store,collect=collect,get_key=lambda _:'synthetic')
        except AttributeError as exc:self.fail('实际协调器不应因一个错误span丢掉全部条目：'+str(exc))
        current=self.store.read(job['id']);view=jobs.job_view(current)
        self.assertEqual(len(current['items']),1)
        self.assertEqual(view['items'][0]['results'][0]['verdict'],'supported')
        self.assertFalse(view['registration_complete']);self.assertEqual(b_calls,1)
        self.assertGreaterEqual(c_calls,1);self.assertLessEqual(c_calls,3)
        self.assertEqual(len(current['ledger']),c_calls+b_calls)
        self.assertNotEqual(current['registrations'][parent]['state'],'running')

    def test_T1_regression_valid_and_invalid_coordinate_objects_keep_the_original_rules(self):
        for text,field in (('数值23。','numeric_mentions'),('多数认可玩法。','quantifier_mentions')):
            body='# 报告\n\n'+text+'\n\n独立观点甲。';raw=receipt(body)
            self.assertEqual(len(self.validate(body,raw)['items']),2)
            for span in ({},{'start':False,'end':12,'offset_unit':'unicode_codepoints'},
                         {'start':0,'end':1,'offset_unit':'utf16'}):
                with self.subTest(field=field,span=span):
                    bad=deepcopy(raw);bad['items'][0][field][0]['span']=span
                    output=self.validate(body,bad)
                    self.assertEqual([r['original'] for r in output['items']],['独立观点甲。'])

    async def test_T2_wholly_omitted_quantifier_has_its_own_gap_and_received_attempt(self):
        body='# 报告\n\n多数认可玩法。\n\n独立观点甲。';job,token,parent=self.create(body)
        current=await self.step(job,token,parent,omitted(body))
        self.assertEqual(len(current['items']),1)
        rows=[r for r in current['registration_item_budgets'].values() if r['registration_type']=='quantifier']
        self.assertEqual(len(rows),1);row=rows[0]
        expected=fingerprint({'body_hash':fingerprint(body),'start':body.index('多数'),'end':body.index('多数')+2,
            'registration_type':'quantifier','block_id':'F0002'})
        self.assertEqual(row['key'],expected);self.assertEqual(row['state'],'pending')
        self.assertIn('完全漏登记',row['reason']);self.assertEqual(row['total_attempts'],1)
        errors=[e for call in current['calls'] for e in call.get('registration_item_errors',[]) if e['key']==expected]
        self.assertEqual(len(errors),1)
        self.assertTrue(any(g['key']==expected for g in jobs.job_view(current)['registration_gaps']))
        self.assertFalse(jobs.job_view(current)['registration_complete'])

    async def test_T2_wholly_omitted_quantifier_keeps_three_attempts_after_real_process_reload(self):
        body='# 报告\n\n多数认可玩法。\n\n独立观点甲。';job,token,parent=self.create(body)
        first=await self.step(job,token,parent,omitted(body));saved=deepcopy(first['items'])
        row=next(r for r in first['registration_item_budgets'].values() if r['registration_type']=='quantifier');key=row['key']
        second=await self.step(job,token,parent,omitted(body,include_good=False))
        self.assertEqual(second['registration_item_budgets'][key]['total_attempts'],2)
        process=multiprocessing.get_context('spawn').Process(target=b3.restart_registration_step,
            args=(str(self.store.root),job['id'],token,parent,omitted(body,include_good=False)))
        process.start();process.join(30);self.assertEqual(process.exitcode,0)
        third=self.store.read(job['id']);self.assertEqual(third['registration_item_budgets'][key]['total_attempts'],3)
        self.assertIn('完全漏登记',third['registration_item_budgets'][key]['reason'])
        self.assertEqual(third['items'],saved)
        fourth=await self.step(job,token,parent,omitted(body,include_good=False))
        self.assertEqual(len(fourth['ledger']),3);self.assertEqual(len(fourth['calls']),3)
        self.assertFalse(jobs.job_view(fourth)['registration_complete'])

    async def test_T2_changed_C_ids_cannot_reset_a_previously_wholly_omitted_quantifier(self):
        body='# 报告\n\n多数认可玩法。\n\n独立观点甲。';job,token,parent=self.create(body)
        first=await self.step(job,token,parent,omitted(body));saved=deepcopy(first['items'])
        key=next(r['key'] for r in first['registration_item_budgets'].values() if r['registration_type']=='quantifier')
        for number in (2,3):
            raw=receipt(body);raw['items']=raw['items'][:1];raw['items'][0]['item_id']='changed-'+str(number)
            raw['items'][0]['quantifier_mentions'][0]['quantity_item_id']='missing-quantity'
            raw['coverage']=[raw['coverage'][1]];raw['coverage'][0]['item_ids']=[raw['items'][0]['item_id']]
            current=await self.step(job,token,parent,raw)
        self.assertEqual(current['registration_item_budgets'][key]['total_attempts'],3)
        self.assertEqual(current['items'],saved)
        final=await self.step(job,token,parent,raw);self.assertEqual(len(final['ledger']),3)

    async def test_T2_regression_corrected_quantifier_closes_only_its_gap(self):
        body='# 报告\n\n多数认可玩法。\n\n独立观点甲。';job,token,parent=self.create(body)
        first=await self.step(job,token,parent,omitted(body));saved=deepcopy(first['items'])
        key=next(r['key'] for r in first['registration_item_budgets'].values() if r['registration_type']=='quantifier')
        raw=receipt(body);raw['items']=raw['items'][:1];raw['coverage']=[raw['coverage'][1]]
        done=await self.step(job,token,parent,raw)
        self.assertTrue(jobs.job_view(done)['registration_complete'])
        self.assertEqual(done['registration_item_budgets'][key]['state'],'resolved')
        self.assertEqual(done['registration_item_budgets'][key]['total_attempts'],2)
        self.assertTrue(all(done['items'][k]==v for k,v in saved.items()))

    def quote_fixture(self):
        body='# 报告\n\nR006说：“这是最有新鲜感的体验”。\n\n独立观点甲。'
        raw=b6.quote(body,receipt(body));item=raw['items'][0];mention=item['ranking_mentions'][0]
        item['required_source_refs']=['q1/r6','q1/r7'];mention['source_refs']=['q1/r6','q1/r7']
        item['report_internal_links']=[{'fragment_ids':item['fragment_ids'],'source_refs':['q1/r7'],'relationship':'已指定的完整对照背景，不作为本人引文来源'}]
        return body,raw

    def test_T3_quote_source_inside_task_but_outside_speaker_sources_is_rejected(self):
        body,raw=self.quote_fixture();positive=self.validate(body,raw)
        self.assertEqual(len(positive['items']),2,str(positive['item_errors']))
        raw['items'][0]['ranking_mentions'][0]['quote']['source_refs']=['q1/r7']
        output=self.validate(body,raw)
        self.assertEqual([r['original'] for r in output['items']],['独立观点甲。'])
        self.assertTrue(any('本人归属' in e['reason'] for e in output['item_errors']))

    def test_T3_quote_mixing_own_and_other_sources_is_rejected(self):
        body,raw=self.quote_fixture();raw['items'][0]['ranking_mentions'][0]['quote']['source_refs']=['q1/r6','q1/r7']
        output=self.validate(body,raw)
        self.assertEqual([r['original'] for r in output['items']],['独立观点甲。'])
        self.assertTrue(any('本人归属' in e['reason'] for e in output['item_errors']))

    def test_T3_regression_real_quote_sources_and_background_are_delivered_separately(self):
        body,raw=self.quote_fixture();output=self.validate(body,raw)
        self.assertEqual(len(output['items']),2,str(output['item_errors']))
        task=b6.task_for(body,output);snapshot=task['snapshot']
        quote=snapshot['ranking_mentions'][0]['quote'];identity=snapshot['identity_mentions'][0]
        self.assertEqual(quote['source_refs'],['q1/r6']);self.assertEqual(identity['source_refs'],['q1/r6'])
        self.assertEqual(set(snapshot['allowed_source_refs']),{'q1/r6','q1/r7'})
        self.assertEqual(snapshot['ranking_mentions'][0]['source_refs'],['q1/r6','q1/r7'])
