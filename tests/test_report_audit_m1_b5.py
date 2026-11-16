"""D2 checks frozen source identities through real C admission and B receipts."""
from copy import deepcopy
import inspect
import json
import re
import unittest
import uuid
import tempfile
import time
from unittest.mock import patch

from app.core import config
from app.schemas import report_audit as schema
from app.services import report_audit_jobs as jobs, report_audit_registration as registration, report_audit_packing as packing, report_audit_results as results
from app.services.report_postwrite_inputs import fingerprint, target_rule_descriptor, validate_frozen
from tests import test_report_audit_m1_b3 as b3, test_report_audit_m1_b4 as b4


VERSION = 'target-rules-v1.3.4'
PARENT = 'target-rules-v1.3.3'


def frozen():
    value = b3.frozen(VERSION if VERSION in schema.TARGET_RULE_CONTRACTS else PARENT)
    packet = value['postwrite_packet']
    for row in (5, 6, 7):
        player = f'P{row:05d}'; packet['players'].append(player)
        for key in ('1', '2'):
            source = deepcopy(next(u for u in packet['source_units'] if u['ref'] == f'q{key}/r2'))
            source.update(ref=f'q{key}/r{row}', player=player, source_row=row, original='合成反馈：操作复杂，奖励展示需要解释。')
            packet['source_units'].append(source)
    value['packet_fingerprint'] = fingerprint(packet)
    value['writer_player_labels'] = {p: {'source_row':int(p[1:]),'report_label':f'R{int(p[1:]):03d}'} for p in packet['players']}
    value['writer_player_labels_fingerprint'] = fingerprint(value['writer_player_labels'])
    return value


def options():
    return {'target_protocol':schema.TARGET_PROTOCOL_V13,'protocol_contract':target_rule_descriptor(frozen()['target_protocol_contract'])}


def receipt(body, segments=None, *, relationship='attribution', bindings=None):
    segments = segments or [(b['text'], {}) for b in registration.fragments(body) if not b['text'].startswith('# ')]
    value = b4.receipt(body, segments); bindings = bindings or {}
    for row in value['items']:
        row['identity_mentions'] = []
        start = row['original_span']['start']
        named = list(re.finditer(r'(?<![A-Za-z0-9])(?:R\d+|#\d+|玩家\d+|编号\d+|P\d{5,})(?!\d)', row['original']))
        refs = set()
        for m in named:
            text = m.group(); is_r = text.startswith('R')
            selected = bindings.get(text, [f'q1/r{int(text[1:])}'] if is_r else ['q1/r3'])
            refs.update(selected)
            row['identity_mentions'].append({'mention_id':f'i{start+m.start()}',
                'span':{'start':start+m.start(),'end':start+m.end(),'offset_unit':'unicode_codepoints'},'text':text,
                'identifier_system':'source_row' if is_r else 'custom','declared_identity':text,
                'source_refs':selected,'relationship':relationship})
        if refs:
            row['required_source_refs'] = sorted(refs)
            row['original_citations'] = [{'raw_citation':m.group(),'source_refs':bindings.get(m.group(), [f'q1/r{int(m.group()[1:])}'] if m.group().startswith('R') else ['q1/r3'])} for m in named]
        for m in row['numeric_mentions']:
            m.update(category='other', role='reference', category_reason='编号或来源标记的字面数字，仍交B核对')
    return value


def validate(body, raw):
    packet = validate_frozen(frozen()); kw = {}
    if 'protocol_contract' in inspect.signature(registration.registration_manifest).parameters:
        kw['protocol_contract'] = options()['protocol_contract']
    return registration.validate_registration_items(raw, body, [b['id'] for b in registration.fragments(body)], packet,
        delivered_refs=[u['ref'] for u in registration.registration_sources(packet)], body_manifest=registration.registration_manifest(body, **kw), **options())


def meaning_task(body, checked):
    kw = {'classification_prerequisites':checked['items']} if 'classification_prerequisites' in inspect.signature(packing.admit_item).parameters else {}
    tasks, local = packing.admit_item(checked['items'][0], body, validate_frozen(frozen()), 'B', **kw, **options())
    return next(t for t in tasks if t['snapshot']['stage']=='meaning'), local


def response(target, digest):
    return {'task_id':target['task_id'],'task_snapshot_hash':digest,'precision':'meaning',
        'execution_status':'completed','verdict':'supported','risk':'none','reason':'指定合成原答支持该表述',
        'source_refs':target['allowed_source_refs'],'citation_issues':[],
        'classification_checks':[{'mention_id':m['mention_id'],'verdict':'correct','reason':'按完整原句核对分类'} for m in target.get('classification_review',[])]}


class IdentityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        b3.ItemAcceptanceTests.setUp(self)

    def create(self, body, *, claim=True):
        job = jobs.create_job({'report_md':body,'input_snapshot':frozen(),'version':1}, history_id='synthetic-d2', login=None,
            prompts={'registration':'C','supplement':'A','verifier':'B'}, writer_state={'draft':body,'calls':[]}, store=self.store)
        return job, jobs.claim_job(job['id'],store=self.store) if claim else None, next(iter(job['registrations']))

    async def step(self,*args):
        return await b3.ItemAcceptanceTests.step(self,*args)

    async def selected_prompts(self, frozen_input):
        from app.services import survey_service as service
        from app.storage.report_postwrite_runs import RunStore
        async def writer(*args,**kwargs):
            return {'draft':'# 合成报告\n\nR006谈到操作。','calls':[],'usage':{'requests':0,'usage_complete':False}}
        with tempfile.TemporaryDirectory() as folder, \
             patch('app.services.report_postwrite_pipeline.write_target_body',side_effect=writer), \
             patch.object(service,'require_session_access',return_value={'report_mode':'insight'}), \
             patch.object(service,'save_session'),patch.object(service,'save_to_history'), \
             patch.object(service,'_get_prompt_text',side_effect=lambda key:'KEY:'+key), \
             patch.object(service,'PostwriteRunStore',side_effect=lambda:RunStore(folder)), \
             patch('app.services.report_audit_jobs.create_job') as create:
            stream=service._target_postwrite_save_and_start('a'*32,login=None,frozen=frozen_input,
                prompts={'writer':'A原样'},instruction='',base=None,target_id='',started=time.perf_counter())
            try:
                async for event in stream:
                    value=json.loads(event.removeprefix('data: ').strip())
                    if value['type']=='report_done':
                        self.assertFalse(create.called)
                        return value['report_audit']['target_prompts']
            finally:await stream.aclose()
        self.fail('生产入口没有保存正文与待挂载提示词')

    async def test_production_entry_selects_v134_prompts_from_frozen_identity_contract(self):
        actual=await self.selected_prompts(frozen())
        self.assertEqual(actual['registration'],'KEY:audit_target_registration_v134_system')
        self.assertEqual(actual['verifier'],'KEY:audit_target_verifier_v134_system')
        self.assertEqual(actual['supplement'],'KEY:audit_target_supplement_system')

    async def test_production_entry_preserves_all_older_frozen_prompt_selections(self):
        for version,suffix in (('target-rules-v1.3.1',''),('target-rules-v1.3.2','_v132'),('target-rules-v1.3.3','_v133')):
            with self.subTest(version=version):
                actual=await self.selected_prompts(b3.frozen(version))
                self.assertEqual(actual['registration'],'KEY:audit_target_registration'+suffix+'_system')
                self.assertEqual(actual['verifier'],'KEY:audit_target_verifier'+('_v133' if suffix=='_v133' else '')+'_system')

    def test_IDENTITY_01_all_relationships_keep_mismatch_and_only_attribution_is_direct_issue(self):
        body='# 报告\n\n根据q1/r7，R006表示操作复杂（q1/r7）。'
        for relationship in ('attribution','comparison','background','collective'):
            with self.subTest(relationship=relationship):
                checked=validate(body,receipt(body,relationship=relationship,bindings={'R006':['q1/r7']}))
                self.assertEqual(len(checked['items']),1,str(checked['item_errors']))
                row=checked['items'][0]
                self.assertEqual(len(row.get('identity_mismatches',[])),1)
                fact=row['identity_mismatches'][0]
                self.assertEqual((fact['report_source_row'],fact['source_row']), (6,7))
                self.assertEqual(fact['relationship'],relationship)
                self.assertEqual(bool(row.get('source_identity_issues')),relationship=='attribution')
                task,local=meaning_task(body,checked)
                self.assertEqual(task['snapshot'].get('identity_mismatches'),row['identity_mismatches'])
                self.assertEqual(any(r['kind']=='source_identity' for r in local),relationship=='attribution')

    def test_IDENTITY_02_R6_and_R006_are_integer_equal_to_source_row_6(self):
        for text in ('R6','R006'):
            with self.subTest(text=text):
                body='# 报告\n\n'+text+'认为操作复杂。'
                checked=validate(body,receipt(body));self.assertEqual(len(checked['items']),1)
                row=checked['items'][0]
                bindings=row.get('identity_mentions',[{}])[0].get('source_bindings',[])
                self.assertEqual(len(bindings),1)
                self.assertTrue(bindings[0]['identity_matches'])
                self.assertFalse(row.get('identity_mismatches'))
                self.assertFalse(row.get('source_identity_issues'))

    def test_direct_player_binding_mismatch_is_accepted_as_fact_instead_of_C_keyword_rejection(self):
        body='# 报告\n\nR006认为操作复杂。'
        checked=validate(body,receipt(body,bindings={'R006':['q1/r7']}))
        self.assertEqual(len(checked['items']),1,str(checked['item_errors']))
        self.assertEqual(checked['items'][0].get('source_identity_issues',[{}])[0].get('source_ref'),'q1/r7')

    def test_IDENTITY_03_custom_missing_mapping_only_blocks_its_own_item(self):
        for name in ('玩家3','#3'):
            with self.subTest(name=name):
                body='# 报告\n\nR006认为操作复杂。\n\n'+name+'认为奖励不足。'
                checked=validate(body,receipt(body))
                self.assertEqual([r['original'] for r in checked['items']],['R006认为操作复杂。'])
                self.assertTrue(checked['item_errors'])
                self.assertIn('映射',checked['item_errors'][0]['reason'])

    def test_collective_R3_and_two_sources_retains_fact_without_false_direct_issue(self):
        body='# 报告\n\nR3等多名玩家都表示操作太难（q1/r3、q1/r5）。'
        checked=validate(body,receipt(body,relationship='collective',bindings={'R3':['q1/r3','q1/r5']}))
        self.assertEqual(len(checked['items']),1)
        row=checked['items'][0]
        self.assertEqual([r['source_ref'] for r in row.get('identity_mismatches',[])],['q1/r5'])
        self.assertFalse(row.get('source_identity_issues'))
        task,local=meaning_task(body,checked)
        self.assertEqual(set(task['snapshot']['allowed_source_refs']),{'q1/r3','q1/r5'})

    def test_two_named_people_bound_to_R7_keep_two_independent_source_issues(self):
        body='# 报告\n\nR3和R5都认为操作复杂。'
        checked=validate(body,receipt(body,bindings={'R3':['q1/r7'],'R5':['q1/r7']}))
        self.assertEqual(len(checked['items']),1,str(checked['item_errors']))
        self.assertEqual({r['report_source_row'] for r in checked['items'][0].get('source_identity_issues',[])},{3,5})

    def test_comparison_words_do_not_hide_attribution_mismatch(self):
        body='# 报告\n\nR3认为操作复杂，跟其他玩家相比更明显（q1/r7）。'
        checked=validate(body,receipt(body,bindings={'R3':['q1/r7']}))
        self.assertEqual(len(checked['items']),1)
        self.assertEqual(len(checked['items'][0].get('source_identity_issues',[])),1)

    def test_missing_identity_location_or_binding_is_an_item_local_gap(self):
        for field in ('span','source_refs','relationship','declared_identity'):
            with self.subTest(field=field):
                body='# 报告\n\nR006认为操作复杂。\n\n独立观点甲。'; raw=receipt(body)
                raw['items'][0]['identity_mentions'][0].pop(field)
                checked=validate(body,raw)
                self.assertEqual([r['original'] for r in checked['items']],['独立观点甲。'])

    def test_wholly_omitted_identity_is_not_hidden_by_automatic_R_numeric_class(self):
        body='# 报告\n\nR006认为操作复杂。';raw=receipt(body);raw['items'][0]['identity_mentions']=[]
        self.assertFalse(validate(body,raw)['items'])

    def test_identity_span_uses_unicode_codepoints_after_emoji(self):
        body='# 报告\n\n🎮R006认为操作复杂。';checked=validate(body,receipt(body))
        self.assertEqual(len(checked['items']),1)
        row=checked['items'][0]['identity_mentions'][0]
        self.assertTrue(row.get('position_key'))
        self.assertEqual(row['span']['start'],body.index('R006'))

    def test_all_relationships_with_matching_source_have_no_mismatch(self):
        for relationship in ('attribution','comparison','background','collective'):
            with self.subTest(relationship=relationship):
                body='# 报告\n\nR006谈到操作。';checked=validate(body,receipt(body,relationship=relationship))
                self.assertEqual(len(checked['items']),1)
                row=checked['items'][0]
                self.assertEqual(row.get('identity_mentions',[{}])[0].get('report_source_row'),6)
                self.assertFalse(row.get('identity_mismatches'))
                self.assertFalse(row.get('source_identity_issues'))

    def test_platform_player_mapping_uses_frozen_source_row_instead_of_display_digits(self):
        body='# 报告\n\nP00006谈到操作。';raw=receipt(body,bindings={'P00006':['q1/r6']})
        raw['items'][0]['identity_mentions'][0]['identifier_system']='platform_player'
        checked=validate(body,raw);self.assertEqual(len(checked['items']),1,str(checked['item_errors']))
        identity=checked['items'][0].get('identity_mentions',[{}])[0]
        self.assertEqual(identity.get('report_source_row'),6)
        self.assertIn('冻结player',identity.get('mapping_basis',''))

    def test_no_claim_heading_identity_has_own_container_and_full_B_context(self):
        body='# R006访谈记录';raw=receipt(body,segments=[(body,{})]);mention=raw['items'][0]['identity_mentions'][0]
        raw['items']=[];raw['coverage'][0].update(disposition='no_claim',item_ids=[],identity_mentions=[mention],required_source_refs=['q1/r6'])
        checked=validate(body,raw);self.assertEqual(len(checked['items']),1,str(checked['item_errors']))
        row=checked['items'][0]
        self.assertTrue(row.get('classification_only'))
        self.assertEqual(row['original'],'R006')
        task,_=meaning_task(body,checked)
        self.assertEqual(task['snapshot'].get('classification_sentence'),body)
        self.assertEqual(task['snapshot'].get('identity_mentions'),row['identity_mentions'])
        self.assertEqual(task['snapshot']['allowed_source_refs'],['q1/r6'])
        no_sources=response(task['snapshot'],task['snapshot_hash']);no_sources['source_refs']=[]
        accepted,errors=results.bind_results({'results':[no_sources]},[task])
        self.assertFalse(accepted);self.assertTrue(errors)

    def test_identity_ids_cannot_collide_with_numeric_ids_or_repeat_one_position(self):
        body='# 报告\n\nR006谈到数值12。'
        for duplicate in (False,True):
            with self.subTest(duplicate=duplicate):
                raw=receipt(body)
                if duplicate:raw['items'][0]['identity_mentions'].append(deepcopy(raw['items'][0]['identity_mentions'][0]))
                else:raw['items'][0]['identity_mentions'][0]['mention_id']=raw['items'][0]['numeric_mentions'][0]['mention_id']
                self.assertFalse(validate(body,raw)['items'])

    def test_C_cannot_forge_or_erase_platform_identity_facts(self):
        body='# 报告\n\nR006谈到操作。'
        for field in ('identity_mismatches','source_identity_issues'):
            with self.subTest(field=field):
                raw=receipt(body);raw['items'][0][field]=[]
                self.assertFalse(validate(body,raw)['items'])

    def test_identity_binding_must_be_a_real_source_of_this_item(self):
        body='# 报告\n\nR006谈到操作。'
        for refs in (['q1/r999'],['q1/r7'],[],['q1/r6','q1/r6']):
            with self.subTest(refs=refs):
                raw=receipt(body);raw['items'][0]['identity_mentions'][0]['source_refs']=refs
                self.assertFalse(validate(body,raw)['items'])

    def test_B_admission_refuses_rewritten_identity_facts(self):
        body='# 报告\n\nR006谈到操作。';checked=validate(body,receipt(body,bindings={'R006':['q1/r7']}))
        self.assertEqual(len(checked['items']),1)
        checked['items'][0]['identity_mismatches']=[]
        with self.assertRaises(ValueError):meaning_task(body,checked)

    def test_old_contract_ignores_future_identity_fields_on_structural_classification(self):
        body='# 3. 方法';raw=b4.receipt(body,[])
        raw['coverage'][0]['numeric_mentions']=[b4.numeric(body,'3',category='other',role='structure')]
        checked=b4.validate(body,raw);self.assertEqual(len(checked['items']),1)
        tasks,_=packing.admit_item(checked['items'][0],body,validate_frozen(b4.frozen()),'B',**b4.options())
        self.assertEqual(len(tasks),1)
        task=tasks[0];task['snapshot']['identity_mentions']=[{'future':'must remain inert'}]
        task['snapshot_hash']=fingerprint(task['snapshot'])
        raw=response(task['snapshot'],task['snapshot_hash']);raw['source_refs']=[]
        accepted,errors=results.bind_results({'results':[raw]},[task])
        self.assertFalse(errors);self.assertTrue(accepted)

    def test_published_v133_requests_and_task_bytes_match_actual_parent(self):
        from tests.test_report_audit_v13_protocol import baseline
        old_packing=baseline('report_audit_packing');old_registration=baseline('report_audit_registration')
        body='# 报告\n\n独立观点甲。';raw=b4.receipt(body,[('独立观点甲。',{})]);packet=validate_frozen(b4.frozen())
        row=b4.validate(body,raw)['items'][0];opts=b4.options()
        actual=packing.admit_item(row,body,packet,'固定B',**opts)
        expected=old_packing['admit_item'](row,body,packet,'固定B',**opts)
        self.assertEqual(actual,expected)
        self.assertEqual(json.dumps(actual,ensure_ascii=False,sort_keys=True),json.dumps(expected,ensure_ascii=False,sort_keys=True))
        self.assertEqual(packing.batch_request(actual[0],'固定B',actual[0][0]['snapshot']['route']),
                         old_packing['batch_request'](expected[0],'固定B',expected[0][0]['snapshot']['route']))
        self.assertEqual(registration.registration_manifest(body,protocol_contract=opts['protocol_contract']),
                         old_registration['registration_manifest'](body,protocol_contract=opts['protocol_contract']))
        for phase in ('registration','supplement','meaning','scope'):
            self.assertEqual(packing.stage_contract(phase,**opts),old_packing['stage_contract'](phase,**opts))

    def test_B_receipt_no_longer_requires_model_identity_checks_and_keeps_meaning_separate(self):
        body='# 报告\n\nR006认为操作复杂。';checked=validate(body,receipt(body,bindings={'R006':['q1/r7']}))
        self.assertEqual(len(checked['items']),1)
        task,local=meaning_task(body,checked)
        self.assertNotIn('identity_check_contract',task['snapshot'])
        wire=packing.batch_request([task],'B',task['snapshot']['route'])
        self.assertNotIn('"identity_checks":',json.dumps(wire['messages'],ensure_ascii=False))
        row=response(task['snapshot'],task['snapshot_hash'])
        output,errors=results.bind_results({'results':[row]},[task])
        self.assertFalse(errors)
        self.assertEqual(output[task['id']]['verdict'],'supported')
        self.assertEqual(local[0]['kind'],'source_identity')
        self.assertIsNone(local[0]['risk'])

    async def test_coordinator_persists_source_identity_even_with_supported_B_and_never_returns_to_C(self):
        body='# 报告\n\nR006认为操作复杂。';raw=receipt(body,bindings={'R006':['q1/r7']})
        job,_,parent=self.create(body,claim=False);sent=[]
        async def collect(messages,**kwargs):
            sent.append(deepcopy(messages));call=uuid.uuid4().hex;event=kwargs['on_attempt_event']
            await event({'status':'started','call_id':call,'protocol':'messages'})
            await event({'status':'completed','call_id':call,'protocol':'messages','finish_reason':'end_turn','usage_complete':True,
                'usage':{'input_tokens':3,'output_tokens':2,'total_tokens':5}})
            content=messages[1]['content']
            if isinstance(content,list):content=''.join(p['text'] for p in content)
            payload=json.loads(content)
            if 'tasks' in payload:
                value={'results':[response(t,t['task_snapshot_hash']) for t in payload['tasks']]}
            else:value=raw
            return json.dumps(value,ensure_ascii=False),kwargs['models'][0]
        await jobs.run_job(job['id'],store=self.store,collect=collect,get_key=lambda _: 'synthetic')
        done=self.store.read(job['id']);view=jobs.job_view(done)
        self.assertTrue(view['registration_complete'])
        self.assertEqual(view['status'],'ended')
        self.assertEqual(len(done['ledger']),2)
        item=view['items'][0]
        self.assertEqual(item['results'][0]['verdict'],'supported')
        self.assertEqual(len(item.get('source_identity_issues',[])),1)
        self.assertTrue(any(r['kind']=='source_identity' for r in item['local_results']))
        before=deepcopy(done['items'])
        await jobs.run_job(job['id'],store=self.store,collect=collect,get_key=lambda _: 'synthetic')
        self.assertEqual(len(sent),2)
        self.assertEqual(self.store.read(job['id'])['items'],before)

    async def test_identity_mapping_failure_keeps_quota_when_C_changes_item_id(self):
        body='# 报告\n\nR006认为操作复杂。\n\n玩家3认为奖励不足。';raw=receipt(body)
        job,token,parent=self.create(body);first=await self.step(job,token,parent,raw)
        self.assertEqual(len(first['items']),1)
        kept=deepcopy(first['items'])
        for n in (2,3):
            bad=receipt(body);bad['items']=bad['items'][1:];bad['items'][0]['item_id']='changed-'+str(n)
            bad['coverage']=[bad['coverage'][-1]];bad['coverage'][0]['item_ids']=[bad['items'][0]['item_id']]
            current=await self.step(job,token,parent,bad)
        pending=[r for r in current['registration_item_budgets'].values() if r['registration_type']=='identity' and r['text']=='玩家3']
        self.assertEqual(len(pending),1);self.assertEqual(pending[0]['total_attempts'],3)
        self.assertEqual(current['items'],kept)
        await self.step(job,token,parent,bad)
        self.assertEqual(len(self.store.read(job['id'])['ledger']),3)

    async def test_derived_identity_facts_are_frozen_with_the_B_task(self):
        body='# 报告\n\nR006认为操作复杂。';job,token,parent=self.create(body)
        done=await self.step(job,token,parent,receipt(body,bindings={'R006':['q1/r7']}))
        self.assertEqual(len(done['items']),1)
        key=next(iter(done['items']))
        with self.assertRaises(ValueError):
            jobs._mutate(self.store,job['id'],lambda current: current['items'][key].update(identity_mismatches=[]),token=token)

    def test_versioned_identity_defaults_do_not_overwrite_legacy_or_custom_prompts(self):
        from app.storage import prompts
        self.assertIn('audit_target_registration_v134_system',prompts.VERSIONED_POSTWRITE_PROMPTS)
        original=deepcopy(prompts.DEFAULT_PROMPTS)
        text=prompts._get_prompt_text('audit_target_registration_v134_system')
        self.assertIn('identity_mentions',text)
        self.assertEqual(prompts.DEFAULT_PROMPTS,original)


def write_browser_fixture(destination):
    from pathlib import Path
    result=b4.write_browser_fixture(destination);page=Path(result['path']);html=page.read_text(encoding='utf-8')
    script=r'''
        current={reportMd:'🎮R006认为操作复杂。',selectedVersion:1,reportAudit:{protocol:'postwrite-target-v1.3',
          protocol_contract:{version:'target-rules-v1.3.4'},body_hash:B5_HASH,status:'ended',registration_complete:true,items:[{
            id:'identity',original:'R006认为操作复杂。',importance:'core',state:'completed',locations:[{start:1,end:12,offset_unit:'unicode_codepoints'}],
            source_identity_issues:[{reason:'正文R006指定来源属于R007',source_ref:'q1/r7'}],
            results:[{execution_status:'completed',verdict:'supported',risk:'none',reason:'原意得到指定材料支持'}]}]}};
        PostwriteReview.renderTargetMarkdown(content,current.reportMd,text=>'<p>'+text+'</p>');
        renderPostwriteAudit(current);await new Promise(resolve=>setTimeout(resolve,25));model=PostwriteReview.build(current);
        await PostwriteReview.decorateTarget(content,model,()=>{});
        check(document.querySelector('#report-postwrite-audit').textContent.includes('来源归属编号不一致'),'identity mismatch renders independently of supported meaning');
        check(document.querySelector('#report-postwrite-audit').textContent.includes('原意核验'),'meaning remains visible separately');
        check(model.counts.high===0,'identity difference never assigns automatic high risk');
        check(model.issues[0].canLocate&&PostwriteReview.locate(content,model.issues[0]),'identity issue locates after emoji');
        check(content.textContent===current.reportMd,'identity review preserves body text');
    '''
    script=script.replace('B5_HASH',json.dumps(fingerprint('🎮R006认为操作复杂。')))
    marker='window.M1_DOM_RESULT={passed:true,checks};'
    if html.count(marker)!=1:raise ValueError('browser completion point not unique')
    page.write_text(html.replace(marker,script+marker),encoding='utf-8')
    return result
