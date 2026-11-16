"""D3 acceptance tests exercise actual C admission, frozen B tasks and receipts."""
from copy import deepcopy
import ast
import json
import re
import unittest
import uuid
from unittest.mock import patch

from app.core import config
from app.schemas import report_audit as schema
from app.services import report_audit_jobs as jobs, report_audit_registration as registration, report_audit_packing as packing, report_audit_results as results
from app.services.report_postwrite_inputs import fingerprint, target_rule_contract, target_rule_descriptor, validate_frozen
from tests import test_report_audit_m1_b3 as b3, test_report_audit_m1_b4 as b4, test_report_audit_m1_b5 as b5


VERSION='target-rules-v1.3.5'
PARENT='target-rules-v1.3.4'


def frozen():
    value=b5.frozen()
    contract=target_rule_contract(VERSION if VERSION in schema.TARGET_RULE_CONTRACTS else PARENT)
    value.update(target_protocol_contract=contract,target_protocol_contract_hash=fingerprint(contract))
    packet=value['postwrite_packet']
    packet['questions'].append({'key':'3','title':'合成分组','type':'single_choice','selected':True,'definition':{'options':['A','B']}})
    for player in packet['players']:
        row=int(player[1:]);packet['source_units'].append({'ref':f'q3/r{row}','player':player,'source_row':row,
            'question_key':'3','original':'A' if row in (2,3,5) else 'B',
            'question':{'original':'合成分组','type':'single_choice'},'kind':'single_choice'})
    value['packet_fingerprint']=fingerprint(packet)
    return value


def options():
    return {'target_protocol':schema.TARGET_PROTOCOL_V13,'protocol_contract':target_rule_descriptor(frozen()['target_protocol_contract'])}


def literals(body):
    # Independent fixture scanner: parent runs do not call new implementation.
    rule=frozen()['target_protocol_contract'];words=[w for group in rule['ranking'].values() for w in group]
    pattern='|'.join(re.escape(w) for w in sorted(words,key=len,reverse=True))
    excluded=list(re.finditer('|'.join(rule['ranking_exclusions']),body))
    return [m for m in re.finditer(pattern,body) if not any(x.start()<=m.start() and m.end()<=x.end() for x in excluded)]


def population(target, *, identifier='all-q1', keys=('1',), group=None):
    definition={'question_keys':list(keys),'population':'all','mode':'subjective','group':group}
    packet=validate_frozen(frozen());players,_=results.quantity_scope(definition,packet)
    material_keys=set(keys)|({group['question_key']} if group else set())
    refs=sorted(u['ref'] for u in packet['source_units'] if u['player'] in players and u['question_key'] in material_keys)
    return {'target':target,'population_id':identifier,**definition,'source_refs':refs}


def receipt(body, *, group=False, segments=None):
    raw=b5.receipt(body,segments)
    for item in raw['items']:
        item['ranking_mentions']=[];lo=item['original_span']['start'];hi=item['original_span']['end']
        for m in literals(body):
            if not lo<=m.start()<m.end()<=hi:continue
            row={'mention_id':f'r{m.start()}','span':{'start':m.start(),'end':m.end(),'offset_unit':'unicode_codepoints'},
                'text':m.group(),'category':'group_ranking' if group else 'non_group_usage',
                'reason':'按固定原句登记用途，交B判断分类及事实','source_refs':list(item['required_source_refs'])}
            if group:
                row.update(comparison_targets=['操作','奖励'],comparison_set=['操作','奖励'],
                    comparison_populations=[population('操作'),population('奖励')])
                row['source_refs']=sorted({ref for p in row['comparison_populations'] for ref in p['source_refs']})
                item['required_source_refs']=sorted(set(item['required_source_refs'])|set(row['source_refs']))
            item['ranking_mentions'].append(row)
    return raw


def validate(body,raw):
    packet=validate_frozen(frozen());opts=options()
    return registration.validate_registration_items(raw,body,[b['id'] for b in registration.fragments(body)],packet,
        delivered_refs=[u['ref'] for u in registration.registration_sources(packet)],
        body_manifest=registration.registration_manifest(body,protocol_contract=opts['protocol_contract']),**opts)


def task_for(body,checked,index=0):
    tasks,local=packing.admit_item(checked['items'][index],body,validate_frozen(frozen()),'固定B',
        classification_prerequisites=checked['items'],**options())
    task=next((t for t in tasks if t['snapshot']['stage']=='meaning'),None)
    if task is None:raise AssertionError('主次分类必须进入实际B原意任务')
    return task


def quote(body,raw):
    row=raw['items'][0];mention=row['ranking_mentions'][0]
    start=body.index('“');end=body.index('”')+1
    mention['quote']={'span':{'start':start,'end':end,'offset_unit':'unicode_codepoints'},'text':body[start:end],
        'source_refs':row['identity_mentions'][0]['source_refs'],'speaker_identity_mention_id':row['identity_mentions'][0]['mention_id']}
    return raw


def B_result(task,*,incorrect=False,uncertain=False):
    row=b5.response(task['snapshot'],task['snapshot_hash'])
    rankings={r['mention_id'] for r in task['snapshot'].get('ranking_mentions',[])}
    for check in row['classification_checks']:
        if check['mention_id'] in rankings:
            check.update(verdict='incorrect' if incorrect else 'uncertain' if uncertain else 'correct',reason='按完整原句和比较材料复核')
    row.update(verdict='issue' if incorrect else 'uncertain' if uncertain else 'supported',risk='low' if incorrect else 'none')
    return row


class RankingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):b3.ItemAcceptanceTests.setUp(self)

    def create(self,body,*,claim=True):
        job=jobs.create_job({'report_md':body,'input_snapshot':frozen(),'version':1},history_id='synthetic-d3',login=None,
            prompts={'registration':'C','supplement':'A','verifier':'B'},writer_state={'draft':body,'calls':[]},store=self.store)
        return job,jobs.claim_job(job['id'],store=self.store) if claim else None,next(iter(job['registrations']))

    async def step(self,*args):return await b3.ItemAcceptanceTests.step(self,*args)

    def test_RANK_01_non_group_values_names_and_suggestions_reach_B_without_comparison(self):
        for text in ('最高段位是钻石。','最大生命值提升。','主要功能是分组。','最适合的建议是优化提示。'):
            with self.subTest(text=text):
                body='# 报告\n\n'+text;checked=validate(body,receipt(body))
                self.assertEqual(len(checked['items']),1,str(checked['item_errors']))
                task=task_for(body,checked);reviews=task['snapshot'].get('ranking_mentions',[])
                self.assertEqual(len(reviews),1)
                self.assertEqual(reviews[0]['category'],'non_group_usage')
                self.assertTrue(reviews[0]['reason'])
                self.assertIn(reviews[0],task['snapshot']['classification_review'])
                self.assertEqual(task['snapshot']['classification_sentence'],text)
                self.assertFalse(reviews[0].get('comparison_targets'))

    def test_RANK_02_only_supporting_cases_rejects_only_the_ranking_item(self):
        body='# 报告\n\n最常见的流失原因是匹配慢。\n\n独立观点甲。';raw=receipt(body,group=True)
        for p in raw['items'][0]['ranking_mentions'][0]['comparison_populations']:p['source_refs']=['q1/r2']
        checked=validate(body,raw)
        self.assertEqual([i['original'] for i in checked['items']],['独立观点甲。'])
        self.assertTrue(checked['item_errors'])

    def test_RANK_02_missing_comparison_targets_set_or_population_has_local_gap(self):
        body='# 报告\n\n最常见的流失原因是匹配慢。\n\n独立观点甲。'
        for field in ('comparison_targets','comparison_set','comparison_populations'):
            with self.subTest(field=field):
                raw=receipt(body,group=True);raw['items'][0]['ranking_mentions'][0].pop(field)
                self.assertEqual([i['original'] for i in validate(body,raw)['items']],['独立观点甲。'])

    def test_full_group_material_and_comparison_set_are_frozen_in_B(self):
        body='# 报告\n\n最常见的流失原因是匹配慢。';checked=validate(body,receipt(body,group=True))
        self.assertEqual(len(checked['items']),1,str(checked['item_errors']))
        task=task_for(body,checked);rank=task['snapshot'].get('ranking_mentions',[])
        self.assertEqual(len(rank),1)
        self.assertEqual(rank[0]['comparison_set'],['操作','奖励'])
        self.assertEqual(rank[0]['comparison_populations'][0]['population_size'],6)
        self.assertEqual(len(task['snapshot']['sources']),6)
        self.assertEqual(set(task['snapshot']['allowed_source_refs']),set(population('操作')['source_refs']))

    def test_RANK_03_wrong_non_group_classification_is_saved_as_a_B_issue(self):
        body='# 报告\n\n最受认可的价值是奖励。';checked=validate(body,receipt(body));task=task_for(body,checked)
        self.assertTrue(task['snapshot'].get('ranking_mentions'))
        row=B_result(task,incorrect=True);accepted,errors=results.bind_results({'results':[row]},[task])
        self.assertFalse(errors)
        self.assertEqual(accepted[task['id']]['verdict'],'issue')
        self.assertEqual(accepted[task['id']]['classification_checks'][0]['verdict'],'incorrect')

    def test_RANK_04_duplicate_and_omitted_hit_fail_without_rejecting_siblings(self):
        body='# 报告\n\n主要功能是分组。\n\n独立观点甲。'
        for duplicate in (False,True):
            with self.subTest(duplicate=duplicate):
                raw=receipt(body)
                if duplicate:raw['items'][0]['ranking_mentions'].append(deepcopy(raw['items'][0]['ranking_mentions'][0]))
                else:raw['items'][0]['ranking_mentions']=[]
                self.assertEqual([i['original'] for i in validate(body,raw)['items']],['独立观点甲。'])

    def test_RANK_04_fixed_time_words_exclude_only_their_own_hits(self):
        body='最近、最后、最终、最初。最主要原因，更普遍，主要理由，最受认可。'
        manifest=registration.registration_manifest(body,protocol_contract=options()['protocol_contract'])
        positions=[p for p in manifest['positions'] if p['registration_type']=='ranking']
        self.assertEqual([p['text'] for p in positions],['最主要','更普遍','主要理由','最'])
        self.assertEqual([p['start'] for p in positions],[m.start() for m in literals(body)])

    def test_RANK_05_quotes_player_opinions_and_author_synthesis_are_never_exempt(self):
        for text in ('“最普遍的体验是新鲜”。','玩家认为最普遍的体验是新鲜。','“新鲜”，是最普遍的体验。'):
            with self.subTest(text=text):
                body='# 报告\n\n'+text;raw=receipt(body);checked=validate(body,raw)
                self.assertEqual(len(checked['items']),1)
                task=task_for(body,checked)
                self.assertEqual(len(task['snapshot'].get('ranking_mentions',[])),1)
                raw['items'][0]['ranking_mentions']=[]
                self.assertFalse(validate(body,raw)['items'])

    def test_RANK_06_single_player_quote_delivers_complete_quote_source_and_attribution(self):
        body='# 报告\n\nR006说：“这是最有新鲜感的体验”。';checked=validate(body,quote(body,receipt(body)))
        self.assertEqual(len(checked['items']),1,str(checked['item_errors']))
        task=task_for(body,checked);rank=task['snapshot'].get('ranking_mentions',[])
        self.assertEqual(len(rank),1)
        self.assertEqual(rank[0]['quote']['text'],'“这是最有新鲜感的体验”')
        self.assertEqual(task['snapshot']['sources'][0]['ref'],'q1/r6')
        self.assertEqual(task['snapshot']['identity_mentions'][0]['relationship'],'attribution')

    def test_single_player_quoted_hit_without_quote_source_or_speaker_is_a_gap(self):
        body='# 报告\n\nR006说：“这是最有新鲜感的体验”。'
        for missing in ('quote','source_refs','speaker_identity_mention_id','span'):
            with self.subTest(missing=missing):
                raw=quote(body,receipt(body));record=raw['items'][0]['ranking_mentions'][0]
                if missing=='quote':record.pop('quote')
                else:record['quote'].pop(missing)
                self.assertFalse(validate(body,raw)['items'])

    def test_RANK_06_near_ties_remain_B_ambiguity_with_all_material(self):
        body='# 报告\n\n操作是最常见的原因。';checked=validate(body,receipt(body,group=True));task=task_for(body,checked)
        self.assertTrue(task['snapshot'].get('ranking_mentions'))
        row=B_result(task,uncertain=True);accepted,errors=results.bind_results({'results':[row]},[task])
        self.assertFalse(errors);self.assertEqual(accepted[task['id']]['verdict'],'uncertain')
        self.assertEqual(len(task['snapshot']['sources']),6)

    def test_RANK_06_different_populations_cannot_share_a_denominator(self):
        body='# 报告\n\n甲组比乙组更普遍地认可玩法。';raw=receipt(body,group=True)
        pops=[population('甲组',identifier='shared',group={'question_key':'3','values':['A']}),
              population('乙组',identifier='shared',group={'question_key':'3','values':['B']})]
        rank=raw['items'][0]['ranking_mentions'][0]
        rank.update(comparison_targets=['甲组','乙组'],comparison_set=['甲组','乙组'],comparison_populations=pops,
            source_refs=sorted({ref for p in pops for ref in p['source_refs']}))
        raw['items'][0]['required_source_refs']=rank['source_refs']
        self.assertFalse(validate(body,raw)['items'])

    def test_distinct_population_ids_deliver_each_groups_own_material_and_filter(self):
        body='# 报告\n\n甲组比乙组更普遍地认可玩法。';raw=receipt(body,group=True)
        pops=[population('甲组',identifier='A-q1',group={'question_key':'3','values':['A']}),
              population('乙组',identifier='B-q1',group={'question_key':'3','values':['B']})]
        rank=raw['items'][0]['ranking_mentions'][0]
        rank.update(comparison_targets=['甲组','乙组'],comparison_set=['甲组','乙组'],comparison_populations=pops,
            source_refs=sorted({ref for p in pops for ref in p['source_refs']}))
        raw['items'][0]['required_source_refs']=rank['source_refs'];checked=validate(body,raw)
        self.assertEqual(len(checked['items']),1,str(checked['item_errors']))
        task=task_for(body,checked);reviews=task['snapshot'].get('ranking_mentions',[]);self.assertTrue(reviews)
        groups=reviews[0]['comparison_populations']
        self.assertEqual([p['population_size'] for p in groups],[3,3])
        self.assertFalse(set(groups[0]['players'])&set(groups[1]['players']))
        self.assertEqual(len(task['snapshot']['sources']),12)

    def test_non_group_reason_or_ranking_array_cannot_be_omitted(self):
        body='# 报告\n\n最大生命值提升。'
        for missing in ('ranking_mentions','reason'):
            with self.subTest(missing=missing):
                raw=receipt(body)
                if missing=='ranking_mentions':raw['items'][0].pop(missing)
                else:raw['items'][0]['ranking_mentions'][0]['reason']=' '
                self.assertFalse(validate(body,raw)['items'])

    def test_invalid_ranking_position_or_cross_field_id_is_not_accepted(self):
        body='# 报告\n\nR006说主要功能是分组。'
        for field in ('span','text','mention_id','category'):
            with self.subTest(field=field):
                raw=receipt(body);r=raw['items'][0]['ranking_mentions'][0]
                r[field]={'start':0,'end':1,'offset_unit':'unicode_codepoints'} if field=='span' else '错误' if field!='mention_id' else raw['items'][0]['identity_mentions'][0]['mention_id']
                self.assertFalse(validate(body,raw)['items'])

    async def test_wholly_omitted_ranking_gets_a_persistent_position_budget(self):
        body='# 报告\n\n主要功能是分组。';job,token,parent=self.create(body);raw=receipt(body);raw['items']=[]
        raw['coverage'][-1].update(disposition='no_claim',item_ids=[],reason='仅功能介绍')
        done=await self.step(job,token,parent,raw)
        pending=[r for r in done['registration_item_budgets'].values() if r['registration_type']=='ranking']
        self.assertEqual(len(pending),1);self.assertEqual(pending[0]['text'],'主要')
        self.assertEqual(pending[0]['total_attempts'],1)
        self.assertFalse(jobs.job_view(done)['registration_complete'])

    async def test_no_claim_suggestion_can_register_classification_without_invented_claim(self):
        body='# 报告\n\n最适合的建议是优化提示。';raw=receipt(body);mention=raw['items'][0]['ranking_mentions'][0]
        raw['items']=[];mention['source_refs']=[]
        raw['coverage'][-1].update(disposition='no_claim',item_ids=[],reason='建议动作不新增事实',ranking_mentions=[mention],required_source_refs=[])
        job,token,parent=self.create(body);done=await self.step(job,token,parent,raw)
        self.assertTrue(jobs.job_view(done)['registration_complete'])
        self.assertEqual(len(done['items']),1)
        item=next(iter(done['items'].values()));self.assertTrue(item['classification_only'])
        task=next(iter(done['tasks'].values()));self.assertEqual(task['snapshot']['classification_sentence'],'最适合的建议是优化提示。')
        self.assertTrue(task['snapshot'].get('ranking_mentions'))
        row=B_result(task);accepted,errors=results.bind_results({'results':[row]},[task]);self.assertFalse(errors)
        self.assertTrue(accepted)

    def test_group_classification_only_cannot_claim_support_without_material_refs(self):
        body='# 最常见的原因是操作';raw=receipt(body,group=True,segments=[(body,{})]);item=raw['items'][0]
        raw['items']=[];raw['coverage'][0].update(disposition='no_claim',item_ids=[],ranking_mentions=item['ranking_mentions'],required_source_refs=item['required_source_refs'])
        checked=validate(body,raw);self.assertEqual(len(checked['items']),1)
        task=task_for(body,checked);row=B_result(task);row['source_refs']=[]
        accepted,errors=results.bind_results({'results':[row]},[task]);self.assertFalse(accepted);self.assertTrue(errors)

    def test_B_must_cover_every_ranking_classification_and_cannot_hide_an_error_as_support(self):
        body='# 报告\n\n最大生命值提升。';checked=validate(body,receipt(body));task=task_for(body,checked)
        self.assertTrue(task['snapshot'].get('ranking_mentions'))
        for missing in (True,False):
            with self.subTest(missing=missing):
                row=B_result(task,incorrect=True)
                if missing:row['classification_checks']=[]
                else:row['verdict']='supported'
                accepted,errors=results.bind_results({'results':[row]},[task]);self.assertFalse(accepted);self.assertTrue(errors)

    async def test_B_classification_issue_is_terminal_and_never_sent_back_to_C(self):
        body='# 报告\n\n最受认可的价值是奖励。';raw=receipt(body);job,_,parent=self.create(body,claim=False);sent=[]
        async def collect(messages,**kwargs):
            sent.append(deepcopy(messages));call=uuid.uuid4().hex;event=kwargs['on_attempt_event']
            await event({'status':'started','call_id':call,'protocol':'messages'})
            await event({'status':'completed','call_id':call,'protocol':'messages','finish_reason':'end_turn','usage_complete':True,
                'usage':{'input_tokens':3,'output_tokens':2,'total_tokens':5}})
            content=messages[1]['content'];payload=json.loads(''.join(p['text'] for p in content) if isinstance(content,list) else content)
            value={'results':[]} if 'tasks' in payload else raw
            for target in payload.get('tasks',[]):
                fake={'snapshot':target,'snapshot_hash':target['task_snapshot_hash']};value['results'].append(B_result(fake,incorrect=True))
            return json.dumps(value,ensure_ascii=False),kwargs['models'][0]
        await jobs.run_job(job['id'],store=self.store,collect=collect,get_key=lambda _:'synthetic')
        done=self.store.read(job['id']);self.assertEqual(jobs.job_view(done)['status'],'ended')
        self.assertTrue(next(iter(done['items'].values())).get('ranking_mentions'))
        self.assertEqual(len(done['ledger']),2)
        self.assertEqual(jobs.job_view(done)['items'][0]['results'][0]['verdict'],'issue')
        await jobs.run_job(job['id'],store=self.store,collect=collect,get_key=lambda _:'synthetic')
        self.assertEqual(len(sent),2)

    async def test_accepted_ranking_material_is_frozen(self):
        body='# 报告\n\n主要功能是分组。';job,token,parent=self.create(body)
        done=await self.step(job,token,parent,receipt(body));self.assertEqual(len(done['items']),1)
        key=next(iter(done['items']))
        with self.assertRaises(ValueError):jobs._mutate(self.store,job['id'],lambda current:current['items'][key].update(ranking_mentions=[]),token=token)

    def test_quote_cannot_shrink_to_only_the_trigger_word(self):
        body='# 报告\n\nR006说：“这是最有新鲜感的体验”。';raw=quote(body,receipt(body))
        m=raw['items'][0]['ranking_mentions'][0];start=m['span']['start']
        m['quote'].update(span={'start':start,'end':start+1,'offset_unit':'unicode_codepoints'},text='最')
        self.assertFalse(validate(body,raw)['items'])

    def test_malformed_quote_location_only_rejects_its_item(self):
        body='# 报告\n\nR006说：“这是最有新鲜感的体验”。\n\n独立观点甲。'
        for value in ('bad span',None,[],7):
            with self.subTest(value=value):
                raw=quote(body,receipt(body));raw['items'][0]['ranking_mentions'][0]['quote']['span']=value
                checked=validate(body,raw)
                self.assertEqual([r['original'] for r in checked['items']],['独立观点甲。'])

    def test_malformed_ranking_span_and_population_do_not_reject_valid_siblings(self):
        body='# 报告\n\n主要功能是分组。\n\n最常见的原因是操作。'
        for field,value in (('span','bad span'),('comparison_populations',42)):
            with self.subTest(field=field):
                raw=receipt(body,group=True);raw['items'][0]['ranking_mentions'][0][field]=value
                checked=validate(body,raw)
                self.assertEqual([r['original'] for r in checked['items']],['最常见的原因是操作。'])

    async def test_ranking_failure_cannot_reset_its_quota_by_changing_C_ids(self):
        body='# 报告\n\n主要功能是分组。\n\n独立观点甲。';job,token,parent=self.create(body)
        raw=receipt(body);raw['items'][0]['ranking_mentions']=[];first=await self.step(job,token,parent,raw)
        self.assertEqual(len(first['items']),1);saved=deepcopy(first['items'])
        for n in (2,3):
            raw=receipt(body);raw['items']=raw['items'][:1];raw['items'][0]['item_id']='renamed-'+str(n)
            raw['items'][0]['ranking_mentions']=[];raw['coverage']=[raw['coverage'][1]];raw['coverage'][0]['item_ids']=[raw['items'][0]['item_id']]
            done=await self.step(job,token,parent,raw)
        quotas=[r for r in done['registration_item_budgets'].values() if r['registration_type']=='ranking']
        self.assertEqual(len(quotas),1);self.assertEqual(quotas[0]['total_attempts'],3)
        self.assertEqual(done['items'],saved)
        await self.step(job,token,parent,raw);self.assertEqual(len(self.store.read(job['id'])['ledger']),3)

    async def test_production_entry_selects_v135_and_does_not_reinterpret_v134(self):
        actual=await b5.IdentityTests.selected_prompts(self,frozen())
        self.assertEqual(actual['registration'],'KEY:audit_target_registration_v135_system')
        self.assertEqual(actual['verifier'],'KEY:audit_target_verifier_v135_system')
        old=await b5.IdentityTests.selected_prompts(self,b5.frozen())
        self.assertEqual(old['registration'],'KEY:audit_target_registration_v134_system')

    def test_tables_are_unchanged_and_versioned_defaults_do_not_replace_custom_values(self):
        from app.storage import prompts
        self.assertIn('audit_target_registration_v135_system',prompts.VERSIONED_POSTWRITE_PROMPTS)
        new=frozen()['target_protocol_contract'];old=b5.frozen()['target_protocol_contract']
        for key in ('ranking','ranking_exclusions','rule_versions','units','quantifiers'):self.assertEqual(new[key],old[key])
        self.assertIn('最',new['ranking']['extreme'])
        self.assertIn('ranking_mentions',prompts._get_prompt_text('audit_target_registration_v135_system'))
        stored={'audit_target_registration_v135_system':{'version':9,'current':'人工自定义'}}
        with patch.object(prompts,'_load_prompts',return_value=stored):
            self.assertEqual(prompts._get_prompt_text('audit_target_registration_v135_system'),'人工自定义')
        self.assertEqual(stored['audit_target_registration_v135_system']['version'],9)

    def test_all_frozen_trigger_words_are_discovered_and_quantifiers_are_not_duplicated(self):
        rule=frozen()['target_protocol_contract'];words=list(dict.fromkeys(w for group in rule['ranking'].values() for w in group))
        body='；'.join(words)+'；多数、大多数、绝大多数'
        positions=registration.registration_manifest(body,protocol_contract=options()['protocol_contract'])['positions']
        self.assertEqual([p['text'] for p in positions if p['registration_type']=='ranking'],words)

    def test_B_admission_rejects_removed_group_material_instead_of_changing_the_task(self):
        body='# 报告\n\n最常见的原因是操作。';checked=validate(body,receipt(body,group=True))
        self.assertEqual(len(checked['items']),1)
        checked['items'][0]['ranking_mentions'][0]['comparison_populations'][0]['source_refs'].pop()
        with self.assertRaises(ValueError):task_for(body,checked)

    def test_comparison_population_cannot_change_definition_in_another_item(self):
        body='# 报告\n\n最常见的原因是操作。\n\n最普遍的原因是奖励。';raw=receipt(body,group=True)
        for pop in raw['items'][1]['ranking_mentions'][0]['comparison_populations']:
            changed=population(pop['target'],keys=('2',));pop.update(changed)
        refs=population('操作',keys=('2',))['source_refs'];raw['items'][1]['required_source_refs']=refs
        raw['items'][1]['ranking_mentions'][0]['source_refs']=refs
        checked=validate(body,raw)
        self.assertEqual([i['original'] for i in checked['items']],['最常见的原因是操作。'])

    def test_repeated_ranking_words_at_distinct_positions_must_each_be_registered(self):
        body='# 报告\n\n最受欢迎且最有新鲜感。';raw=receipt(body)
        checked=validate(body,raw);self.assertEqual(len(checked['items']),1)
        task=task_for(body,checked);mentions=task['snapshot'].get('ranking_mentions',[])
        self.assertEqual(len(mentions),2);self.assertNotEqual(mentions[0]['position_key'],mentions[1]['position_key'])
        raw['items'][0]['ranking_mentions'].pop();self.assertFalse(validate(body,raw)['items'])

    def test_frozen_v134_requests_stage_hashes_and_calculation_inputs_match_parent(self):
        from tests.test_report_audit_v13_protocol import baseline
        old=baseline('report_audit_packing');old_registration=baseline('report_audit_registration')
        body='# 报告\n\nR006谈到操作。';checked=b5.validate(body,b5.receipt(body));item=checked['items'][0]
        packet=validate_frozen(b5.frozen());opts=b5.options()
        actual=packing.admit_item(item,body,packet,'固定B',**opts);expected=old['admit_item'](item,body,packet,'固定B',**opts)
        self.assertEqual(actual,expected)
        self.assertEqual(packing.batch_request(actual[0],'固定B',actual[0][0]['snapshot']['route']),old['batch_request'](expected[0],'固定B',expected[0][0]['snapshot']['route']))
        self.assertEqual(registration.registration_manifest(body,protocol_contract=opts['protocol_contract']),old_registration['registration_manifest'](body,protocol_contract=opts['protocol_contract']))
        for phase in ('registration','supplement','meaning','scope'):self.assertEqual(packing.stage_contract(phase,**opts),old['stage_contract'](phase,**opts))
        old_results=baseline('report_audit_results')
        quantity={'id':'legacy-input','mode':'objective','question_keys':['1'],'population':'all',
            'count_method':'nonempty','reported_count':6,'precision_digits':0}
        players,units=results.quantity_scope(quantity,packet)
        actual=results.exact_quantity(quantity,packet,players,units,**opts)
        expected=old_results['exact_quantity'](quantity,packet,players,units,**opts)
        self.assertEqual(actual['input_hash'],expected['input_hash'])
        self.assertEqual(actual['input_snapshot'],expected['input_snapshot'])

    def test_new_ranking_records_replace_keyword_gate_but_old_scope_admission_is_preserved(self):
        body='# 报告\n\n更普遍的体验是认可。';raw=receipt(body,group=True)
        raw['items'][0]['quantity']={'question_keys':['1'],'mode':'subjective','population':'all','predicate':'认可',
            'scope_text':'更普遍','comparison_targets':[],'reported_count':None,'reported_percent':None,'reported_denominator':None,'precision_digits':0}
        checked=validate(body,raw);self.assertEqual(len(checked['items']),1,str(checked['item_errors']))
        try:
            tasks,_=packing.admit_item(checked['items'][0],body,validate_frozen(frozen()),'固定B',**options())
        except ValueError as exc:
            self.fail('新主次完整登记不能再被旧关键词门禁拒收：'+str(exc))
        self.assertTrue(any(t['snapshot'].get('ranking_mentions') for t in tasks if t['snapshot']['stage']=='meaning'))
        self.assertTrue(any(t['snapshot']['stage']=='scope' for t in tasks))
        with self.assertRaisesRegex(ValueError,'主次范围任务缺比较对象'):
            packing.admit_item(deepcopy(checked['items'][0]),body,validate_frozen(b5.frozen()),'固定B',**b5.options())


def write_browser_fixture(destination):
    from pathlib import Path
    result=b5.write_browser_fixture(destination);page=Path(result['path']);html=page.read_text(encoding='utf-8')
    script=r'''
        current.reportAudit.protocol_contract.version='target-rules-v1.3.5';
        model=PostwriteReview.build(current);
        check(model.issues[0].sourceIdentityIssues.length===1,'v135 retains Python source identity findings');
        current={reportMd:'🎮最大生命值提升。',selectedVersion:1,reportAudit:{protocol:'postwrite-target-v1.3',protocol_contract:{version:'target-rules-v1.3.5'},
          body_hash:B6_HASH,status:'ended',registration_complete:true,items:[{id:'rank',original:'最大生命值提升。',importance:'core',state:'completed',
            locations:[{start:1,end:9,offset_unit:'unicode_codepoints'}],ranking_mentions:[{text:'最',category:'non_group_usage'}],
            results:[{execution_status:'completed',verdict:'issue',risk:'low',reason:'主次分类错误',classification_checks:[{mention_id:'r',verdict:'incorrect',reason:'分类不符'}]}]}]}};
        PostwriteReview.renderTargetMarkdown(content,current.reportMd,text=>'<p>'+text+'</p>');renderPostwriteAudit(current);
        model=PostwriteReview.build(current);await PostwriteReview.decorateTarget(content,model,()=>{});
        check(document.querySelector('#report-postwrite-audit').textContent.includes('主次分类错误'),'ranking classification issue remains visible');
        check(model.issues.length===1&&model.counts.low===1&&model.counts.high===0,'ranking issue keeps B risk without automatic high');
        check(model.issues[0].canLocate&&PostwriteReview.locate(content,model.issues[0]),'ranking issue locates after emoji');
        check(content.textContent===current.reportMd,'ranking review preserves body text');
    '''
    script=script.replace('B6_HASH',json.dumps(fingerprint('🎮最大生命值提升。')))
    marker='window.M1_DOM_RESULT={passed:true,checks};'
    if html.count(marker)!=1:raise ValueError('browser completion point not unique')
    page.write_text(html.replace(marker,script+marker),encoding='utf-8')
    return result
