"""Bounded, no-network checks for the approved offline smoke preparer."""
from copy import deepcopy
from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys
import unittest
import uuid
from scripts import replay_report_audit_smoke as smoke

RATES={'ordinary_input':'3.68','cache_write':'4.60','output':'18.40'}


class BudgetTests(unittest.TestCase):
    def test_all_six_worst_case_requests_reserve_957_below_ten(self):
        budget=smoke.BudgetGuard(RATES)
        costs=[budget.reserve(phase,250000) for phase in ('registration',)*3+('supplement',)+('meaning',)*2]
        self.assertEqual(costs,[Decimal('1.74')]*3+[Decimal('1.45')]*3)
        self.assertEqual(budget.reserved,Decimal('9.57'))
        with self.assertRaises(PermissionError):budget.reserve('meaning',1)

    def test_phase_limits_do_not_reset_when_other_phase_runs(self):
        budget=smoke.BudgetGuard(RATES);budget.reserve('supplement',1);budget.reserve('registration',1)
        with self.assertRaises(PermissionError):budget.reserve('supplement',1)
        self.assertEqual(budget.counts['supplement'],1)

    def test_budget_limit_rejects_before_incrementing_attempts(self):
        budget=smoke.BudgetGuard({'ordinary_input':'20','cache_write':'20','output':'40'})
        budget.reserve('registration',250000);before=budget.reserved
        with self.assertRaises(PermissionError):budget.reserve('registration',250000)
        self.assertEqual(budget.counts['registration'],1);self.assertEqual(budget.reserved,before)

    def test_unknown_usage_and_excess_usage_stop_all_new_calls_without_refund(self):
        for complete,within in ((False,True),(True,False)):
            with self.subTest(complete=complete,within=within):
                budget=smoke.BudgetGuard(RATES);before=budget.reserve('registration',1)
                budget.observe(usage_complete=complete,within_reserved_limits=within)
                with self.assertRaises(PermissionError):budget.reserve('meaning',1)
                self.assertEqual(budget.reserved,before)

    def test_invalid_rates_cannot_become_zero_or_discounted_reservations(self):
        for key in RATES:
            for value in ('0','-1','NaN','Infinity','unknown'):
                with self.subTest(key=key,value=value),self.assertRaises(ValueError):smoke.BudgetGuard({**RATES,key:value})

    def test_input_limit_scope_and_wrong_types_fail_closed(self):
        budget=smoke.BudgetGuard(RATES)
        for value in (250001,0,-1,True,'100'):
            with self.subTest(value=value),self.assertRaises(ValueError):budget.reserve('registration',value)
        with self.assertRaises(ValueError):budget.reserve('scope',1)
        self.assertEqual(sum(budget.counts.values()),0)


class MaterialTests(unittest.TestCase):
    def fixture(self):
        return {'player_report_labels':{'P00002':{'report_label':'R002'},'P00003':{'report_label':'R003'},'P00004':{'report_label':'R004'}},
            'players':['P00002','P00003','P00004'],'research_task':{'goal':'synthetic'},'statistics':{'N':3},'instruction':'old A only',
            'source_units':[{'ref':'q1/r2','player':'P00002','original':'完整甲'},
                {'ref':'q2/r2','player':'P00002','original':'跨题完整乙'},
                {'ref':'q1/r3','player':'P00003','original':'完整丙'},
                {'ref':'q1/r4','player':'P00004','original':'其他人不得冒充未提及'}]}

    def test_projection_retains_named_players_cross_question_answers_and_original_population(self):
        original=self.fixture();before=deepcopy(original)
        packet,players,labels=smoke.project_material(original,'R002与R003谈到体验。')
        self.assertEqual(players,['P00002','P00003']);self.assertEqual(len(packet['source_units']),3)
        self.assertEqual(packet['source_units'][:2],original['source_units'][:2]);self.assertEqual(original,before)
        self.assertEqual(packet['players'],original['players']);self.assertEqual(packet['statistics'],original['statistics'])
        self.assertIn('其他玩家材料未交付',packet['research_task']['_smoke_material_scope']['notice'])
        self.assertNotIn('instruction',packet)

    def test_unknown_identity_or_empty_source_stops_preparation(self):
        for body,packet in [('R999说话',self.fixture()),('R002说话',{**self.fixture(),'source_units':[]})]:
            with self.subTest(body=body),self.assertRaises(ValueError):smoke.project_material(packet,body)

    def test_excerpt_is_exact_contiguous_section_not_a_rewrite(self):
        report='# 报告'+chr(10)*2+'### 一'+chr(10)*2+'R002：完整句。'+chr(10)*2+'### 二'+chr(10)*2+'其他段。'
        body,span=smoke.excerpt_from_report(report,'### 一')
        self.assertEqual(body,report[span['start']:span['end']]);self.assertNotIn('其他段',body)
        with self.assertRaises(ValueError):smoke.excerpt_from_report(report+chr(10)+'### 一','### 一')

    def test_privacy_findings_identify_refs_without_copying_contact_values(self):
        found=smoke.privacy_findings([{'ref':'q1/r2','original':'synthetic@example.invalid Discord https://example.invalid @synthetic'}])
        self.assertTrue(found);self.assertTrue(all(x['source_ref']=='q1/r2' for x in found))
        self.assertNotIn('synthetic@example.invalid',json.dumps(found))

    def test_privacy_scan_also_checks_background_statistics_and_question_metadata(self):
        payload={'source_units':[{'original':'合成普通文本'}],'research_task':{'contact':'hidden@example.invalid'}}
        findings=smoke.full_payload_findings(payload)
        self.assertTrue(any(hit['kind']=='email' and hit['source_ref']=='$.research_task.contact' for hit in findings))
        self.assertNotIn('hidden@example.invalid',json.dumps(findings))
        encoded=smoke.full_payload_findings({'content':json.dumps(payload)})
        self.assertTrue(any(hit['source_ref']=='$.content(json).research_task.contact' for hit in encoded))


class OfflineBoundaryTests(unittest.TestCase):
    def test_live_function_rejects_even_an_old_or_forged_approval(self):
        with self.assertRaises(PermissionError):smoke.live_dispatch(approval={'approved':True,'budget_cap_usd':10})

    def test_live_cli_rejects_before_creating_run_directory(self):
        name='denied-'+uuid.uuid4().hex[:8]
        result=subprocess.run([sys.executable,'-B',str(Path(smoke.__file__)),'--live','--run-name',name],cwd=smoke.REPO,capture_output=True,text=True,encoding='utf-8')
        self.assertNotEqual(result.returncode,0);self.assertIn('PermissionError',result.stderr)
        self.assertIn('当前只批准离线准备',result.stderr);self.assertFalse((smoke.OUTPUT_BASE/name).exists())

    def test_outside_output_and_existing_run_rejected_before_app_import(self):
        with self.assertRaises(ValueError):smoke.configure_offline(smoke.REPO/'data/forbidden')
        smoke.OUTPUT_BASE.mkdir(parents=True,exist_ok=True)
        with self.assertRaises(ValueError):smoke.configure_offline(smoke.OUTPUT_BASE)

    def test_real_socket_connect_attempt_is_intercepted_before_network(self):
        self.probe('network','network_blocks')

    def test_outside_write_attempt_is_intercepted_before_file_creation(self):
        self.probe('outside-write','outside_write_blocks')

    def probe(self,kind,counter):
        name='probe-'+uuid.uuid4().hex[:8]
        result=subprocess.run([sys.executable,'-B',str(Path(smoke.__file__)),'--guard-probe',kind,'--run-name',name],cwd=smoke.REPO,capture_output=True,text=True,encoding='utf-8')
        self.assertEqual(result.returncode,0,result.stderr)
        evidence=json.loads((smoke.OUTPUT_BASE/name/'guard-probe.json').read_text('utf-8'))
        self.assertTrue(evidence['blocked']);self.assertEqual(evidence[counter],1)
        if kind=='outside-write':self.assertFalse((smoke.OUTPUT_BASE/'outside-probe.txt').exists())


class LiveGateTests(unittest.TestCase):
    def rates(self):
        return {p:({'ordinary_input':'3.68','cache_write':'4.60','output':'18.40'} if p=='supplement'
            else {'ordinary_input':'0.10','cache_write':'0.10','output':'0.50'}) for p in smoke.PHASES}

    def test_mixed_model_six_call_envelope_is_168_and_cannot_add_seventh(self):
        budget=smoke.LiveBudget(self.rates())
        for p in ('registration',)*3+('supplement',)+('meaning',)*2:budget.reserve(p,250000)
        self.assertEqual(budget.reserved,Decimal('1.68'))
        self.assertEqual(sum(budget.counts.values()),6)
        with self.assertRaises(PermissionError):budget.reserve('meaning',100)

    def test_sonnet_six_call_envelope_is_840_with_original_opus_supplement(self):
        rates={p:({'ordinary_input':'3.68','cache_write':'4.60','output':'18.40'} if p=='supplement'
            else {'ordinary_input':'4.60','cache_write':'4.60','output':'9.20'}) for p in smoke.PHASES}
        budget=smoke.LiveBudget(rates)
        costs=[budget.reserve(p,250000) for p in ('registration',)*3+('supplement',)+('meaning',)*2]
        self.assertEqual(costs,[Decimal('1.45')]*4+[Decimal('1.30')]*2)
        self.assertEqual(budget.reserved,Decimal('8.40'))
        with self.assertRaises(PermissionError):budget.reserve('registration',100)

    def test_live_phase_limit_and_stop_prevent_all_later_phases(self):
        budget=smoke.LiveBudget(self.rates());budget.reserve('supplement',1)
        with self.assertRaises(PermissionError):budget.reserve('supplement',1)
        with self.assertRaises(PermissionError):budget.reserve('registration',1)
        self.assertEqual(sum(budget.counts.values()),1)

    def test_live_unknown_or_excess_usage_retains_reservation_and_stops(self):
        budget=smoke.LiveBudget(self.rates());cost=budget.reserve('registration',1000)
        budget.stopped=True
        with self.assertRaises(PermissionError):budget.reserve('meaning',1000)
        self.assertEqual(budget.reserved,cost)

    def events(self):
        return [{'status':'started','call_id':'synthetic'},
            {'status':'completed','call_id':'synthetic','model':'gpt-6-luna-sub','protocol':'responses',
             'finish_reason':'completed','usage_complete':True,'usage':{'input_tokens':100,'output_tokens':20}}]

    def valid(self,events):return smoke.terminal_usage_valid(events,1000,16000,'gpt-6-luna-sub','responses')

    def test_terminal_gate_accepts_single_normal_complete_receipt(self):self.assertTrue(self.valid(self.events()))

    def test_sonnet_requires_messages_end_turn_not_responses_completed(self):
        events=self.events();events[-1].update(model='claude-sonnet-5-5',protocol='messages',finish_reason='end_turn')
        self.assertTrue(smoke.terminal_usage_valid(events,1000,16000,'claude-sonnet-5-5','messages'))
        events[-1]['finish_reason']='completed'
        self.assertFalse(smoke.terminal_usage_valid(events,1000,16000,'claude-sonnet-5-5','messages'))

    def test_terminal_gate_rejects_retry_fallback_unknown_truncation_and_wrong_model(self):
        for field,value in [('usage_complete',False),('finish_reason','max_output_tokens'),('status','failed'),
                            ('protocol','chat'),('model','unapproved-model'),('call_id','different')]:
            events=self.events();events[-1][field]=value
            with self.subTest(field=field):self.assertFalse(self.valid(events))
        for events in (self.events()[:1],self.events()+[self.events()[0]],self.events()+[self.events()[-1]]):
            self.assertFalse(self.valid(events))

    def test_terminal_gate_rejects_over_budget_input_output_and_cache_usage(self):
        for field,value in [('input_tokens',1001),('output_tokens',16001),('input_tokens',True),
                            ('cache_read_input_tokens',1000),('cache_creation_input_tokens',-1)]:
            events=self.events();events[-1]['usage'][field]=value
            with self.subTest(field=field):self.assertFalse(self.valid(events))

    def test_live_guard_blocks_other_hosts_ports_subprocess_and_outside_writes(self):
        root=smoke.OUTPUT_BASE/'synthetic-live-network-guard'
        guard=smoke.LiveGuard(root,(),'approved.invalid',{'192.0.2.1'})
        with self.assertRaises(PermissionError):guard.audit('socket.connect',(None,('192.0.2.1',443)))
        guard.allow_network=True
        guard.audit('socket.getaddrinfo',('approved.invalid',443))
        guard.audit('socket.connect',(None,('192.0.2.1',443)))
        for event,args in [('socket.getaddrinfo',('other.invalid',443)),('socket.connect',(None,('192.0.2.1',80))),
                           ('socket.connect',(None,('192.0.2.2',443))),('subprocess.Popen',('synthetic',)),
                           ('open',(str(smoke.REPO/'outside.txt'),'w',smoke.os.O_WRONLY))]:
            with self.subTest(event=event,args=args),self.assertRaises(PermissionError):guard.audit(event,args)

    def test_live_plan_rejects_non_isolated_path_before_loading_files(self):
        with self.assertRaises(PermissionError):smoke.validate_live_plan(smoke.REPO/'data','forged')


if __name__=='__main__':unittest.main()
