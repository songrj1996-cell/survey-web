"""Administrator-only audit revisions; original bodies, materials and jobs stay read-only."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from app.core.security import _is_admin, _owner_from_login
from app.services.report_postwrite_inputs import fingerprint, target_rule_contract, target_rule_descriptor
from app.storage.report_audit_revisions import AuditRevisionStore


_FIXED_ITEM_FIELDS = ('item_id','original','original_span','locations','fragment_ids','target','kind','importance','business_role',
    'supports_core_ids','source_records','required_source_refs','required_checks','verification_notes','quantity',
    'comparison_targets','platform_bounded_scope_material','category_label','population_id',
    'original_citations','report_internal_links','gaps','context_complete','required_context_fragment_ids')
_ADDITIVE_FIELDS = ('numeric_mentions','quantifier_mentions','identity_mentions','ranking_mentions')


def _administrator(login):
    if not _is_admin(login):
        raise HTTPException(403,'仅管理员可以发起平台缺陷修订核验')


def _source_item_key(item):
    # C local IDs may repeat across batches. The supplied old-item reference
    # must name a stable platform item, then every protected field is checked.
    return str(item.get('revision_source_item_id') or item.get('id') or '')


def validate_difference_plan(source, mode, changes):
    if mode not in {'reuse','supplement_fields'}:
        raise ValueError('未知核验修订方式')
    if not isinstance(changes,list):
        raise ValueError('修订差异必须逐条登记')
    items=source['items']
    if mode == 'reuse':
        if changes:
            raise ValueError('机械沿用不得夹带重新登记差异')
        return []
    if not changes:
        raise ValueError('重新登记必须有逐条差异记录')
    seen=set();validated=[]
    for change in changes:
        if not isinstance(change,dict):raise ValueError('修订差异记录格式无效')
        identity,field=change.get('source_item_id'),change.get('field')
        item=items.get(identity)
        if not item or field not in _ADDITIVE_FIELDS or (identity,field) in seen:
            raise ValueError('修订仅允许为指定旧条目补登记新分类字段')
        if field in item and item[field] not in (None,[]):
            raise ValueError('补字段修订不得替换已有非空分类或来源')
        if change.get('old_value') != item.get(field) or not str(change.get('reason') or '').strip():
            raise ValueError('差异旧值或原因与原任务不一致')
        if change.get('new_value') != {'state':'awaiting_C'}:
            raise ValueError('缺字段登记先记录待补计划，不能预填模型结论')
        seen.add((identity,field));validated.append(deepcopy(change))
    return validated


def validate_revision_item(revision, candidate):
    """Check additions before any revised item is accepted or frozen."""
    original=revision['source_items'].get(_source_item_key(candidate))
    if original is None:
        raise ValueError('修订登记不得新增或换编号替代原核验条目')
    for field in _FIXED_ITEM_FIELDS:
        # Original C fields and normalized locations are checked independently;
        # absence does not permit a new value to replace an existing value.
        expected=original.get(field)
        if field == 'source_records':
            expected=[row for row in expected or [] if row.get('provenance')!='a_posthoc_supplement']
        if field in original and candidate.get(field) != expected:
            raise ValueError('修订不得改原句、材料、群体或核验范围：'+field)
    allowed={r['field'] for r in revision['changes'] if r['source_item_id']==_source_item_key(candidate)}
    for field in _ADDITIVE_FIELDS:
        if field not in allowed and ((field in candidate)!=(field in original) or candidate.get(field,[]) != original.get(field,[])):
            raise ValueError('分类变更不在已登记的逐条差异计划内：'+field)
        for mention in candidate.get(field,[]):
            if not isinstance(mention,dict):raise ValueError('修订分类记录格式错误')
            refs=mention.get('source_refs',[])
            if set(refs)-set(original.get('required_source_refs',[])):
                raise ValueError('补分类字段不得更换原指定来源')
            if field == 'ranking_mentions' and mention.get('category') == 'group_ranking':
                quantity=original.get('quantity')
                if not quantity:
                    raise ValueError('原任务没有冻结群体口径，修订不能借主次字段另造群体')
                for population in mention.get('comparison_populations',[]):
                    if any(population.get(key)!=quantity.get(key) for key in ('question_keys','population','group')):
                        raise ValueError('修订主次比较不得改变原题目、群体或条件')
    return original


def validate_revised_task(record, item, task):
    """Admission may add a rule check, never expand or narrow old evidence."""
    original=record['source_items'].get(item.get('revision_source_item_id'))
    if original is None:raise ValueError('修订子任务缺原条目映射')
    snapshot=task['snapshot']
    source_units={unit['ref']:unit for unit in record['source_frozen']['postwrite_packet']['source_units']}
    allowed=set(original.get('required_source_refs',[]))
    original_tasks=[task['snapshot'] for task in record['source_job_snapshot']['tasks'].values()
                    if task['snapshot']['item_id']==original['id']]
    allowed.update(unit['ref'] for task in original_tasks for unit in task['sources'])
    # Metadata/question definitions are fixed source records too. The native
    # source pool is authoritative; no model-supplied text is substituted.
    from app.services.report_audit_registration import registration_sources
    source_units.update({unit['ref']:unit for unit in registration_sources(record['source_frozen']['postwrite_packet'])})
    if any(unit.get('ref') not in allowed or source_units.get(unit['ref'])!=unit for unit in snapshot['sources']):
        raise ValueError('修订子任务改变原指定材料，拒绝交付')
    old_meaning=[task for task in original_tasks if task['stage']=='meaning']
    if snapshot['stage']=='meaning' and old_meaning:
        expected={unit['ref'] for task in old_meaning for unit in task['sources']}
        if {unit['ref'] for unit in snapshot['sources']}!=expected:
            raise ValueError('修订不得删减原原意任务的指定材料或必要支撑')
    if snapshot.get('quantity') is not None and snapshot.get('quantity')!=original.get('quantity'):
        raise ValueError('修订子任务改变原数量或群体口径')
    if snapshot.get('stage')=='scope':
        from app.services.report_audit_results import quantity_scope
        players,_=quantity_scope(original['quantity'],record['source_frozen']['postwrite_packet'])
        if snapshot.get('expected_population')!=players or not set(snapshot['players'])<=set(players):
            raise ValueError('修订范围子任务缩小或改变原群体')


def revision_registration_rows(record, owner_ids):
    """Immutable templates, supplied ready-made; C only fills approved fields."""
    output=[]
    for identity,item in record['source_items'].items():
        if not set(item['fragment_ids']).intersection(owner_ids):continue
        template={key:deepcopy(item[key]) for key in (*_FIXED_ITEM_FIELDS,*_ADDITIVE_FIELDS) if key in item}
        template['source_records']=[row for row in template.get('source_records',[]) if row.get('provenance')!='a_posthoc_supplement']
        template['revision_source_item_id']=identity
        template['registration_contract']=item.get('registration_contract')
        output.append({'source_item_id':identity,'readonly_original':template,
            'allowed_additions':[deepcopy(row) for row in record['changes'] if row['source_item_id']==identity]})
    return output


def record_actual_changes(record, candidate):
    """Store actual new values beside the pre-dispatch plan, never replace it."""
    identity=_source_item_key(candidate)
    validate_revision_item(record,candidate)
    return [{'source_item_id':identity,'field':change['field'],'old_value':deepcopy(change['old_value']),
        'new_value':deepcopy(candidate.get(change['field'])),'reason':change['reason'],
        'source_task_ids':[key for key,task in record['source_job_snapshot']['tasks'].items()
                           if task['snapshot']['item_id']==identity]}
        for change in record['changes'] if change['source_item_id']==identity]


def prepare_reuse(record, source):
    """Validate existing C fields under new rules, without inventing a C call.

    The returned rows are mechanical imports with explicit old-delivery
    provenance. Their new ledger stays empty. Missing fields require the
    separately declared supplement-fields path instead.
    """
    from app.services import report_audit_jobs as jobs, report_audit_registration as registration
    from app.services.report_postwrite_inputs import validate_frozen
    jobs._guard(source)
    packet=validate_frozen(record['target_frozen'])
    descriptor=target_rule_descriptor(record['target_frozen']['target_protocol_contract'])
    contract=record['target_frozen']['target_protocol_contract']
    required=(['numeric_mentions','quantifier_mentions'] if contract.get('numeric_classification') else [])
    if contract.get('identity_registration'):required.append('identity_mentions')
    if contract.get('ranking_registration'):required.append('ranking_mentions')
    manifest=registration.registration_manifest(source['body'],protocol_contract=descriptor)
    expected={block['id'] for block in manifest['blocks']}
    if set(source['coverage'])!=expected or any(parent['state']!='completed' for parent in source['registrations'].values()):
        raise ValueError('原登记尚未齐备，机械修订不能把原缺口当作已完成登记')
    prepared={}
    for parent_id,parent in source['registrations'].items():
        originals=[item for item in source['items'].values() if item.get('registration_batch_id')==parent_id]
        raws=[]
        for original in originals:
            if any(not isinstance(original.get(field),list) for field in required):
                raise ValueError('原登记缺新协议字段，必须逐条登记差异后补字段，不能机械猜测')
            jobs._accepted_item_delivery(source,original)
            raw={key:deepcopy(original[key]) for key in (*_FIXED_ITEM_FIELDS,*_ADDITIVE_FIELDS) if key in original}
            raw['source_records']=[row for row in raw.get('source_records',[]) if row.get('provenance')!='a_posthoc_supplement']
            raw['revision_source_item_id']=original['id']
            raws.append(raw)
        payload={'registration_contract':registration.REGISTRATION_CONTRACT,'items':raws,
                 'coverage':[deepcopy(source['coverage'][key]) for key in parent['owner_ids']],
                 'context_requests':{}}
        checked=registration.validate_registration_items(payload,source['body'],parent['owner_ids'],packet,
            delivered_refs=[unit['ref'] for unit in registration.registration_sources(packet)],body_manifest=manifest,
            target_protocol='postwrite-target-v1.3',protocol_contract=descriptor)
        if checked['item_errors'] or checked['rejected_items'] or checked['readonly_rejections'] or len(checked['items'])!=len(originals):
            raise ValueError('原登记不能在新规则下机械沿用，需要明确差异计划：'+str(checked['item_errors'])[:500])
        for candidate in checked['items']:
            original=validate_revision_item(record,candidate)
            candidate['registration_identity_owner_ids']=deepcopy(parent['owner_ids'])
            candidate['revision_source_item_id']=original['id']
            candidate['source_records']=deepcopy(original['source_records'])
            candidate['a_supplements']=deepcopy(original.get('a_supplements',[]))
        prepared[parent_id]=checked
    return prepared


def revision_for_job(job, *, revisions_store=None):
    identifier=job.get('locator',{}).get('audit_revision_id')
    if not identifier:return None
    record=(revisions_store or AuditRevisionStore()).read(identifier)
    if (not record or record['source_body_hash']!=job['body_hash'] or record['target_frozen']!=job['frozen']
            or record['job_id'] not in (None,job['id'])):
        raise ValueError('修订记录与固定任务不一致')
    return record


def imported_delivery(job,item):
    """Resolve explicit provenance to the actual old C request/response proof."""
    from app.services import report_audit_jobs as jobs
    record=revision_for_job(job)
    if not record or record['registration_mode']!='reuse':
        raise ValueError('任务没有可机械沿用的历史交付来源')
    source=record['source_job_snapshot'];original=record['source_items'].get(item.get('revision_source_item_id'))
    if original is None:raise ValueError('机械沿用条目没有原条目映射')
    # Import validation compares C-owned fields; A's exact saved records remain
    # attached on the server and are independently protected by the snapshot.
    candidate=deepcopy(item)
    candidate['source_records']=[row for row in candidate.get('source_records',[]) if row.get('provenance')!='a_posthoc_supplement']
    validate_revision_item(record,candidate)
    if item.get('source_records')!=original.get('source_records') or item.get('a_supplements',[])!=original.get('a_supplements',[]):
        raise ValueError('机械沿用的原A说明或来源记录发生变化')
    return jobs._accepted_item_delivery(source,original)


def imported_evidence(job,item):
    from app.services import report_audit_jobs as jobs
    record=revision_for_job(job);original=record['source_items'][item['revision_source_item_id']]
    source=record['source_job_snapshot'];parent=source['registrations'][original['registration_batch_id']]
    number=jobs._item_registration_revision(source,original)
    proof=deepcopy(parent.get('accepted_deliveries',{}).get(str(number)))
    if not proof:raise ValueError('原条目缺精确交付轮次，不能复用机械结果来源')
    return {**proof,'kind':'audit_revision_import','source_job_id':source['id'],'source_item_id':original['id']}


def inherit_lifetime_budgets(record, source, job):
    """A revision is not a way to reset an existing body's correction keys."""
    inherited=deepcopy(source.get('registration_item_budgets',{}))
    if not inherited:
        # Legacy whole-parent dispatches did not store per-item keys. Preserve
        # their actual logical attempts for overlapping old item/coverage
        # positions. New classification fields have their own new type keys.
        from app.services.report_audit_registration import registration_position
        blocks={block['id']:block for block in job['registration_manifest']['blocks']}
        for parent_id,parent in source['registrations'].items():
            attempts=list(dict.fromkeys(call['logical_id'] for call in source['calls']
                if call.get('collection')=='registrations' and call.get('parent_ids')==[parent_id]))
            positions=[position for position in job['registration_manifest']['positions']
                if position['block_id'] in parent['owner_ids'] and position['registration_type']=='coverage']
            for item in source['items'].values():
                if item.get('registration_batch_id')!=parent_id:continue
                for location in item['locations']:
                    for block_id in location['fragment_ids']:
                        block=blocks[block_id]
                        positions.append(registration_position(job['body'],block,max(block['start'],location['start']),
                            min(block['end'],location['end']),'item'))
            for position in positions:
                inherited[position['key']]={**deepcopy(position),'state':'resolved','total_attempts':len(attempts),
                    'attempt_ids':deepcopy(attempts),'reason':''}
    if record['registration_mode']=='supplement_fields':
        affected=[source['items'][key] for key in record['affected_item_ids']]
        for position in job['registration_manifest']['positions']:
            if position.get('automatic'):continue
            if any(location['start']<=position['start'] and location['end']>=position['end']
                   for item in affected for location in item['locations']):
                entry=inherited.setdefault(position['key'],{**deepcopy(position),'total_attempts':0,'attempt_ids':[]})
                entry.update(state='pending',reason='已批准修订仅补登记差异字段')
    return inherited


def initialize_revision_job(record, source, *, store, revisions_store):
    from app.services import report_audit_jobs as jobs
    from app.services import report_history as history
    prepared=prepare_reuse(record,source) if record['registration_mode']=='reuse' else None
    snapshot={'report_md':source['body'],'input_snapshot':record['target_frozen'],'version':record['version'],
        'report_audit':{'protocol':'postwrite-target-v1.3'},'audit_revision_id':record['id']}
    job=jobs.create_job(snapshot,history_id=record['history_id'],login=source['owner_login'],
        prompts=source['prompts'],writer_state={'draft':source['body'],'calls':[]},store=store)
    if job['id']==source['id'] or job['locator'].get('audit_revision_id')!=record['id']:
        raise ValueError('新修订任务没有独立身份，拒绝改写原任务')
    if job['routes']!=source['routes']:
        raise ValueError('当前路由与原任务不同；修订不能借此更换模型或参数')
    def initialize(current):
        if current.get('audit_revision_initialized'):return
        if current['calls'] or current['items'] or current['tasks']:
            raise ValueError('修订初始化前已出现执行记录，拒绝覆盖')
        parents={}
        for parent_id,old_parent in source['registrations'].items():
            parent={'id':parent_id,'owner_ids':deepcopy(old_parent['owner_ids']),'state':'queued',
                'cycle_attempts':0,'attempts':0,'requested':{},'previous':None,'revisions':[],
                'next_run_at':0,'material_delivery_policy':old_parent.get('material_delivery_policy',jobs.C_MATERIAL_DELIVERY_POLICY)}
            if prepared is not None:
                registered=deepcopy(prepared[parent_id]);parent['revisions']=[registered]
                parent['state']='completed'
                parent['accepted_deliveries']={'1':{'kind':'audit_revision_import','source_job_id':source['id'],
                    'audit_revision_id':record['id'],'accepted_registration_hash':fingerprint(registered)}}
                for item in registered['items']:
                    item.update(registration_batch_id=parent_id,registration_delivery_revision=1)
                    current['items'][item['id']]=deepcopy(item)
                parent['accepted_deliveries']['1']['accepted_registration_hash']=fingerprint(registered)
            parents[parent_id]=parent
        current['registrations']=parents
        current['registration_item_budgets']=inherit_lifetime_budgets(record,source,current)
        if prepared is not None:
            current['coverage']=deepcopy(source['coverage'])
            for item in current['items'].values():jobs._admit(current,item)
        else:
            # No old C/B result is copied into the new protocol. The immutable
            # old rows and allowed differences will be delivered to C ready to
            # copy; acceptance still uses the ordinary per-item validator.
            for parent in current['registrations'].values():
                parent['revision_templates']=revision_registration_rows(record,parent['owner_ids'])
        current['audit_revision_initialized']=True
    jobs._mutate(store,job['id'],initialize)
    revisions_store.mutate(record['id'],lambda row:row.update(job_id=job['id'],state='ready'))
    job=store.read(job['id'])
    history.attach_target_audit_revision(job,record)
    def activate(current):
        if current['state']=='revision_prepared':current.update(state='queued',reason='修订已固定并挂载，等待核验')
    jobs._mutate(store,job['id'],activate)
    job=store.read(job['id'])
    return {'revision':revisions_store.read(record['id']),'audit':jobs.job_view(job)}


def _identity_metadata(frozen, contract):
    value=deepcopy(frozen)
    labels={}
    for player in value['postwrite_packet']['players']:
        rows={u['source_row'] for u in value['postwrite_packet']['source_units'] if u['player']==player}
        if len(rows)!=1:raise ValueError('旧冻结素材缺唯一行号，不猜测修订身份映射')
        row=next(iter(rows))
        labels[player]={'source_row':row,'report_label':f'R{row:03d}'}
    value.update(writer_target_protocol='postwrite-target-v1.3',writer_label_contract='player-report-labels-v1',
        writer_player_labels=labels,writer_player_labels_fingerprint=fingerprint(labels),
        target_protocol_contract=deepcopy(contract),target_protocol_contract_hash=fingerprint(contract))
    # This is an independent audit-revision snapshot; original writer inputs
    # remain in source_frozen and were never regenerated with these rules.
    return value


def create_revision(source_job_id, login, request, *, jobs_store=None, revisions_store=None):
    _administrator(login)
    from app.services import report_audit_jobs as jobs
    from app.storage.report_audit_jobs import JobStore
    jobs_store=jobs_store or JobStore();revisions_store=revisions_store or AuditRevisionStore()
    source=jobs.authorize_job(source_job_id,login,write=True,store=jobs_store)
    authoritative=jobs._require_binding(source,login,write=True)
    if not isinstance(authoritative,dict):
        raise ValueError('修订缺原历史版本的权威冻结记录')
    if request.history_id != source['locator']['history_id'] or request.version != source['locator']['version']:
        raise ValueError('修订与所选历史条目或版本不一致')
    if any(not str(getattr(request,field,'') or '').strip() for field in ('defect_id','reason','target_rule_version')):
        raise ValueError('修订缺平台缺陷编号、原因或目标规则版本')
    if not request.affected_item_ids or set(request.affected_item_ids)-set(source['items']):
        raise ValueError('修订必须列明原任务内的受影响条目')
    changes=validate_difference_plan(source,request.registration_mode,request.changes)
    if any(row['source_item_id'] not in request.affected_item_ids for row in changes):
        raise ValueError('字段差异不属于声明的受影响条目范围')
    contract=target_rule_contract(request.target_rule_version)
    if request.registration_mode=='supplement_fields':
        required=(['numeric_mentions','quantifier_mentions'] if contract.get('numeric_classification') else [])
        if contract.get('identity_registration'):required.append('identity_mentions')
        if contract.get('ranking_registration'):required.append('ranking_mentions')
        planned={(row['source_item_id'],row['field']) for row in changes}
        for identity,item in source['items'].items():
            if any(not isinstance(item.get(field),list) and (identity,field) not in planned for field in required):
                raise ValueError('正文协议升级须逐条登记全部缺字段差异，不能补写未批准条目')
    from app.core import config
    from app.schemas.report_audit import TARGET_RULE_CONTRACTS
    versions=list(TARGET_RULE_CONTRACTS)
    source_version=(source.get('protocol_contract') or {}).get('version')
    if source_version in versions and versions.index(request.target_rule_version)<versions.index(source_version):
        raise ValueError('修订不能回退已发布规则以减少检查')
    target_features={'range_enabled':bool(contract.get('range_evaluation') and getattr(config,'REPORT_AUDIT_RANGE_ENABLED',False))}
    source_features={'range_enabled':bool(source.get('audit_features',{}).get('range_enabled',False))}
    if source.get('protocol_contract') == target_rule_descriptor(contract) and source_features==target_features:
        raise ValueError('目标协议规则与原任务相同，不创建无变化的修订')
    identity={'history_id':request.history_id,'version':request.version,'source_job_id':source_job_id,
        'target_rule_version':request.target_rule_version,'defect_id':request.defect_id.strip()}
    identifier=fingerprint(identity)[:32]
    original_items=deepcopy(source['items'])
    value={'record_type':'audit_revision',**identity,'owner_key':source['owner_key'],
        'previous_revision_id':source['locator'].get('audit_revision_id'),
        'created_at':datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='seconds'),
        'initiated_by':_owner_from_login(login),'reason':request.reason.strip(),
        'affected_item_ids':list(request.affected_item_ids),
        'affected_task_ids':sorted(key for key,task in source['tasks'].items() if task['snapshot']['item_id'] in request.affected_item_ids),
        'registration_mode':request.registration_mode,'changes':changes,
        'source_body_hash':source['body_hash'],'source_frozen_hash':fingerprint(source['frozen']),
        'source_frozen':deepcopy(source['frozen']),'source_items':original_items,'source_job_snapshot':deepcopy(source),
        'writer_frozen':deepcopy(authoritative['input_snapshot']),
        'writer_frozen_hash':fingerprint(authoritative['input_snapshot']),
        'target_frozen':_identity_metadata(source['frozen'],contract),'target_features':target_features,'state':'prepared','job_id':None}
    record,created=revisions_store.create(identifier,value)
    if not created:
        # Retried submits must neither alter their reason/difference plan nor
        # silently turn an already prepared revision into a different request.
        for key in ('owner_key','registration_mode','changes','affected_item_ids'):
            if record.get(key)!=value[key]:raise ValueError('同一幂等修订已存在，不得改写原申请')
    return initialize_revision_job(record,source,store=jobs_store,revisions_store=revisions_store)


def authorize_revision(revision_id, login, *, write=False, revisions_store=None, jobs_store=None):
    from app.services import report_audit_jobs as jobs
    record=(revisions_store or AuditRevisionStore()).read(revision_id)
    if not record:raise HTTPException(404,'核验修订不存在或无权访问')
    # No administrator shortcut for original report/material access.
    jobs.authorize_job(record['source_job_id'],login,write=write,store=jobs_store)
    if write:_administrator(login)
    return record


def list_revisions(source_job_id,login,*,jobs_store=None,revisions_store=None):
    from app.services import report_audit_jobs as jobs
    from app.storage.report_audit_jobs import JobStore
    jobs_store=jobs_store or JobStore();revisions_store=revisions_store or AuditRevisionStore()
    selected=jobs.authorize_job(source_job_id,login,store=jobs_store)
    rows=[]
    for candidate in revisions_store.records():
        if (candidate.get('history_id'),candidate.get('version'),candidate.get('owner_key')) != (
                selected['locator']['history_id'],selected['locator']['version'],selected['owner_key']):continue
        record=authorize_revision(candidate['id'],login,revisions_store=revisions_store,jobs_store=jobs_store)
        job=jobs_store.read(record.get('job_id')) if record.get('job_id') else None
        rows.append({key:deepcopy(record.get(key)) for key in ('id','source_job_id','target_rule_version','previous_revision_id',
            'created_at','initiated_by','defect_id','reason','affected_item_ids','affected_task_ids','registration_mode','changes','actual_changes','state','job_id')}
            | {'audit':jobs.job_view(job) if job else None})
        if job is not None:
            rows[-1]['actual_changes']=deepcopy(job.get('audit_revision_changes',[]))
    rows.sort(key=lambda row:(row['created_at'],row['id']))
    for row in rows:
        successors=[other['id'] for other in rows if other.get('previous_revision_id')==row['id']]
        row['superseded_by']=successors
    return rows
