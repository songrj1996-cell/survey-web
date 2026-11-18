"""MODE-OFF and PAUSE checks use persisted records and actual dispatch entrypoints."""
import asyncio
import ast
from copy import deepcopy
import importlib
import importlib.util
import json
import multiprocessing
import os
from pathlib import Path
import unittest
from unittest.mock import patch
import uuid

from fastapi import HTTPException
from app.core import config, security
from app.services import report_audit_jobs as jobs, report_history as history, report_versions as versions
from app.storage import report_audit_jobs as job_storage, report_postwrite_runs as run_storage, history as history_storage
from app.storage.report_postwrite_runs import RunStore
from tests import test_report_audit_m1_b3 as b3
from tests.test_report_audit_m1_b5 import response


ADMIN={'email':'admin@example.invalid','name':'合成管理员'}


def reload_pause(directory, output):
    from app.services.report_audit_control import pause_state
    with patch.object(config,'REPORT_AUDIT_CONTROL_DIR',directory,create=True):
        Path(output).write_text(json.dumps(pause_state(),ensure_ascii=False),encoding='utf-8')


def reload_recovery(history_file,data,output):
    with patch.object(history_storage,'HISTORY_FILE',history_file),patch.object(job_storage,'DATA_DIR',data), \
            patch.object(run_storage,'DATA_DIR',data),patch.object(config,'REPORT_AUDIT_TARGET_ENABLED',False), \
            patch.object(config,'REPORT_AUDIT_CAPABILITIES',b3.capabilities()),patch.object(config,'FEISHU_LOGIN_REQUIRED',False):
        asyncio.run(history.recover_pending_target_audits())
        rows=list(job_storage.JobStore().records())
        Path(output).write_text(json.dumps({'jobs':len(rows),'history':history_storage._load_history()},ensure_ascii=False),encoding='utf-8')


class W4Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        b3.ItemAcceptanceTests.setUp(self)
        for target,name,value in ((config,'REPORT_AUDIT_CONTROL_DIR',str(self.store.root.parent/'control')),
                                  (security,'FEISHU_ADMIN_EMAILS',{'admin@example.invalid'}),(security,'FEISHU_ALLOWED_EMAILS',set()),
                                  (security,'FEISHU_LOGIN_REQUIRED',False)):
            change=patch.object(target,name,value,create=True);change.start();self.addCleanup(change.stop)

    def control(self):
        self.assertIsNotNone(importlib.util.find_spec('app.services.report_audit_control'),'必须提供持久化的管理员核验暂停能力')
        return importlib.import_module('app.services.report_audit_control')

    def pause(self,value=True):
        return self.control().set_pause(ADMIN,paused=value,reason='合成验收暂停' if value else '合成验收恢复')

    def create(self,label='甲',claim=True):
        return b3.ItemAcceptanceTests.create(self,'# 报告'+label+'\n\nR2认为操作清楚。\n\nR2认为奖励可用。',claim=claim)

    async def prepared(self):
        body='# 报告\n\nR2认为操作清楚。\n\nR2认为奖励可用。'
        job,token,parent=b3.ItemAcceptanceTests.create(self,body)
        raw=b3.receipt(body);raw['items'][0]['gaps']=[{'gap_id':'G1','kind':'core_source_unclear','detail':'历史实际用据未明确'}]
        saved=await b3.ItemAcceptanceTests.step(self,job,token,parent,raw)
        self.assertTrue(saved['supplements']);self.assertTrue(saved['tasks'])
        return job,token,parent,saved

    async def collector(self,messages,**kwargs):
        self.sent.append(deepcopy(messages));call=uuid.uuid4().hex;event=kwargs['on_attempt_event']
        await event({'status':'started','call_id':call,'protocol':'messages'})
        await event({'status':'completed','call_id':call,'protocol':'messages','finish_reason':'end_turn','usage_complete':True,
            'usage':{'input_tokens':3,'output_tokens':2,'total_tokens':5}})
        value=jobs.registration_request_payload(messages,jobs.route_for('registration'))
        if 'tasks' in value:
            raw={'results':[response(t,t['task_snapshot_hash']) for t in value['tasks']]}
        elif 'supplement_id' in value:
            raw={'supplement_id':value['supplement_id'],'known_scope':value['known_scope'],
                'disclosure_status':'unavailable','unavailable_reason':'合成来源不可追溯'}
        else:
            value=jobs.decode_registration_context(value);body=value['readonly_report']
            raw=b3.receipt(body)
        return json.dumps(raw,ensure_ascii=False),kwargs['models'][0]

    async def test_PAUSE_01_each_real_C_A_B_entry_makes_no_new_dispatch(self):
        fresh,token,parent=self.create('登记');job,prepared_token,prepared_parent,saved=await self.prepared()
        self.pause();before={key:deepcopy(saved[key]) for key in ('ledger','calls','registration_item_budgets','attempt_budgets')}
        prior=len(self.sent)
        await jobs._registration_step(fresh['id'],token,parent,store=self.store,collect=self.collector,get_key=lambda _:'synthetic')
        key=next(iter(saved['supplements']))
        await jobs._supplement_step(job['id'],prepared_token,key,store=self.store,collect=self.collector,get_key=lambda _:'synthetic')
        ready=[t for t in saved['tasks'].values() if t['snapshot']['stage']=='meaning']
        batches,blocked=jobs.pack_tasks(ready,'B',saved['routes']['meaning']);self.assertTrue(batches)
        await jobs._b_step(job['id'],prepared_token,batches[0],store=self.store,collect=self.collector,get_key=lambda _:'synthetic')
        self.assertEqual(len(self.sent),prior)
        self.assertEqual(self.store.read(fresh['id'])['calls'],[])
        current=self.store.read(job['id'])
        self.assertEqual({key:current[key] for key in before},before)

    async def test_PAUSE_02_inflight_response_is_saved_after_pause(self):
        self.control()
        job,token,parent=self.create('在途');entered=asyncio.Event();release=asyncio.Event()
        async def collect(*args,**kwargs):
            entered.set();await release.wait()
            return await self.collector(*args,**kwargs)
        work=asyncio.create_task(jobs._registration_step(job['id'],token,parent,store=self.store,collect=collect,get_key=lambda _:'synthetic'))
        await asyncio.wait_for(entered.wait(),5);self.pause();release.set();await asyncio.wait_for(work,10)
        current=self.store.read(job['id']);self.assertTrue(current['items'])
        self.assertEqual(len(current['calls']),1);self.assertEqual(len(current['ledger']),1)
        self.assertTrue(all(row['status']=='completed' for row in current['ledger']))

    async def test_PAUSE_03_pause_after_real_slot_acquisition_cannot_dispatch_or_charge(self):
        self.control()
        job,token,parent=self.create('槽位');entered=asyncio.Event();release=asyncio.Event();native=jobs._platform_slot
        async def slot(*args,**kwargs):
            value=await native(*args,**kwargs);entered.set();await release.wait();return value
        with patch.object(jobs,'_platform_slot',side_effect=slot):
            work=asyncio.create_task(jobs._registration_step(job['id'],token,parent,store=self.store,collect=self.collector,get_key=lambda _:'synthetic'))
            await asyncio.wait_for(entered.wait(),5);self.pause();release.set();await asyncio.wait_for(work,10)
        current=self.store.read(job['id']);self.assertEqual(self.sent,[])
        self.assertEqual(current['calls'],[]);self.assertEqual(current['ledger'],[])
        self.assertTrue(all(row['total_attempts']==0 for row in current['registration_item_budgets'].values()))

    async def test_PAUSE_03_multiple_actual_slot_waiters_cannot_cross_the_pause(self):
        self.control()
        first,token_a,parent_a=self.create('竞争甲');second,token_b,parent_b=self.create('竞争乙')
        entered=asyncio.Event();release=asyncio.Event();native=jobs._platform_slot
        async def slot(*args,**kwargs):
            value=await native(*args,**kwargs);entered.set();await release.wait();return value
        with patch.object(config,'REPORT_AUDIT_GLOBAL_CONCURRENCY',1),patch.object(jobs,'_platform_slot',side_effect=slot):
            one=asyncio.create_task(jobs._registration_step(first['id'],token_a,parent_a,store=self.store,collect=self.collector,get_key=lambda _:'synthetic'))
            await asyncio.wait_for(entered.wait(),5)
            two=asyncio.create_task(jobs._registration_step(second['id'],token_b,parent_b,store=self.store,collect=self.collector,get_key=lambda _:'synthetic'))
            for _ in range(100):
                if self.store.read(jobs._SLOTS_ID)['waiting']:break
                await asyncio.sleep(.01)
            self.assertTrue(self.store.read(jobs._SLOTS_ID)['waiting'])
            self.pause();release.set();await asyncio.wait_for(asyncio.gather(one,two),10)
        self.assertEqual(self.sent,[])
        for item in (first,second):
            saved=self.store.read(item['id']);self.assertEqual(saved['calls'],[]);self.assertEqual(saved['ledger'],[])
        slots=self.store.read(jobs._SLOTS_ID);self.assertEqual(slots['slots'],{});self.assertEqual(slots['waiting'],[])

    def test_PAUSE_04_actual_process_reload_keeps_saved_pause(self):
        original=self.pause();output=self.store.root.parent/'pause-reloaded.json'
        process=multiprocessing.get_context('spawn').Process(target=reload_pause,args=(config.REPORT_AUDIT_CONTROL_DIR,str(output)))
        process.start();process.join(30);self.assertEqual(process.exitcode,0)
        self.assertEqual(json.loads(output.read_text('utf-8')),original)

    def test_PAUSE_05_nonadmin_cannot_pause_or_resume_even_in_local_mode(self):
        control=self.control()
        for login in (None,{'email':'owner@example.invalid'},{'email':'survey@example.invalid','role':'developer'}):
            for paused in (False,True):
                with self.subTest(login=login,paused=paused):
                    with self.assertRaises(HTTPException) as caught:
                        control.set_pause(login,paused=paused,reason='合成操作')
                    self.assertEqual(caught.exception.status_code,403)
        first=self.pause();second=self.pause(False)
        self.assertEqual(second['change_version'],first['change_version']+1)
        self.assertTrue(second['changed_at'].endswith('+08:00'))
        self.assertEqual(second['operator']['owner_key'],'email:admin@example.invalid')
        self.assertTrue(second['reason'])

    async def test_PAUSE_06_resume_does_not_unlock_cancelled_blocked_or_completed_jobs(self):
        cancelled,_,_=self.create('取消',claim=False);blocked,_,_=self.create('阻塞',claim=False)
        completed,_,_=self.create('结束',claim=False);pending,_,_=self.create('等待',claim=False)
        jobs.stop_job(cancelled['id'],None,store=self.store)
        jobs._mutate(self.store,blocked['id'],lambda r:r.update(state='blocked',stop_requested=True,reason='凭证明确阻塞'))
        await jobs.run_job(completed['id'],store=self.store,collect=self.collector,get_key=lambda _:'synthetic')
        self.assertEqual(self.store.read(completed['id'])['state'],'ended')
        calls=deepcopy(self.store.read(completed['id'])['calls'])
        self.pause();self.pause(False)
        for job in (cancelled,blocked,completed):self.assertIsNone(jobs.claim_job(job['id'],store=self.store))
        self.assertIsNotNone(jobs.claim_job(pending['id'],store=self.store))
        self.assertEqual(self.store.read(completed['id'])['calls'],calls)

    async def test_PAUSE_07_paused_run_does_not_add_attempts_calls_or_failures(self):
        job,_,_=self.create('排队',claim=False);self.pause()
        await asyncio.wait_for(jobs.run_job(job['id'],store=self.store,collect=self.collector,get_key=lambda _:'synthetic'),5)
        current=self.store.read(job['id'])
        self.assertEqual(current['calls'],[]);self.assertEqual(current['ledger'],[])
        self.assertEqual(current['registration_item_budgets'],{})
        self.assertEqual(current['state'],'queued')
        self.assertTrue(all(row['state']=='queued' for row in current['registrations'].values()))

    async def test_PAUSE_07_legacy_protocol_also_stops_without_spending_quota(self):
        body='# 旧协议报告\n\nR2认为操作清楚。'
        job=jobs.create_job({'report_md':body,'input_snapshot':b3.frozen_fixture(),'version':1},history_id='synthetic-legacy-pause',
            login=None,prompts={'registration':'C','supplement':'A','verifier':'B'},writer_state={'draft':body,'calls':[]},store=self.store)
        token=jobs.claim_job(job['id'],store=self.store);parent=next(iter(job['registrations']));self.pause()
        await jobs._registration_step(job['id'],token,parent,store=self.store,collect=self.collector,get_key=lambda _:'synthetic')
        saved=self.store.read(job['id']);self.assertEqual(saved['protocol'],'postwrite-target-v1.2')
        self.assertEqual(saved['calls'],[]);self.assertEqual(saved['ledger'],[]);self.assertEqual(saved['attempt_budgets'],{})
        self.assertEqual(saved['registrations'][parent]['attempts'],0)

    async def test_waiting_retry_and_expired_lease_keep_their_original_attempts_while_paused(self):
        job,_,parent=self.create('重试交叉',claim=False)
        def waiting(row):
            row['registrations'][parent].update(state='waiting_retry',next_run_at=jobs._timestamp()+60,attempts=1,cycle_attempts=1)
            row['lease']={'token':'synthetic-expired','epoch':1,'expires_at':jobs._timestamp()-1}
        jobs._mutate(self.store,job['id'],waiting);before=self.store.read(job['id']);self.pause()
        try:
            await asyncio.wait_for(jobs.run_job(job['id'],store=self.store,collect=self.collector,get_key=lambda _:'synthetic'),5)
        except TimeoutError:
            self.fail('已暂停的等待重试任务应立即返回，不应等到执行超时')
        saved=self.store.read(job['id']);self.assertEqual(saved['registrations'],before['registrations'])
        self.assertEqual(saved['lease'],before['lease']);self.assertEqual(saved['calls'],[]);self.assertEqual(self.sent,[])
        self.pause(False);token=jobs.claim_job(job['id'],store=self.store)
        self.assertIsNotNone(token);self.assertIsNone(jobs.claim_job(job['id'],store=self.store))
        self.assertEqual(self.store.read(job['id'])['registrations'],before['registrations'])

    def test_admin_CAS_and_unconditional_serial_updates_never_lose_a_version(self):
        from concurrent.futures import ThreadPoolExecutor
        control=self.control();first=self.pause()
        control.set_pause(ADMIN,paused=False,reason='合成恢复',expected_version=first['change_version'])
        with self.assertRaisesRegex(ValueError,'已更新'):
            control.set_pause(ADMIN,paused=True,reason='陈旧页面',expected_version=first['change_version'])
        before=control.pause_state()['change_version']
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda n:control.set_pause(ADMIN,paused=bool(n%2),reason='并发合成'+str(n)),range(6)))
        self.assertEqual(control.pause_state()['change_version'],before+6)
        self.assertEqual(len({r['change_version'] for r in results}),6)

    async def test_actual_ASGI_admin_control_read_patch_and_CAS_permissions(self):
        import httpx
        from fastapi import FastAPI
        from app.routers import settings_api
        from app.services import auth
        from unittest.mock import AsyncMock
        app=FastAPI();app.include_router(settings_api.router)
        with patch.object(auth,'_current_login',new=AsyncMock(return_value=ADMIN)):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://synthetic.invalid') as client:
                response=await client.get('/api/report-audit-control')
                self.assertEqual(response.status_code,200,'管理员应可读取独立暂停状态')
                self.assertFalse(response.json()['paused']);self.assertEqual(response.json()['change_version'],0)
                self.assertEqual(list(Path(config.REPORT_AUDIT_CONTROL_DIR).glob('*.json')),[],'读取不得保存默认值覆盖已有状态')
                saved=await client.patch('/api/report-audit-control',json={'paused':True,'reason':'合成暂停','expected_version':0})
                self.assertEqual(saved.status_code,200);self.assertEqual(saved.json()['change_version'],1)
                self.assertTrue(saved.json()['paused']);self.assertTrue(saved.json()['changed_at'].endswith('+08:00'))
                self.assertEqual(saved.json()['operator']['owner_key'],'email:admin@example.invalid')
                stale=await client.patch('/api/report-audit-control',json={'paused':False,'reason':'陈旧页面','expected_version':0})
                self.assertEqual(stale.status_code,409)
                self.assertTrue((await client.get('/api/report-audit-control')).json()['paused'])
        for login in (None,{'email':'owner@example.invalid'},{'email':'developer@example.invalid','role':'developer'}):
            with patch.object(auth,'_current_login',new=AsyncMock(return_value=login)):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://synthetic.invalid') as client:
                    self.assertEqual((await client.get('/api/report-audit-control')).status_code,403)
                    self.assertEqual((await client.patch('/api/report-audit-control',json={'paused':False,'reason':'合成恢复','expected_version':1})).status_code,403)

    def test_corrupt_pause_record_fails_closed_instead_of_reloading_unpaused_defaults(self):
        control=self.control();self.pause()
        from app.storage.report_audit_control import _store,CONTROL_ID
        store=_store();store.mutate(CONTROL_ID,lambda row:row.update(paused='false'))
        before=store.path(CONTROL_ID).read_bytes()
        with self.assertRaisesRegex(ValueError,'损坏'):control.pause_state()
        self.assertEqual(store.path(CONTROL_ID).read_bytes(),before)

    def test_offline_runner_forces_the_new_control_directory_inside_its_sandbox(self):
        from scripts.run_report_audit_offline_tests import SOURCE_REPO,ensure_offline_environment
        tree=ast.parse((SOURCE_REPO/'scripts/run_report_audit_offline_tests.py').read_text('utf-8'))
        fn=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='ensure_offline_environment')
        keys=[key.value for node in ast.walk(fn) if isinstance(node,ast.Dict) for key in node.keys if isinstance(key,ast.Constant)]
        self.assertIn('REPORT_AUDIT_CONTROL_DIR',keys,'新增持久目录也必须覆盖外部环境值，不能访问真实控制状态')
        self.assertIn('REPORT_AUDIT_CONTROL_DIR',os.environ)
        self.assertTrue(Path(os.environ['REPORT_AUDIT_CONTROL_DIR']).is_relative_to(ensure_offline_environment().root))

    async def test_MODE_OFF_01_existing_history_marker_recovers_once_after_create_publish_crash(self):
        history_path=self.store.root.parent/'history.json';data=self.store.root.parent/'recovery-data'
        body='# 合成报告\n\nR2认为操作清楚。';frozen=b3.frozen()
        with patch.object(config,'REPORT_AUDIT_TARGET_ENABLED',False),patch.object(history_storage,'HISTORY_FILE',str(history_path)), \
                patch.object(job_storage,'DATA_DIR',str(data)),patch.object(run_storage,'DATA_DIR',str(data)):
            from app.services.survey_service import _use_target_audit
            self.assertFalse(_use_target_audit({'mode':'standard','analysis_mode':'qualitative','report_mode':'insight'}))
            run_id=RunStore().create({'frozen':frozen},{'draft':body,'calls':[]})
            entry={'id':'synthetic-pending','mode':'standard','owner_key':'local:anonymous'}
            snapshot={'title':'合成报告','report_md':body,'input_snapshot':frozen,'report_mode':'insight',
                'report_audit':{'protocol':'postwrite-target-v1.3','status':'registration_pending','writer_run_id':run_id,
                    'body_hash':jobs.fingerprint(body),'target_prompts':{'registration':'C','supplement':'A','verifier':'B'}}}
            versions.append_report_version(entry,snapshot)
            unmarked={'id':'synthetic-unmarked','mode':'standard'}
            versions.append_report_version(unmarked,{'title':'无标记','report_md':body,'input_snapshot':frozen,'report_mode':'insight'})
            history_storage._save_history([entry,unmarked]);native=history.publish_target_audit_job;count=0
            async def publish(job):
                nonlocal count
                count+=1
                if count==1:raise OSError('synthetic crash after create, before publish')
                return await native(job)
            with patch.object(history,'publish_target_audit_job',side_effect=publish):
                await history.recover_pending_target_audits();self.assertEqual(len(list(job_storage.JobStore().records())),1)
                await history.recover_pending_target_audits();await history.recover_pending_target_audits()
            saved=history_storage._load_history();self.assertEqual(saved[0]['report_md'],body)
            self.assertTrue(saved[0]['report_versions'][0]['report_audit']['job_id'])
            self.assertNotIn('report_audit',saved[1]['report_versions'][0])
            records=list(job_storage.JobStore().records());self.assertEqual(len(records),1)
            self.assertEqual(records[0]['calls'],[]);self.assertEqual(records[0]['ledger'],[])
            output=self.store.root.parent/'recovery-reloaded.json'
            process=multiprocessing.get_context('spawn').Process(target=reload_recovery,args=(str(history_path),str(data),str(output)))
            process.start();process.join(30);self.assertEqual(process.exitcode,0)
            recovered=json.loads(output.read_text('utf-8'));self.assertEqual(recovered['jobs'],1)
            self.assertEqual(recovered['history'][0]['report_versions'][0]['report_audit']['job_id'],records[0]['id'])

    async def test_pause_does_not_change_or_block_the_first_writer_request(self):
        from app.services import report_postwrite_pipeline as pipeline
        frozen=b3.frozen();seen=[]
        async def capture(messages,**options):
            seen.append((deepcopy(messages),{key:options[key] for key in ('models','max_tokens','reasoning_effort','max_http_attempts')}))
            return '# 合成正文\n\nR002认为操作清楚。',config.LLM_POSTWRITE_MODEL
        baseline=await pipeline.write_target_body(frozen,prompts={'writer':'原样写作规则'},collect=capture)
        self.pause();paused=await pipeline.write_target_body(frozen,prompts={'writer':'原样写作规则'},collect=capture)
        self.assertEqual(len(seen),2);self.assertEqual(seen[0],seen[1]);self.assertEqual(baseline['draft'],paused['draft'])
        self.assertEqual(baseline['writer_request_hash'],paused['writer_request_hash'])
