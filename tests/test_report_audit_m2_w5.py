"""D4 range boundaries, independent subresults and immutable legacy contracts."""
from copy import deepcopy
import inspect
import itertools
import json
import unittest
from unittest.mock import patch
import uuid
from types import SimpleNamespace
from tests import test_report_audit_m2_w3 as w3
from app.services import report_versions as versions
from app.storage import history as history_storage

from app.core import config
from app.schemas import report_audit as schema
from app.services import report_audit_results as results, report_audit_packing as packing
from app.services.report_postwrite_inputs import fingerprint, target_rule_descriptor
from tests import test_report_audit_target_packing as old
from tests.test_report_audit_target_contracts import capabilities
from tests import test_report_audit_m1_b3 as b3, test_report_audit_m1_b5 as b5, test_report_audit_m1_b6 as b6
from app.services import report_audit_jobs as jobs, report_audit_registration as registration
from app.services.report_postwrite_inputs import target_rule_contract


VERSION='target-rules-v1.3.6'


class W5Tests(unittest.TestCase):
    def setUp(self):
        switch=patch.object(config,'REPORT_AUDIT_CAPABILITIES',capabilities());switch.start();self.addCleanup(switch.stop)

    def options(self):
        self.assertIn(VERSION,schema.TARGET_RULE_CONTRACTS,'新范围语义必须有独立规则版本，不能覆盖旧版本')
        return {'target_protocol':schema.TARGET_PROTOCOL_V13,
                'protocol_contract':target_rule_descriptor(target_rule_contract(VERSION))}

    def match(self,word,count,size):
        options=self.options()
        self.assertIn('protocol_contract',inspect.signature(results._range_match).parameters)
        return results._range_match(word,count,size,**options)

    def scope(self,word,interval,*,size=10,comparison=None,enabled=True,reported=None):
        options=self.options();packet=old.packet_fixture();template=packet['source_units'][0]
        players=[f'P{row:05d}' for row in range(2,size+2)]
        sources=[{**deepcopy(template),'ref':f'q1/r{row}','player':f'P{row:05d}','source_row':row}
                 for row in range(2,size+2)]
        item=old.validated_items()[0]
        quantity={'id':'synthetic-quantity','question_keys':['1'],'mode':'subjective','count_method':'semantic',
            'population':'all','predicate':'认可操作','scope_text':word,'group':None,'reported_count':reported,
            'comparison_targets':['另一观点'] if comparison is not None else []}
        item['quantity']=deepcopy(quantity)
        task=packing._snapshot(item,stage='scope',sources=sources,questions=packet['questions'],
            route=packing.route_for('scope'),extra={'players':players,'expected_population':players,'quantity':quantity,
                'report_context':[],'required_checks':['quantity'],'range_enabled':enabled},**options)
        row=old.result_row(task);row['interval']=deepcopy(interval)
        row['comparison_intervals']=[] if comparison is None else [{'target':'另一观点','interval':comparison}]
        accepted,errors=results.bind_results({'results':[row]},[task]);self.assertEqual(errors,{})
        task['result']=accepted[task['id']]
        return task

    def test_RANGE_DISCRETE_01_every_integer_at_all_four_population_sizes(self):
        for size in (1,2,10,100):
            for count in range(size+1):
                rules={'全部':count==size,'所有':count==size,'过半':2*count>size,'多数':2*count>size,
                    '大多数':2*count>size,'绝大多数':5*count>=4*size,'少数':1<=count and 2*count<size}
                for word,expected in rules.items():
                    with self.subTest(size=size,count=count,word=word):self.assertIs(self.match(word,count,size),expected)

    def test_RANGE_THRESHOLD_01_rough_intervals_cross_proportion_and_existence_boundaries(self):
        cases={'过半':([5,5],[6,6],[5,6]),'多数':([5,5],[6,6],[5,6]),'大多数':([5,5],[6,6],[5,6]),
            '绝大多数':([7,7],[8,8],[7,8]),'少数':([0,0],[1,4],[0,1])}
        for word,intervals in cases.items():
            for interval,expected in zip(intervals,('issue','supported','uncertain')):
                with self.subTest(word=word,interval=interval):
                    result=results.aggregate_scope([self.scope(word,interval)])
                    self.assertEqual(result['range_check']['state'],'evaluated')
                    self.assertEqual(result['range_check']['verdict'],expected)
                    self.assertEqual(result['verdict'],expected)
        self.assertEqual(results.aggregate_scope([self.scope('少数',[4,5])])['verdict'],'uncertain')
        self.assertEqual(results.aggregate_scope([self.scope('少数',[5,10])])['verdict'],'issue')

    def test_ALL_01_02_10_100_only_rough_intervals_allow_single_missing_uncertainty(self):
        for size,word in itertools.product((1,2,10,100),('全部','所有')):
            cases=[([size,size],'supported'),([size-1,size-1],'uncertain'),([0,size-1],'uncertain'),([size-1,size],'uncertain')]
            if size>1:cases.append(([0,size-2],'issue'))
            for interval,expected in cases:
                with self.subTest(size=size,word=word,interval=interval):
                    self.assertEqual(results.aggregate_scope([self.scope(word,interval,size=size)])['verdict'],expected)

    def exact(self,word,count,size,enabled=True):
        options=self.options();packet=old.packet_fixture();template=packet['source_units'][0]
        players=[f'P{row:05d}' for row in range(2,size+2)]
        units=[{**deepcopy(template),'ref':f'q1/r{row}','player':f'P{row:05d}','source_row':row,
                'original':'有回答' if index<count else ''} for index,row in enumerate(range(2,size+2))]
        task={'id':'synthetic-exact','question_keys':['1'],'count_method':'nonempty','operation':'count',
              'scope_text':word,'range_enabled':enabled,'reported_count':count,'precision_digits':0}
        return results.exact_quantity(task,packet,players,units,**options)

    def test_exact_all_never_uses_the_rough_single_missing_tolerance(self):
        for size,word in itertools.product((1,2,10,100),('全部','所有')):
            with self.subTest(size=size,word=word):
                result=self.exact(word,size-1,size)
                self.assertEqual(result['range_check']['verdict'],'issue');self.assertTrue(result['issues'])
                self.assertEqual(self.exact(word,size,size)['range_check']['verdict'],'supported')

    def test_uncovered_words_are_explicitly_unevaluated_without_exceptions(self):
        for word in ('几乎所有','个别','罕见','不少','较多','部分','一些','一半','半数','三成','超过一半','清单外新词'):
            for result in (results.aggregate_scope([self.scope(word,[6,8])]),self.exact(word,6,10)):
                with self.subTest(word=word):
                    self.assertEqual(result['range_check'],{'state':'not_evaluated','reason':'rule_not_covered','verdict':None})
                    self.assertIsNone(result.get('verdict'))

    def test_disabled_range_preserves_objective_counts_without_threshold_claims(self):
        result=self.exact('全部',9,10,enabled=False)
        self.assertEqual(result['computed']['count'],9);self.assertEqual(result['issues'],[])
        self.assertEqual(result['range_check'],{'state':'not_evaluated','reason':'feature_disabled','verdict':None})

    def test_reported_count_alone_does_not_invent_range_ambiguity(self):
        result=results.aggregate_scope([self.scope('',[2,4],reported=3)])
        self.assertIsNone(result['range_check']);self.assertIsNone(result['verdict'])
        self.assertIn('未作精确核验',result['reason']);self.assertNotIn('范围边界',result['reason'])

    def test_MERGE_01_double_evaluated_retains_all_nine_conservative_results(self):
        ranges={'supported':[6,8],'issue':[2,4],'uncertain':[4,6]}
        for range_verdict,interval in ranges.items():
            for comparison_verdict,other in {'supported':[0,0],'issue':[10,10],'uncertain':[sum(interval)//2]*2}.items():
                with self.subTest(range=range_verdict,comparison=comparison_verdict):
                    result=results.aggregate_scope([self.scope('多数',interval,comparison=other)])
                    expected='issue' if 'issue' in (range_verdict,comparison_verdict) else 'uncertain' if 'uncertain' in (range_verdict,comparison_verdict) else 'supported'
                    self.assertEqual(result['verdict'],expected)
                    self.assertEqual(result['comparison_result']['verdict'],comparison_verdict)

    def test_MERGE_02_uncovered_or_absent_range_takes_each_actual_comparison_verdict(self):
        for word in ('几乎所有',''):
            for expected,other in (('supported',[0,0]),('issue',[10,10]),('uncertain',[6,7])):
                with self.subTest(word=word,expected=expected):
                    self.assertEqual(results.aggregate_scope([self.scope(word,[6,8],comparison=other)])['verdict'],expected)

    def test_MERGE_03_04_05_06_independent_states_never_imply_support(self):
        self.options();self.assertTrue(hasattr(results,'merge_range_comparison'),'需要独立的六行状态合并')
        merge=results.merge_range_comparison
        missing={'state':'not_evaluated','reason':'rule_not_covered','verdict':None}
        for verdict in ('supported','uncertain','issue'):
            evaluated={'state':'evaluated','reason':'合成判断','verdict':verdict}
            self.assertEqual(merge(evaluated,None)['verdict'],verdict)
            self.assertEqual(merge(evaluated,missing)['verdict'],verdict)
            self.assertEqual(merge(missing,evaluated)['verdict'],verdict)
        self.assertIsNone(merge(missing,None)['verdict']);self.assertIsNone(merge(missing,missing)['verdict'])

    def test_missing_duplicate_and_invalid_population_never_enter_thresholds(self):
        self.options()
        with self.assertRaises(ValueError):self.match('全部',0,0)
        for count,size in ((-1,10),(11,10),(True,10),(1,None)):
            with self.subTest(count=count,size=size),self.assertRaises(ValueError):self.match('多数',count,size)
        task=self.scope('全部',[10,10]);task['snapshot']['expected_population'].append('missing-player')
        task['snapshot_hash']=fingerprint(task['snapshot'])
        with self.assertRaises(ValueError):results.aggregate_scope([task])
        task=self.scope('多数',[6,8])
        with self.assertRaises(ValueError):results.aggregate_scope([task,deepcopy(task)])

    def test_RANGE_GATE_01_02_03_requires_each_independent_precondition(self):
        self.options();self.assertTrue(hasattr(results,'range_acceptance_gate'))
        gate=results.range_acceptance_gate
        for missing in ('enabled','sample_confirmed','enable_approved','acceptance_approved'):
            args=dict(enabled=True,sample_confirmed=True,enable_approved=True,acceptance_approved=True,executed=True)
            args[missing]=False;row=gate(**args)
            self.assertFalse(row['may_run'],missing);self.assertFalse(row['may_count'],missing)
            self.assertEqual(row['G04'],'not_verified')
        args=dict(enabled=True,sample_confirmed=True,enable_approved=True,acceptance_approved=True)
        self.assertTrue(gate(**args)['may_run']);self.assertFalse(gate(**args)['may_count'])
        self.assertTrue(gate(**args,executed=True)['may_count'])
        self.assertEqual(gate(**args,executed=True)['G04'],'not_verified')

    def test_legacy_payload_fixture_covers_all_six_published_versions(self):
        self.assertEqual(set(legacy_payload()),{'postwrite-target-v1.2',*[f'target-rules-v1.3.{i}' for i in range(1,6)]})


    def test_versioned_range_prompts_preserve_saved_custom_values_and_legacy_catalog(self):
        self.options()
        from app.storage import prompts
        self.assertIn('audit_target_registration_v136_system',prompts.VERSIONED_POSTWRITE_PROMPTS)
        old_catalog=deepcopy(prompts.DEFAULT_PROMPTS)
        stored={'audit_target_registration_v136_system':{'version':7,'current':'合成自定义登记规则'}}
        with patch.object(prompts,'_load_prompts',return_value=deepcopy(stored)):
            self.assertEqual(prompts._get_prompt_text('audit_target_registration_v136_system'),'合成自定义登记规则')
            self.assertIn('范围',prompts._get_prompt_text('audit_target_verifier_v136_system'))
        self.assertEqual(prompts.DEFAULT_PROMPTS,old_catalog)


    def test_old_thresholds_and_aggregate_payload_keep_their_original_behavior(self):
        # Parent-passing regression by design: do not claim these old cases as
        # newly implemented behavior. Actual-parent hashes are checked separately.
        self.assertFalse(results._range_match('过半',9,10))
        self.assertFalse(results._range_match('绝大多数',10,10))
        self.assertFalse(results._range_match('少数',1,10))
        self.assertNotIn('range_check',results.aggregate_scope(old._B04_scope_tasks([6,8])))


class W5DispatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):b3.ItemAcceptanceTests.setUp(self)

    def create(self,*,enabled=False,version=VERSION,word='多数',login=None):
        if version==VERSION:self.assertIn(VERSION,schema.TARGET_RULE_CONTRACTS,'范围开关须随独立的新规则生效')
        frozen=b6.frozen();contract=target_rule_contract(version)
        frozen.update(target_protocol_contract=contract,target_protocol_contract_hash=fingerprint(contract))
        body='# 合成报告\n\n'+word+'玩家认可操作。'
        raw=b6.receipt(body);item=raw['items'][0];at=body.index(word)
        item.update(kind='quantity',quantity={'question_keys':['1'],'mode':'subjective','count_method':'semantic',
            'population':'all','predicate':'认可操作','scope_text':word,'group':None,'reported_count':None,
            'comparison_targets':[],'precision_digits':0},category_label='认可操作',population_id='all',
            required_source_refs=sorted(unit['ref'] for unit in frozen['postwrite_packet']['source_units'] if unit['question_key']=='1'),
            quantifier_mentions=[{'mention_id':'q'+str(at),'span':{'start':at,'end':at+len(word),'offset_unit':'unicode_codepoints'},
                'text':word,'kind':'respondent_quantifier','quantity_item_id':item['item_id'],'category_label':'认可操作','population_id':'all'}])
        with patch.object(config,'REPORT_AUDIT_RANGE_ENABLED',enabled,create=True):
            job=jobs.create_job({'report_md':body,'input_snapshot':frozen,'version':1},history_id='synthetic-range-'+version,
                login=login,prompts={'registration':'C','supplement':'A','verifier':'B'},writer_state={'draft':body,'calls':[]},store=self.store)
        self.raw=raw;self.dispatched=[]
        return job

    async def collect(self,messages,**options):
        content=messages[1]['content'];payload=json.loads(''.join(part['text'] for part in content) if isinstance(content,list) else content)
        event=options['on_attempt_event'];identifier=uuid.uuid4().hex
        await event({'status':'started','call_id':identifier,'protocol':'messages'})
        await event({'status':'completed','call_id':identifier,'protocol':'messages','finish_reason':'end_turn','usage_complete':True,
            'usage':{'input_tokens':3,'output_tokens':2,'total_tokens':5}})
        if 'tasks' in payload:
            rows=[]
            for task in payload['tasks']:
                self.dispatched.append(task['stage']);row=b5.response(task,task['task_snapshot_hash'])
                if task['stage']=='scope':row.update(precision='rough',interval=[len(task['players']),len(task['players'])],comparison_intervals=[])
                rows.append(row)
            value={'results':rows}
        else:value=self.raw
        return json.dumps(value,ensure_ascii=False),options['models'][0]

    async def test_disabled_frozen_job_never_dispatches_scope_even_after_setting_changes(self):
        job=self.create(enabled=False)
        with patch.object(config,'REPORT_AUDIT_RANGE_ENABLED',True):
            await jobs.run_job(job['id'],store=self.store,collect=self.collect,get_key=lambda _:'synthetic')
        saved=self.store.read(job['id']);self.assertFalse(saved['audit_features']['range_enabled'])
        self.assertIn('meaning',self.dispatched,repr([(item.get('state'),item.get('reason')) for item in saved['items'].values()])+repr([row.get('registration_item_errors') for row in saved['calls']]));self.assertNotIn('scope',self.dispatched)
        self.assertFalse(any(task['snapshot']['stage']=='scope' for task in saved['tasks'].values()))
        view=jobs.job_view(saved);self.assertTrue(view['items'])
        self.assertEqual(view['items'][0]['range_check'],{'state':'not_evaluated','reason':'feature_disabled','verdict':None})
        self.assertNotEqual(view['range_acceptance']['G04'],'passed')
        with self.assertRaises(ValueError):jobs._mutate(self.store,job['id'],lambda row:row['audit_features'].update(range_enabled=True))

    async def test_enabled_job_uses_its_frozen_feature_after_runtime_setting_is_disabled(self):
        job=self.create(enabled=True)
        with patch.object(config,'REPORT_AUDIT_RANGE_ENABLED',False):
            await jobs.run_job(job['id'],store=self.store,collect=self.collect,get_key=lambda _:'synthetic')
        saved=self.store.read(job['id']);self.assertTrue(saved['audit_features']['range_enabled'])
        self.assertIn('scope',self.dispatched,repr([(item.get('state'),item.get('reason')) for item in saved['items'].values()])+repr([row.get('registration_item_errors') for row in saved['calls']]))
        self.assertEqual(jobs.job_view(saved)['items'][0]['range_check']['state'],'evaluated')
        for task in saved['tasks'].values():self.assertTrue(task['snapshot']['range_enabled'])

    async def test_old_published_rules_keep_dispatching_their_original_scope_work_when_new_switch_is_off(self):
        job=self.create(enabled=False,version='target-rules-v1.3.5')
        await jobs.run_job(job['id'],store=self.store,collect=self.collect,get_key=lambda _:'synthetic')
        saved=self.store.read(job['id']);self.assertNotIn('audit_features',saved)
        self.assertIn('scope',self.dispatched);self.assertNotIn('range_check',jobs.job_view(saved)['items'][0])

    def test_QUANT_01_02_longest_words_and_outside_words_keep_separate_rule_states(self):
        self.create(word='超过一半');descriptor=target_rule_descriptor(target_rule_contract(VERSION))
        for word in ('超过一半','三成','大多数','绝大多数','不少'):
            body='# 报告\n\n'+word+'玩家认可操作。'
            literals=registration.classification_literals(body,descriptor)
            self.assertIn(word,[position['text'] for position in literals if position['registration_type']=='quantifier'])
            if word in ('大多数','绝大多数'):
                self.assertEqual(registration.ranking_literals(body,descriptor),[])


class W5RevisionTests(unittest.IsolatedAsyncioTestCase):
    setUp=w3.W3Tests.setUp
    service=w3.W3Tests.service
    request=w3.W3Tests.request
    create=w3.W3Tests.create
    collect=W5DispatchTests.collect

    async def source(self,version=VERSION):
        source=W5DispatchTests.create(self,enabled=False,version=version,login=w3.ADMIN)
        snapshot={'report_md':source['body'],'input_snapshot':source['frozen'],'version':1,'title':'合成范围修订',
            'report_mode':'insight','report_audit':{'protocol':source['protocol'],'job_id':source['id']}}
        entry={'id':source['locator']['history_id'],'mode':'standard','owner_key':source['owner_key'],'owner_email':w3.ADMIN['email']}
        versions.append_report_version(entry,snapshot);history_storage._save_history([entry])
        await jobs.run_job(source['id'],store=self.store,collect=self.collect,get_key=lambda _:'synthetic')
        source=self.store.read(source['id']);self.assertEqual(source['state'],'ended',repr(source.get('items')))
        self.assertTrue(source['items']);return source

    async def test_off_to_on_requires_new_revision_and_preserves_old_job_bytes(self):
        source=await self.source();saved=self.store.path(source['id']).read_bytes()
        request=self.request(source);request.target_rule_version=VERSION;request.history_id=source['locator']['history_id']
        with patch.object(config,'REPORT_AUDIT_RANGE_ENABLED',True):result=self.create(source,request)
        revised=self.store.read(result['audit']['job_id'])
        self.assertTrue(revised['audit_features']['range_enabled']);self.assertFalse(source['audit_features']['range_enabled'])
        self.assertEqual(revised['calls'],[]);self.assertEqual(revised['ledger'],[])
        self.assertTrue(any(t['snapshot']['stage']=='scope' for t in revised['tasks'].values()),repr(revised['items']))
        self.assertTrue(all(i['state']=='queued' for i in revised['items'].values()))
        self.dispatched=[]
        await jobs.run_job(revised['id'],store=self.store,collect=self.collect,get_key=lambda _:'synthetic')
        done=self.store.read(revised['id']);self.assertEqual(done['state'],'ended',repr(done['items']))
        self.assertIn('scope',self.dispatched);self.assertEqual(self.store.path(source['id']).read_bytes(),saved)
        self.assertEqual(done['frozen']['postwrite_packet'],source['frozen']['postwrite_packet'])

    async def test_old_quantity_revision_to_new_rule_keeps_original_c_quantity_and_population(self):
        self.assertIn(VERSION,schema.TARGET_RULE_CONTRACTS,'数量修订目标规则必须已发布')
        source=await self.source('target-rules-v1.3.5');saved=self.store.path(source['id']).read_bytes()
        request=self.request(source);request.target_rule_version=VERSION;request.history_id=source['locator']['history_id']
        with patch.object(config,'REPORT_AUDIT_RANGE_ENABLED',True):result=self.create(source,request)
        revised=self.store.read(result['audit']['job_id']);self.assertTrue(revised['tasks'],repr(revised['items']))
        for item in revised['items'].values():
            self.assertEqual(item['quantity'],source['items'][item['revision_source_item_id']]['quantity'])
        self.assertEqual(self.store.path(source['id']).read_bytes(),saved)
        self.assertTrue(all(t['state']=='queued' for t in revised['tasks'].values()))


@patch.object(config,'REPORT_AUDIT_CAPABILITIES',capabilities())
def legacy_payload():
    """Full native outputs, controlled timer, compared with the actual parent."""
    output={}
    for version in ('postwrite-target-v1.2',*[f'target-rules-v1.3.{i}' for i in range(1,6)]):
        options={} if version=='postwrite-target-v1.2' else {'target_protocol':schema.TARGET_PROTOCOL_V13,
            'protocol_contract':target_rule_descriptor(target_rule_contract(version))}
        tasks=old._B04_scope_tasks([6,8])
        for task in tasks:
            snapshot=task['snapshot'];snapshot['protocol']=options.get('target_protocol',schema.TARGET_PROTOCOL);snapshot['rules_version']=snapshot['protocol']
            if options:snapshot['protocol_contract']=deepcopy(options['protocol_contract'])
            snapshot['stage_contract_hash']=packing.stage_contract('scope',**options)
            snapshot.pop('task_id',None);task['id']=fingerprint(snapshot)[:32];snapshot['task_id']=task['id'];task['snapshot_hash']=fingerprint(snapshot)
            row=old.result_row(task);row['interval']=[6,8]
            accepted,errors=results.bind_results({'results':[row]},[task])
            if errors:raise AssertionError(errors)
            task['result']=accepted[task['id']]
        packet=old.packet_fixture();players=['P00002','P00003']
        units=[unit for unit in packet['source_units'] if unit['player'] in players and unit['question_key']=='1']
        quantity={'id':'legacy-exact','question_keys':['1'],'count_method':'nonempty','operation':'count','scope_text':'全部','reported_count':2,'precision_digits':0}
        with patch.object(results,'time',SimpleNamespace(monotonic=lambda:0)):
            exact=results.exact_quantity(quantity,packet,players,units,**options)
        aggregate=results.aggregate_scope(tasks)
        frozen=b3.frozen_fixture() if not options else b3.frozen(version)
        request=packing.registration_request(old.BODY,[block['id'] for block in registration.fragments(old.BODY)],
            frozen['postwrite_packet'],'固定登记规则',packing.route_for('registration'),
            **({'body_manifest':registration.registration_manifest(old.BODY,protocol_contract=options['protocol_contract'])} if registration.uses_item_acceptance(options.get('protocol_contract')) else {}),**options)
        payload={'scope_tasks':tasks,'aggregate':aggregate,'exact':exact,'frozen':frozen,'registration_request':request,
            'stage_contracts':{phase:packing.stage_contract(phase,**options) for phase in ('registration','supplement','meaning','scope')}}
        output[version]={**payload,'sha256':fingerprint(payload)}
    return output
