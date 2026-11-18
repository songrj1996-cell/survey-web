"""REVISION-01/02/03: new jobs, immutable old inputs, explicit additive differences."""
import asyncio
from copy import deepcopy
import hashlib
import importlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

from fastapi import HTTPException
from app.core import config, security
from app.services import report_audit_jobs as jobs, report_history as history, report_versions as versions
from app.storage import history as history_storage
from tests import test_report_audit_m1_b3 as b3, test_report_audit_m1_b5 as b5


ADMIN={'email':'admin@example.invalid','name':'合成管理员'}


class W3Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        b3.ItemAcceptanceTests.setUp(self)
        for target,name,value in ((config,'REPORT_AUDIT_REVISIONS_DIR',str(self.store.root.parent/'revisions')),
            (history_storage,'HISTORY_FILE',str(self.store.root.parent/'history.json')),
            (security,'FEISHU_ADMIN_EMAILS',{'admin@example.invalid'}),(security,'FEISHU_ALLOWED_EMAILS',set()),
            (security,'FEISHU_LOGIN_REQUIRED',False)):
            change=patch.object(target,name,value,create=True);change.start();self.addCleanup(change.stop)

    def service(self):
        self.assertIsNotNone(importlib.util.find_spec('app.services.report_audit_revisions'),'必须提供独立且受权限保护的核验修订')
        return importlib.import_module('app.services.report_audit_revisions')

    async def source(self,legacy=False,linked=False):
        body='# 报告\n\n'+('R2认为操作清楚。' if legacy else 'R006认为操作清楚。')
        if linked:body+='\n\nR007认为奖励可用。'
        frozen=b3.frozen_fixture() if legacy else b5.frozen()
        raw=b3.receipt(body) if legacy else b5.receipt(body)
        if not legacy:
            # Optional future fields were already supplied in the actual old C
            # receipt. Reuse is permitted only when target fields are complete.
            for item in raw['items']:item['ranking_mentions']=[]
        if linked:raw['items'][1]['supports_core_ids']=['C1']
        snapshot={'report_md':body,'input_snapshot':frozen,'version':1,'title':'报告','report_mode':'insight',
            'report_audit':{'protocol':'postwrite-target-v1.2' if legacy else 'postwrite-target-v1.3'}}
        job=jobs.create_job(snapshot,history_id='synthetic-revision',login=ADMIN,prompts={'registration':'C','supplement':'A','verifier':'B'},
            writer_state={'draft':body,'calls':[]},store=self.store)
        snapshot['report_audit']['job_id']=job['id']
        entry={'id':'synthetic-revision','mode':'standard','owner_key':job['owner_key'],'owner_email':ADMIN['email']}
        versions.append_report_version(entry,snapshot);history_storage._save_history([entry])
        async def collect(messages,**kwargs):
            event=kwargs['on_attempt_event'];call=uuid.uuid4().hex
            await event({'status':'started','call_id':call,'protocol':'messages'})
            await event({'status':'completed','call_id':call,'protocol':'messages','finish_reason':'end_turn','usage_complete':True,
                'usage':{'input_tokens':3,'output_tokens':2,'total_tokens':5}})
            content=messages[1]['content'];payload=json.loads(''.join(p['text'] for p in content) if isinstance(content,list) else content)
            value={'results':[b5.response(t,t['task_snapshot_hash']) for t in payload['tasks']]} if 'tasks' in payload else raw
            return json.dumps(value,ensure_ascii=False),kwargs['models'][0]
        await jobs.run_job(job['id'],store=self.store,collect=collect,get_key=lambda _:'synthetic')
        return self.store.read(job['id'])

    def request(self,source,mode='reuse',changes=None):
        return SimpleNamespace(history_id='synthetic-revision',version=1,target_rule_version='target-rules-v1.3.5',
            defect_id='SYNTHETIC-DEFECT',reason='合成平台缺陷修订验收',affected_item_ids=list(source['items']),
            registration_mode=mode,changes=changes or [])

    def create(self,source,request=None,login=ADMIN):
        service=self.service()
        with patch.object(jobs,'_require_binding',history.require_target_audit_binding):
            return service.create_revision(source['id'],login,request or self.request(source),jobs_store=self.store)

    async def test_REVISION_01_reuse_has_new_job_empty_ledger_and_exact_original_inputs(self):
        source=await self.source();old=self.store.path(source['id']).read_bytes()
        result=self.create(source);audit=result['audit'];record=result['revision'];new=self.store.read(audit['job_id'])
        self.assertNotEqual(new['id'],source['id']);self.assertEqual(new['ledger'],[]);self.assertEqual(new['calls'],[])
        self.assertEqual(new['body'],source['body']);self.assertEqual(new['frozen']['postwrite_packet'],source['frozen']['postwrite_packet'])
        self.assertEqual(new['locator']['audit_revision_id'],record['id'])
        self.assertEqual(new['locator']['history_id'],source['locator']['history_id'])
        self.assertEqual(len(new['items']),len(source['items']))
        for item in new['items'].values():
            old_item=source['items'][item['revision_source_item_id']]
            for field in ('original','target','quantity','required_source_refs','source_records'):
                self.assertEqual(item.get(field),old_item.get(field),field)
        self.assertEqual(self.store.path(source['id']).read_bytes(),old)
        self.assertTrue(record['created_at'].endswith('+08:00'))
        self.assertEqual(record['initiated_by']['owner_key'],'email:admin@example.invalid')
        self.assertTrue(record['affected_task_ids']);self.assertEqual(record['target_rule_version'],'target-rules-v1.3.5')

    async def test_REVISION_01_each_required_field_is_rejected_without_creating_a_revision(self):
        source=await self.source()
        for field,value in (('history_id',''),('version',2),('defect_id',''),('reason',''),('target_rule_version',''),('affected_item_ids',[])):
            with self.subTest(field=field):
                request=self.request(source);setattr(request,field,value)
                with self.assertRaises((ValueError,HTTPException)):self.create(source,request)
        self.assertEqual(len([r for r in self.store.records() if r.get('record_type')=='job']),1)

    async def test_REVISION_02_owner_survey_developer_and_unlogged_requests_are_denied(self):
        source=await self.source()
        for login in (None,{'email':'owner@example.invalid'},{'email':'survey@example.invalid'},{'email':'developer@example.invalid','role':'developer'}):
            with self.subTest(login=login):
                with self.assertRaises(HTTPException) as caught:self.create(source,login=login)
                self.assertEqual(caught.exception.status_code,403)

    async def test_revision_idempotency_and_superseded_pointer_do_not_edit_old_job_bytes(self):
        source=await self.source();old=self.store.path(source['id']).read_bytes()
        results=[self.create(source) for _ in range(3)]
        self.assertEqual(len({r['revision']['id'] for r in results}),1)
        self.assertEqual(len({r['audit']['job_id'] for r in results}),1)
        self.assertEqual(len([r for r in self.store.records() if r.get('record_type')=='job']),2)
        self.assertEqual(self.store.path(source['id']).read_bytes(),old)
        entry=history_storage._load_history()[0];selected=versions.resolve_report_version(entry,1)
        self.assertEqual(selected['report_audit']['job_id'],source['id'])
        self.assertEqual(selected['audit_revision']['active_revision_id'],results[0]['revision']['id'])

    async def test_REVISION_03_no_difference_plan_and_changes_to_protected_fields_are_rejected(self):
        source=await self.source(legacy=True)
        with self.assertRaisesRegex(ValueError,'差异'):
            self.service().validate_difference_plan(source,'supplement_fields',[])
        with self.assertRaisesRegex(ValueError,'差异'):self.create(source,self.request(source,'supplement_fields'))
        key=next(iter(source['items']))
        for field in ('original','required_source_refs','quantity','group','comparison_targets'):
            request=self.request(source,'supplement_fields',[{'source_item_id':key,'field':field,'old_value':None,'new_value':{'state':'awaiting_C'},'reason':'合成变更'}])
            with self.subTest(field=field),self.assertRaises(ValueError):self.create(source,request)

    async def test_REVISION_03_legacy_upgrade_has_explicit_additions_and_keeps_original_packet(self):
        source=await self.source(legacy=True);key=next(iter(source['items']));old=self.store.path(source['id']).read_bytes()
        changes=[{'source_item_id':key,'field':field,'old_value':source['items'][key].get(field),
            'new_value':{'state':'awaiting_C'},'reason':'仅补新协议必填分类'} for field in ('numeric_mentions','quantifier_mentions','identity_mentions','ranking_mentions')]
        result=self.create(source,self.request(source,'supplement_fields',changes));new=self.store.read(result['audit']['job_id'])
        self.assertEqual(result['revision']['changes'],changes)
        self.assertEqual(new['frozen']['postwrite_packet'],source['frozen']['postwrite_packet'])
        self.assertEqual(new['body'],source['body']);self.assertEqual(new['ledger'],[])
        self.assertEqual(self.store.path(source['id']).read_bytes(),old)

    async def test_unknown_old_usage_stays_unknown_and_is_not_booked_as_new_calls(self):
        source=await self.source()
        def unknown(row):
            row['ledger'][0].update(status='unknown',usage_complete=False,usage=None)
        self.store.mutate(source['id'],unknown);source=self.store.read(source['id'])
        # Reuse needs an accepted C delivery proof; unknown transport must fail
        # closed instead of silently converting it into a fresh/zero-cost call.
        before=self.store.path(source['id']).read_bytes()
        try:result=self.create(source)
        except ValueError:result=None
        if result:self.assertEqual(self.store.read(result['audit']['job_id'])['ledger'],[])
        self.assertEqual(self.store.path(source['id']).read_bytes(),before)
        self.assertEqual(self.store.read(source['id'])['ledger'][0]['status'],'unknown')

    async def test_REVISION_02_admin_still_requires_the_original_history_owner_and_frozen_materials(self):
        source=await self.source();entry=history_storage._load_history()[0]
        entry['owner_key']='email:another@example.invalid';history_storage._save_history([entry])
        with self.assertRaises(HTTPException) as caught:self.create(source)
        self.assertEqual(caught.exception.status_code,404)
        self.assertEqual(len([row for row in self.store.records() if row.get('record_type')=='job']),1)

    async def test_old_lifetime_attempt_prefixes_are_not_reset_by_a_new_revision(self):
        source=await self.source();result=self.create(source);new=self.store.read(result['audit']['job_id'])
        for key,budget in source['registration_item_budgets'].items():
            self.assertEqual(new['registration_item_budgets'][key]['attempt_ids'],budget['attempt_ids'])
            self.assertEqual(new['registration_item_budgets'][key]['total_attempts'],budget['total_attempts'])
        self.assertEqual(new['calls'],[]);self.assertEqual(new['ledger'],[])

    async def test_reuse_keeps_original_B_material_from_declared_necessary_supports(self):
        source=await self.source(linked=True);old=self.store.path(source['id']).read_bytes()
        result=self.create(source);new=self.store.read(result['audit']['job_id'])
        first=next(item for item in source['items'].values() if item['item_id']=='C1')
        old_tasks=[task for task in source['tasks'].values() if task['snapshot']['item_id']==first['id'] and task['snapshot']['stage']=='meaning']
        new_first=next(item for item in new['items'].values() if item['revision_source_item_id']==first['id'])
        new_tasks=[task for task in new['tasks'].values() if task['snapshot']['item_id']==new_first['id'] and task['snapshot']['stage']=='meaning']
        expected={unit['ref'] for task in old_tasks for unit in task['snapshot']['sources']}
        self.assertEqual(expected,{'q1/r6','q1/r7'})
        self.assertEqual({unit['ref'] for task in new_tasks for unit in task['snapshot']['sources']},expected)
        reduced=deepcopy(new_tasks[0]);reduced['snapshot']['sources']=[unit for unit in reduced['snapshot']['sources'] if unit['ref']=='q1/r6']
        reduced['snapshot']['allowed_source_refs']=['q1/r6'];reduced['snapshot_hash']=jobs.fingerprint(reduced['snapshot'])
        with self.assertRaisesRegex(ValueError,'删减'):
            self.service().validate_revised_task(result['revision'],new_first,reduced)
        self.assertEqual(self.store.path(source['id']).read_bytes(),old)

    async def test_REVISION_03_actual_additive_C_receipt_is_traced_without_replacing_old_evidence(self):
        source=await self.source(legacy=True);key=next(iter(source['items']));old=self.store.path(source['id']).read_bytes()
        changes=[{'source_item_id':key,'field':field,'old_value':source['items'][key].get(field),
            'new_value':{'state':'awaiting_C'},'reason':'新协议只补分类'}
            for field in ('numeric_mentions','quantifier_mentions','identity_mentions','ranking_mentions')]
        result=self.create(source,self.request(source,'supplement_fields',changes));new=self.store.read(result['audit']['job_id'])
        record=result['revision'];parent=next(iter(new['registrations']));token=jobs.claim_job(new['id'],store=self.store)
        raw=b3.receipt(source['body']);template=self.service().revision_registration_rows(record,new['registrations'][parent]['owner_ids'])[0]['readonly_original']
        row=deepcopy(template);identity=b5.receipt(source['body'])['items'][0]['identity_mentions']
        row.update(numeric_mentions=[],
            quantifier_mentions=[],identity_mentions=identity,ranking_mentions=[])
        raw['items']=[row]
        saved=await b3.ItemAcceptanceTests.step(self,new,token,parent,raw)
        self.assertEqual(len(saved['items']),1,str(saved['registrations'][parent].get('previous')))
        revised=next(iter(saved['items'].values()));self.assertEqual(revised['revision_source_item_id'],key)
        self.assertEqual(revised['source_records'],source['items'][key]['source_records'])
        actual=saved.get('audit_revision_changes',[]);self.assertEqual({r['field'] for r in actual},set(rowkey['field'] for rowkey in changes))
        for difference in actual:
            self.assertEqual(difference['source_item_id'],key);self.assertEqual(difference['new_value'],revised[difference['field']])
            self.assertIn('source_task_ids',difference)
        self.assertTrue(saved['tasks'])
        for task in saved['tasks'].values():self.assertEqual(task['snapshot']['audit_revision_id'],record['id'])
        self.assertEqual(self.store.path(source['id']).read_bytes(),old)

    async def test_REVISION_03_registered_change_to_source_or_target_is_rejected_per_item(self):
        source=await self.source(legacy=True);key=next(iter(source['items']))
        changes=[{'source_item_id':key,'field':field,'old_value':source['items'][key].get(field),
            'new_value':{'state':'awaiting_C'},'reason':'只补分类'}
            for field in ('numeric_mentions','quantifier_mentions','identity_mentions','ranking_mentions')]
        result=self.create(source,self.request(source,'supplement_fields',changes));record=result['revision']
        original=deepcopy(source['items'][key]);original['revision_source_item_id']=key
        for field,value in (('target','替代判断'),('required_source_refs',['q1/r3']),('quantity',{'population':'answered'}),
                            ('original','替代原句'),('supports_core_ids',['another'])):
            candidate=deepcopy(original);candidate[field]=value
            with self.subTest(field=field),self.assertRaises(ValueError):self.service().validate_revision_item(record,candidate)

    async def test_missing_fields_cannot_be_added_as_empty_arrays_without_their_own_plan(self):
        source=await self.source(legacy=True);key=next(iter(source['items']));service=self.service()
        candidate=deepcopy(source['items'][key]);candidate.update(revision_source_item_id=key,numeric_mentions=[])
        with self.assertRaisesRegex(ValueError,'逐条差异'):
            service.validate_revision_item({'source_items':source['items'],'changes':[]},candidate)

    async def test_real_router_admin_guard_rejects_owner_developer_and_local_requests(self):
        from app.routers import survey
        from app.services import auth
        from unittest.mock import AsyncMock
        self.assertTrue(hasattr(survey,'create_target_audit_revision'),'管理员修订接口必须由服务端控制权限')
        for login in (None,{'email':'owner@example.invalid'},{'email':'developer@example.invalid','role':'developer'}):
            with patch.object(auth,'_current_login',new=AsyncMock(return_value=login)):
                with self.subTest(login=login),self.assertRaises(HTTPException) as caught:
                    await survey.create_target_audit_revision('synthetic',None,None)
                self.assertEqual(caught.exception.status_code,403)

    async def test_real_ASGI_revision_route_is_available_and_nonadmin_posts_are_denied(self):
        import httpx
        from fastapi import FastAPI
        from app.routers import survey
        from app.services import auth
        from app.storage import report_audit_jobs as storage
        from unittest.mock import AsyncMock
        self.store=storage.JobStore(self.store.root.parent/'report_audit_jobs')
        source=await self.source();app=FastAPI();app.include_router(survey.router)
        with patch.object(storage,'DATA_DIR',str(self.store.root.parent)), \
                patch.object(survey,'_current_login',new=AsyncMock(return_value=ADMIN)), \
                patch.object(auth,'_current_login',new=AsyncMock(return_value=ADMIN)):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://synthetic.invalid') as client:
                response=await client.get('/api/report-audit/'+source['id']+'/revisions')
                self.assertEqual(response.status_code,200,'管理员应可读取已授权版本的修订列表')
                self.assertEqual(response.json()['original_audit']['job_id'],source['id'])
                self.assertTrue(response.json()['can_create'])
                self.assertEqual(response.json()['revisions'],[])
        for login in (None,{'email':'owner@example.invalid'},{'email':'developer@example.invalid','role':'developer'}):
            with patch.object(survey,'_current_login',new=AsyncMock(return_value=login)), \
                    patch.object(auth,'_current_login',new=AsyncMock(return_value=login)):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://synthetic.invalid') as client:
                    response=await client.post('/api/report-audit/'+source['id']+'/revisions',json=vars(self.request(source)))
                    self.assertEqual(response.status_code,403)

    async def test_revision_store_rejects_immutable_plan_replacement_without_writing(self):
        source=await self.source();created=self.create(source)
        from app.storage.report_audit_revisions import AuditRevisionStore
        store=AuditRevisionStore();identifier=created['revision']['id'];before=store.path(identifier).read_bytes()
        with self.assertRaisesRegex(ValueError,'原始快照'):
            store.mutate(identifier,lambda row:row.update(reason='替换原已保存计划原因'))
        self.assertEqual(store.path(identifier).read_bytes(),before)

    async def test_new_revision_real_dispatch_still_requires_its_original_owner_credential(self):
        source=await self.source();result=self.create(source);before=self.store.path(source['id']).read_bytes()
        def denied(_):raise HTTPException(403,'synthetic missing owner credential')
        with patch.object(jobs,'_require_binding',history.require_target_audit_binding):
            await jobs.run_job(result['audit']['job_id'],store=self.store,collect=lambda *a,**kw:self.fail('不得绕过原凭证派发'),get_key=denied)
        new=self.store.read(result['audit']['job_id'])
        self.assertEqual(new['state'],'blocked');self.assertEqual(new['calls'],[]);self.assertEqual(new['ledger'],[])
        self.assertEqual(self.store.path(source['id']).read_bytes(),before)

    async def test_revision_pointer_and_saved_original_writer_survive_a_native_version_reload(self):
        source=await self.source();result=self.create(source);new=self.store.read(result['audit']['job_id'])
        reloaded=history_storage._load_history()[0];selected=versions.resolve_report_version(reloaded,1)
        self.assertEqual(selected['input_snapshot'],source['frozen'])
        self.assertEqual(selected['report_audit']['job_id'],source['id'])
        self.assertEqual(history.require_target_audit_binding(new,ADMIN)['audit_revision']['active_revision_id'],result['revision']['id'])
        # Publishing an old revision must never make it the new default again.
        record=result['revision'];second=deepcopy(record);second['id']='a'*32;second['job_id']='b'*32;second['defect_id']='SYNTHETIC-SECOND'
        pointer_job=deepcopy(new);pointer_job['id']=second['job_id'];pointer_job['locator']['audit_revision_id']=second['id']
        history.attach_target_audit_revision(pointer_job,second)
        history.attach_target_audit_revision(new,record)
        selected=versions.resolve_report_version(history_storage._load_history()[0],1)
        self.assertEqual(selected['audit_revision']['active_revision_id'],second['id'])
        self.assertEqual(selected['report_audit']['job_id'],source['id'])
