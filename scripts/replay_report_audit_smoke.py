"""Isolated report-audit smoke replay; live execution requires a frozen plan hash."""
from __future__ import annotations
import argparse
from copy import deepcopy
from decimal import Decimal, DecimalException, ROUND_CEILING
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid
import asyncio
from datetime import datetime, timezone
from urllib.parse import urlparse

REPO=Path(__file__).resolve().parents[1]
OUTPUT_BASE=REPO/'.verification/report-audit-smoke'
MAX_CALLS=6
CAP_USD=Decimal('10')
INPUT_RESERVE_LIMIT=250000
FRAMING_RESERVE=4096
PHASES={'registration':(3,32000),'supplement':(1,16000),'meaning':(2,16000)}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()


def file_sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path,value):
    Path(path).write_bytes(json.dumps(value,ensure_ascii=False,indent=2).encode('utf-8'))


def excerpt_from_report(report,heading):
    starts=[m for m in re.finditer(r'^#{1,6} .+$',report,re.M) if m.group()==heading]
    if len(starts)!=1:raise ValueError('所选小节标题必须唯一存在')
    start=starts[0].start();following=re.search(r'^#{1,6} ',report[starts[0].end():],re.M)
    end=starts[0].end()+following.start() if following else len(report)
    body=report[start:end].rstrip()
    if len(body)>2000:raise ValueError('冒烟小节超过2000字符，须重新确认范围')
    return body,{'start':start,'end':start+len(body),'offset_unit':'unicode_codepoints'}


def project_material(payload,body):
    labels=payload.get('player_report_labels')
    if not isinstance(labels,dict):raise ValueError('原写作请求缺平台标签表')
    named=set(re.findall(r'(?<![A-Za-z0-9])R[0-9]{3,}(?![0-9])',body))
    if not 1<=len(named)<=3:raise ValueError('小节必须涉及1至3位已知玩家')
    players={player for player,label in labels.items() if label.get('report_label') in named}
    if {labels[p]['report_label'] for p in players}!=named:raise ValueError('小节含无映射编号')
    packet={key:deepcopy(value) for key,value in payload.items() if key not in ('instruction','player_report_labels')}
    source_units=packet['source_units']
    packet['source_units']=[deepcopy(unit) for unit in source_units if unit['player'] in players]
    if {unit['player'] for unit in packet['source_units']}!=players:raise ValueError('所选玩家缺完整原答')
    # Preserve the original population/statistics. Availability is explicitly
    # partial; omitted people are not recoded as nonrespondents or negatives.
    task=packet.get('research_task')
    if not isinstance(task,dict):raise ValueError('原研究背景不是对象，需人工确认投影')
    task['_smoke_material_scope']={'kind':'individual_cases_only','included_players':sorted(players),
        'original_population_size':len(payload['players']),'original_source_count':len(source_units),
        'included_source_count':len(packet['source_units']),
        'notice':'仅提供本小节点名玩家的全部已有原答；其他玩家材料未交付，不表示未提及或反对。保留原全样本统计及分母，但本轮不作全体比例或主次范围判断；缺背景如实留缺口，不追加材料。'}
    return packet,sorted(players),deepcopy(labels)


def privacy_findings(units):
    patterns={'email':r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}',
        'phone_like':r'(?<![0-9])(?:\+?[0-9][0-9 ()-]{7,}[0-9])(?![0-9])',
        'url_or_handle':r'https?://[^\s]+|(?<!\w)@[A-Za-z0-9_]{3,}',
        'social_context':r'(?i)discord|whatsapp|telegram|wechat|微信|手机号|邮箱'}
    return [{'source_ref':u['ref'],'kind':kind,'match_count':len(matches)} for u in units
        for kind,pattern in patterns.items() if (matches:=list(re.finditer(pattern,str(u.get('original','')))))]


def full_payload_findings(value,path='$'):
    if isinstance(value,dict):
        return [hit for key,child in value.items() for hit in full_payload_findings(child,path+'.'+str(key))]
    if isinstance(value,list):
        return [hit for index,child in enumerate(value) for hit in full_payload_findings(child,path+'['+str(index)+']')]
    if isinstance(value,str):
        try:nested=json.loads(value)
        except (ValueError,TypeError):nested=None
        if isinstance(nested,(dict,list)):return full_payload_findings(nested,path+'(json)')
        return privacy_findings([{'ref':path,'original':value}])
    return []


class BudgetGuard:
    """Worst-case reservations stay charged; unknown usage stops all new calls."""
    def __init__(self,rates):
        try:values=[Decimal(str(rates[key])) for key in ('ordinary_input','cache_write','output')]
        except (DecimalException,KeyError,TypeError) as exc:raise ValueError('单价须为明确正数') from exc
        if any(not value.is_finite() or value<=0 for value in values):raise ValueError('单价须为明确正数')
        self.input_rate=max(values[:2]);self.output_rate=values[2]
        self.counts={phase:0 for phase in PHASES};self.reserved=Decimal('0');self.stopped=False

    def quote(self,phase,input_reserve):
        if phase not in PHASES:raise ValueError('未授权阶段')
        if type(input_reserve) is not int or not 0<input_reserve<=INPUT_RESERVE_LIMIT:raise ValueError('请求超过冒烟输入额度，不能裁剪后发送')
        return ((Decimal(input_reserve)*self.input_rate+Decimal(PHASES[phase][1])*self.output_rate)/Decimal(1000000)).quantize(Decimal('.01'),rounding=ROUND_CEILING)

    def reserve(self,phase,input_reserve):
        cost=self.quote(phase,input_reserve)
        if self.stopped or sum(self.counts.values())>=MAX_CALLS or self.counts[phase]>=PHASES[phase][0] or self.reserved+cost>CAP_USD:
            raise PermissionError('达到调用/阶段/费用额度，禁止新增请求')
        self.counts[phase]+=1;self.reserved+=cost
        return cost

    def observe(self,*,usage_complete,within_reserved_limits):
        if not usage_complete or not within_reserved_limits:self.stopped=True


def live_dispatch(*,run_dir=None,plan_sha=None,env_file=None,**kwargs):
    if not run_dir or not plan_sha or not env_file or kwargs:
        raise PermissionError('当前只批准离线准备的旧文件不能启用；须提供本轮冻结计划哈希和明确执行目录')
    root=Path(run_dir).resolve()
    plan=validate_live_plan(root,plan_sha)
    # Read only the existing connection configuration, before installing the
    # runtime guard. Never load business data or persist the credential.
    from dotenv import dotenv_values
    connection=dotenv_values(Path(env_file).resolve(strict=True),interpolate=False)
    key=os.environ.get('LLM_API_KEY') or connection.get('LLM_API_KEY')
    base=os.environ.get('LLM_API_BASE') or connection.get('LLM_API_BASE')
    if not key or str(base or '').rstrip('/')!=plan['gateway'].rstrip('/'):
        raise PermissionError('现有凭证或网关与批准计划不匹配；没有发送')
    if (root/'execution-started.json').exists():raise PermissionError('本轮已经启动，禁止重跑或自动续跑')
    import socket
    host=urlparse(plan['gateway']).hostname
    addresses={entry[4][0] for entry in socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)}
    return asyncio.run(execute_live(root,plan,key,addresses))


class OfflineGuard:
    def __init__(self,root,protected):
        self.root=Path(root).resolve();self.protected=protected;self.network_blocks=0;self.outside_write_blocks=0
    def audit(self,event,args):
        if event in ('socket.connect','socket.getaddrinfo','subprocess.Popen'):
            self.network_blocks+=1;raise PermissionError('离线准备禁止网络和子进程')
        targets=[]
        if event=='open':
            path,mode,flags=args
            if isinstance(path,int):return
            resolved=Path(os.fsdecode(path)).resolve()
            if any(resolved.is_relative_to(p) for p in self.protected) or (resolved.name=='.env' and not resolved.is_relative_to(self.root)):
                raise PermissionError('禁止读取真实data或外部.env')
            if flags & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND):targets=[path]
        elif event in ('os.mkdir','os.remove','os.rmdir'):targets=[args[0]]
        elif event in ('os.rename','os.link','os.symlink'):targets=list(args[:2])
        for path in targets:
            if isinstance(path,int):continue
            if not Path(os.fsdecode(path)).resolve().is_relative_to(self.root):
                self.outside_write_blocks+=1;raise PermissionError('离线产物只能写当前隔离目录')


def configure_offline(root,protected=()):
    if 'app.core.config' in sys.modules:raise RuntimeError('须先隔离，再导入业务配置')
    root=Path(root).resolve()
    if not root.is_relative_to(OUTPUT_BASE.resolve()) or root==OUTPUT_BASE.resolve():raise ValueError('输出必须是批准根内的独立运行目录')
    if root.exists():raise ValueError('不得复用或覆盖已有运行目录')
    root.mkdir(parents=True)
    data=root/'data';temporary=root/'tmp';data.mkdir();temporary.mkdir()
    os.environ.update(DATA_DIR=str(data),TMP=str(temporary),TEMP=str(temporary),TMPDIR=str(temporary),
        PYTHON_DOTENV_DISABLED='1',PYTHONDONTWRITEBYTECODE='1',LLM_API_KEY='',FEISHU_LOGIN_REQUIRED='false',
        INTERVIEW_V2_DATA_DIR=str(data/'interview_v2'),RESEARCH_ASSET_STORAGE_DIR=str(data/'research_assets'),
        LLM_MODEL_SETTINGS_FILE=str(data/'model_settings.json'),REPORT_AUDIT_CONTROL_DIR=str(data/'audit_control'),
        FEISHU_WIKI_AUTO_UPDATE_ENABLED='false',GOOGLE_FORMS_QUALITATIVE_ENABLED='false')
    sys.dont_write_bytecode=True
    guard=OfflineGuard(root,tuple(Path(p).resolve() for p in protected));sys.addaudithook(guard.audit)
    os.chdir(root);sys.path.insert(0,str(REPO))
    return guard


def prepare(source_run,heading,root,protected=(),baseline=None):
    source_run=Path(source_run).resolve()
    if '.verification' not in source_run.parts or 'data' in source_run.parts:raise ValueError('只读取已保存验收目录，不读取真实data')
    guard=configure_offline(root,protected);root=guard.root
    source_request=source_run/'request.json';source_report=source_run/'report.md'
    request=json.loads(source_request.read_text('utf-8'));report=source_report.read_text('utf-8')
    result=json.loads((source_run/'result.json').read_text('utf-8'))
    if result.get('success') is not True or result.get('finish_reason')!='end_turn' or result.get('http_attempts')!=1:
        raise ValueError('原A结果缺成功/正常结束/单次尝试证明')
    user=next(m['content'] for m in request['messages'] if m['role']=='user')
    if not isinstance(user,str):raise ValueError('原A用户消息格式变化，停止准备')
    payload=json.loads(user);body,span=excerpt_from_report(report,heading)
    packet,players,labels=project_material(payload,body)
    from app.services.report_postwrite_inputs import target_rule_contract,target_rule_descriptor,validate_frozen,target_protocol_options
    from app.services.report_audit_registration import fragments,registration_manifest
    from app.services.report_audit_packing import registration_request,measure,C_MATERIAL_DELIVERY_POLICY
    from app.services.report_audit_prompts import target_audit_prompts
    from app.storage import prompts as prompt_storage
    from app.storage import sessions
    sessions._SESSION_DIR=root/'data/sessions'
    contract=target_rule_contract();descriptor=target_rule_descriptor(contract)
    frozen={'report_engine':'postwrite-v1','postwrite_packet':packet,'packet_fingerprint':fingerprint(packet),
        'writer_target_protocol':'postwrite-target-v1.3','writer_label_contract':'player-report-labels-v1',
        'writer_player_labels':{p:{'source_row':int(p[1:]),'report_label':v['report_label']} for p,v in labels.items()}}
    frozen.update(writer_player_labels_fingerprint=fingerprint(frozen['writer_player_labels']),
        target_protocol_contract=contract,target_protocol_contract_hash=fingerprint(contract))
    validate_frozen(frozen)
    prompts=target_audit_prompts(descriptor)
    prior_plan=json.loads((source_run.parent/'plan.json').read_text('utf-8'))
    parameters=request['parameters']
    model=parameters['model'];reasoning=parameters['reasoning']
    gateway=prior_plan['gateway'];rates=prior_plan['rates_usd_per_million'];budget=BudgetGuard(rates)
    route={'model':model,'reasoning':reasoning,'protocol':'messages','context_tokens':1000000,
        'output_tokens':PHASES['registration'][1],'margin_tokens':131072,'counter':'utf8_bytes',
        'max_owner_fragments':20,'gateway_fingerprint':fingerprint(gateway),
        'calibration_id':'OFFLINE-PROPOSAL-NOT-LIVE-APPROVED'}
    owners=[p['id'] for p in fragments(body)]
    native=registration_request(body,owners,packet,prompts['registration'],route,delivery_policy=C_MATERIAL_DELIVERY_POLICY,
        body_manifest=registration_manifest(body,protocol_contract=descriptor),**target_protocol_options('postwrite-target-v1.3',descriptor))
    measured=measure(native['messages'],route)
    input_reserve=measured['input_upper_estimate']+FRAMING_RESERVE
    first_cost=budget.quote('registration',input_reserve)
    write_json(root/'initial-C-request.json',{'messages':native['messages'],'parameters':{
        'model':model,'reasoning_effort':reasoning,'max_tokens':PHASES['registration'][1],
        'max_http_attempts':1,'fallback':False,'protocol':'messages'},'input_reserve':input_reserve,'request_sha256':fingerprint(native['messages'])})
    write_json(root/'frozen.json',frozen);write_json(root/'prompts.json',prompts)
    (root/'report-excerpt.md').write_bytes(body.encode('utf-8'))
    write_json(root/'source-material.json',packet)
    findings=privacy_findings(packet['source_units'])
    privacy={'automated_findings':findings,'outbound_payload_findings':full_payload_findings(native['messages']),'human_review':'pending_user_confirmation','billing_confirmation':'pending',
        'prior_human_review_claimed':False,'note':'自动扫描及既有模型使用记录不等于本次人工隐私确认。只发送本次列明材料，禁止补取其他玩家资料。'}
    write_json(root/'privacy-review.json',privacy)
    envelopes=[]
    for phase,(count,output) in PHASES.items():
        envelopes.append({'phase':phase,'maximum_requests':count,'input_token_reserve_max':INPUT_RESERVE_LIMIT,
            'max_output_tokens':output,'reservation_each_usd':str(budget.quote(phase,INPUT_RESERVE_LIMIT)),
            'maximum_reserved_usd':str(budget.quote(phase,INPUT_RESERVE_LIMIT)*count),
            'initial_message_frozen':phase=='registration','all_messages_frozen':False,'dynamic_messages_note':'仅首个C正文已冻结；纠正/A补充/B依赖实际C结果，须仍限定本小节和当前来源清单，逐次留证和预留，不扩样本。'})
    total=sum(Decimal(row['maximum_reserved_usd']) for row in envelopes)
    if total>CAP_USD:raise ValueError('全阶段最坏预留超过10美元，须重新申请')
    evidence={'source_revision':baseline,'code_sha256':{path:file_sha(REPO/path) for path in ('scripts/replay_report_audit_smoke.py','tests/test_report_audit_smoke_guard.py','docs/report-audit-smoke-plan.md','app/services/report_audit_packing.py','app/services/report_audit_registration.py','app/services/report_audit_jobs.py','app/services/report_audit_prompts.py','app/services/report_postwrite_inputs.py')},'sample':'S003-run-1','source_run':str(source_run),'source_report_sha256':file_sha(source_report),
        'source_request_sha256':file_sha(source_request),'source_result_sha256':file_sha(source_run/'result.json'),
        'heading':heading,'excerpt_span':span,'excerpt_chars':len(body),'excerpt_sha256':file_sha(root/'report-excerpt.md'),
        'original_population':len(payload['players']),'selected_players':players,'report_labels':[labels[p]['report_label'] for p in players],
        'original_source_units':len(payload['source_units']),'included_source_units':len(packet['source_units']),
        'original_answers_unchanged':all(unit in payload['source_units'] for unit in packet['source_units']),
        'same_player_all_available_answers_retained':all([u for u in packet['source_units'] if u['player']==p]==[u for u in payload['source_units'] if u['player']==p] for p in players),
        'population_statistics_preserved':packet['players']==payload['players'] and packet['statistics']==payload['statistics'],
        'initial_C_delivery_mode':native['delivery_mode'],'initial_C_input_byte_measure':measured['input_upper_estimate'],
        'input_byte_proxy_is_not_billed_tokens':True,'initial_C_input_token_reserve':input_reserve,
        'initial_C_reserved_usd':str(first_cost),'native_capacity_measure':measured,
        'route_calibration_status':'proposal_only_not_verified_for_live','model':model,'reasoning':reasoning,'range_enabled':False,
        'budget_cap_usd':str(CAP_USD),'maximum_requests':MAX_CALLS,'per_phase_envelopes':envelopes,
        'worst_case_total_reserved_usd':str(total),'rates_used_usd_per_million':{'all_input_conservative':str(budget.input_rate),'output':str(budget.output_rate)},
        'rate_source':'Previously user-confirmed writer-trial plan; applicability and extra reasoning fees require confirmation before any live execution.',
        'first_A_requests':0,'real_generation_requests':0,'network_blocks':guard.network_blocks,'outside_write_blocks':guard.outside_write_blocks,
        'live_authorized':False,'live_executor_present':False,'outbound_privacy_finding_count':len(privacy['outbound_payload_findings']),'acceptance_scope':'small smoke only; no full-report or population-range quality claim',
        'review_required':['exact excerpt/source material','human privacy confirmation','billing applicability and separate fees','live route/calibration approval','explicit later live authorization']}
    write_json(root/'preparation.json',evidence)
    review=['# 待确认的冒烟输入与费用预留','',body,'',
        '仅供本地审阅；本次未发送任何素材。','',
        f"涉及{len(players)}位玩家、{len(packet['source_units'])}条完整已有原答；原总体{len(payload['players'])}人及统计保留，未交付他人原答不代表无人提及。",'',
        f"首个C预留${first_cost}，最多6请求总预留${total}，硬上限$10。输入按UTF-8字节加4096作保守token预留，并非实测token或账单。",'',
        'C输出上限32000，A补充/B为16000，均仅是隔离冒烟配置提案；没有修改写作参数或生产配置。','',
        '后续B/A内容依赖C实际返回，当前不是已知请求。范围仅限当前小节与来源，不追加材料、不自动换模型、不重写报告。','',
        '人工隐私确认、实际收费口径、路由校准及真实调用批准尚未完成；脚本当前拒绝所有--live。','',
        '完整首C还含研究背景、问卷定义和原全样本统计；完整待发送消息见同目录initial-C-request.json。', '',
        '全请求自动扫描命中'+str(len(privacy['outbound_payload_findings']))+'项，详见privacy-review.json；无命中不等于人工确认。', '',
        '## 完整原答对照']
    for player in players:
        review+=['','### '+labels[player]['report_label']]
        for unit in packet['source_units']:
            if unit['player']!=player:continue
            text=str(unit['original']).replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')
            review+=['',f"**{unit['ref']}** · {unit.get('question',{}).get('translation','')}",'','    '+text.replace(chr(10),chr(10)+'    ')]
    (root/'待确认输入与原答.md').write_bytes(chr(10).join(review).encode('utf-8'))
    manifest={p.name:file_sha(p) for p in root.iterdir() if p.is_file()}
    write_json(root/'artifact-sha256.json',manifest)
    return evidence


LIVE_CODE_FILES=('scripts/replay_report_audit_smoke.py','tests/test_report_audit_smoke_guard.py',
    'app/services/report_audit_packing.py','app/services/report_audit_registration.py',
    'app/services/report_audit_jobs.py','app/services/report_audit_results.py',
    'app/services/report_history.py','app/services/report_audit_prompts.py',
    'app/services/report_postwrite_inputs.py','app/integrations/llm_client.py','app/core/config.py')


def validate_live_plan(root,plan_sha):
    root=Path(root).resolve()
    if root==OUTPUT_BASE.resolve() or not root.is_relative_to(OUTPUT_BASE.resolve()):
        raise PermissionError('真实执行只能使用批准根内的隔离目录')
    plan=json.loads((root/'live-plan.json').read_text('utf-8'))
    if fingerprint(plan)!=plan_sha:raise PermissionError('冻结计划哈希不符')
    approval=json.loads((root/'approval.json').read_text('utf-8'))
    if (approval.get('plan_sha256')!=plan_sha or approval.get('approved') is not True
            or approval.get('material_gateway_confirmed') is not True
            or approval.get('maximum_requests')!=MAX_CALLS or approval.get('budget_cap_usd')!='10'
            or plan.get('maximum_requests')!=MAX_CALLS or plan.get('budget_cap_usd')!='10'
            or plan.get('per_http_attempts')!=1 or plan.get('range_enabled') is not False):
        raise PermissionError('本轮批准记录或预算边界不完整')
    for phase,route in plan.get('routes',{}).items():
        if phase not in ('registration','supplement','meaning','scope'):raise PermissionError('未批准路由')
        expected=('claude-opus-5-5','messages') if phase=='supplement' else ('claude-sonnet-5-5','messages')
        if (route.get('model'),route.get('protocol'))!=expected:raise PermissionError('未批准模型或协议')
    if set(plan.get('routes',{}))!={'registration','supplement','meaning','scope'}:raise PermissionError('路由不完整')
    for name,digest in plan['artifacts'].items():
        if Path(name).name!=name or file_sha(root/name)!=digest:raise PermissionError('冻结材料已变化')
    for name,digest in plan['code_sha256'].items():
        if name not in LIVE_CODE_FILES or file_sha(REPO/name)!=digest:raise PermissionError('执行代码已变化')
    return plan


def prepare_live(prepared,root,protected,baseline):
    prepared=Path(prepared).resolve()
    if not prepared.is_relative_to(OUTPUT_BASE.resolve()):raise ValueError('只能复用已确认的本地准备材料')
    original=json.loads((prepared/'preparation.json').read_text('utf-8'))
    manifest=json.loads((prepared/'artifact-sha256.json').read_text('utf-8'))
    for name,digest in manifest.items():
        if Path(name).name!=name or file_sha(prepared/name)!=digest:raise ValueError('原准备证据哈希不符')
    source=Path(original['source_run'])
    for name,field in [('request.json','source_request_sha256'),('report.md','source_report_sha256'),('result.json','source_result_sha256')]:
        if file_sha(source/name)!=original[field]:raise ValueError('原写作证据已变化')
    gateway=json.loads((source.parent/'plan.json').read_text('utf-8'))['gateway']
    if urlparse(gateway).scheme!='https' or not urlparse(gateway).hostname:raise ValueError('只允许既有HTTPS网关')
    guard=configure_offline(root,protected);root=guard.root
    for name in ('frozen.json','prompts.json','source-material.json','report-excerpt.md',
                 'privacy-review.json','privacy-field-review.json','待确认输入与原答.md'):
        (root/name).write_bytes((prepared/name).read_bytes())
    frozen=json.loads((root/'frozen.json').read_text('utf-8'))
    prompts=json.loads((root/'prompts.json').read_text('utf-8'))
    body=(root/'report-excerpt.md').read_text('utf-8')
    routes={}
    for phase in ('registration','supplement','meaning','scope'):
        writer=phase=='supplement'
        routes[phase]={'model':'claude-opus-5-5' if writer else 'claude-sonnet-5-5','reasoning':'medium',
            'protocol':'messages','context_tokens':1000000,
            'output_tokens':32000 if phase=='registration' else 16000,'margin_tokens':131072,
            'counter':'utf8_bytes','max_owner_fragments':20,'gateway_fingerprint':fingerprint(gateway),
            'calibration_id':'smoke-only-catalog-byte-envelope-20261119-not-production-calibration'}
    from app.services.report_audit_registration import fragments,registration_manifest
    from app.services.report_audit_packing import registration_request,measure,C_MATERIAL_DELIVERY_POLICY
    from app.services.report_postwrite_inputs import target_rule_descriptor,target_protocol_options
    descriptor=target_rule_descriptor(frozen['target_protocol_contract'])
    first=registration_request(body,[x['id'] for x in fragments(body)],frozen['postwrite_packet'],prompts['registration'],routes['registration'],
        delivery_policy=C_MATERIAL_DELIVERY_POLICY,body_manifest=registration_manifest(body,protocol_contract=descriptor),
        **target_protocol_options('postwrite-target-v1.3',descriptor))
    previous=json.loads((prepared/'initial-C-request.json').read_text('utf-8'))
    if first['messages']!=previous['messages']:raise ValueError('切换模型改变了已确认首C素材，停止')
    first_input=measure(first['messages'],routes['registration'])['input_upper_estimate']+FRAMING_RESERVE
    write_json(root/'initial-C-request.json',{'messages':first['messages'],'route':routes['registration'],
        'input_reserve':first_input,'messages_sha256':fingerprint(first['messages'])})
    # Use the existing higher Opus input reservation for Sonnet too. Neither
    # request has cache_control; no cache discount is needed for admission.
    rates={'registration':{'ordinary_input':'4.60','cache_write':'4.60','output':'9.20'},
           'meaning':{'ordinary_input':'4.60','cache_write':'4.60','output':'9.20'},
           'supplement':{'ordinary_input':'3.68','cache_write':'4.60','output':'18.40'}}
    envelopes=[{'phase':p,'max_calls':n,'output_cap':out,'reservation_each_usd':str(BudgetGuard(rates[p]).quote(p,250000))}
        for p,(n,out) in PHASES.items()]
    maximum=sum(Decimal(x['reservation_each_usd'])*x['max_calls'] for x in envelopes)
    if maximum>CAP_USD:raise PermissionError('预留超过预算')
    artifacts={p.name:file_sha(p) for p in root.iterdir() if p.is_file()}
    plan={'source_revision':baseline,'gateway':gateway,'routes':routes,'rates':rates,
        'quoted_registration_discounted_input_per_million':'1.84','quoted_registration_discounted_output_per_million':'9.20',
        'cache_policy':'No explicit cache_control; unknown Sonnet cache component rates are not invented',
        'rate_source':'User-opened gateway price UI, 2026-11-19; material and no-extra-fee confirmation in this chat',
        'maximum_requests':MAX_CALLS,'budget_cap_usd':'10','per_http_attempts':1,'range_enabled':False,
        'source_preparation':str(prepared),'protected_data_roots':[str(Path(p).resolve()) for p in protected],
        'source_evidence':{k:original[k] for k in ('source_run','source_request_sha256','source_report_sha256','source_result_sha256')},
        'phase_envelopes':envelopes,'maximum_reserved_usd':str(maximum),
        'first_C_reservation_usd':str(BudgetGuard(rates['registration']).quote('registration',first_input)),
        'artifacts':artifacts,'code_sha256':{p:file_sha(REPO/p) for p in LIVE_CODE_FILES},
        'capacity_scope':'catalog limits and conservative UTF8-byte envelope; no production throughput or reliability calibration claimed',
        'acceptance_scope':'One saved S003 subsection, 3 named players, 28 answers; not full-report quality acceptance'}
    write_json(root/'live-plan.json',plan)
    approval={'approved':True,'plan_sha256':fingerprint(plan),'budget_cap_usd':'10','maximum_requests':MAX_CALLS,
        'material_gateway_confirmed':True,'recorded_at':datetime.now(timezone.utc).isoformat(),
        'source':'User explicitly selected claude-sonnet-5-5 for a new same-material smoke execution in the current chat',
        'restrictions':['one HTTP attempt per request','no extra calls or samples','no commit','no merge','no production data writes']}
    write_json(root/'approval.json',approval)
    return {'run_dir':str(root),'plan_sha256':fingerprint(plan),'maximum_reserved_usd':str(maximum),
        'first_C_reservation_usd':plan['first_C_reservation_usd'],'real_generation_requests':0}


class LiveGuard(OfflineGuard):
    def __init__(self,root,protected,host,addresses):
        super().__init__(root,protected);self.host=host;self.addresses=set(addresses);self.allow_network=False
    def audit(self,event,args):
        if event=='socket.getaddrinfo':
            if self.allow_network and args[0] in (self.host,self.host.encode()) and args[1] in (443,'443'):return
        elif event=='socket.connect':
            address=args[1]
            if self.allow_network and isinstance(address,tuple) and address[0] in self.addresses and address[1]==443:return
        else:return super().audit(event,args)
        self.network_blocks+=1;raise PermissionError('真实冒烟仅允许批准网关的443端口')


class LiveBudget:
    def __init__(self,rates):
        self.guards={p:BudgetGuard(rates[p]) for p in PHASES};self.reserved=Decimal('0');self.counts={p:0 for p in PHASES};self.stopped=False
    def reserve(self,phase,input_reserve):
        if phase not in PHASES:raise PermissionError('未批准阶段')
        cost=self.guards[phase].quote(phase,input_reserve)
        if self.stopped or sum(self.counts.values())>=MAX_CALLS or self.counts[phase]>=PHASES[phase][0] or self.reserved+cost>CAP_USD:
            self.stopped=True;raise PermissionError('真实冒烟额度已到，禁止追加')
        self.counts[phase]+=1;self.reserved+=cost
        return cost


def terminal_usage_valid(events,input_reserve,output_cap,model,protocol):
    starts=[e for e in events if e.get('status')=='started']
    ends=[e for e in events if e.get('status') in ('failed','completed')]
    if len(starts)!=1 or len(ends)!=1:return False
    end=ends[0];usage=end.get('usage') or {}
    if (starts[0].get('call_id')!=end.get('call_id') or end.get('status')!='completed'
            or end.get('model')!=model or end.get('protocol')!=protocol
            or end.get('finish_reason')!={'messages':'end_turn','responses':'completed'}[protocol]
            or end.get('usage_complete') is not True):return False
    a,b=usage.get('input_tokens'),usage.get('output_tokens')
    if type(a) is not int or type(b) is not int or not 0<=a<=input_reserve or not 0<=b<=output_cap:return False
    extra=[usage.get(k,0) for k in ('cache_read_input_tokens','cache_creation_input_tokens')]
    return all(type(v) is int and v>=0 for v in extra) and a+sum(extra)<=input_reserve


async def execute_live(root,plan,key,addresses,*,offline_check=False):
    if 'app.core.config' in sys.modules:raise PermissionError('须在全新进程中隔离执行')
    data=root/'data';temporary=root/'tmp'
    os.environ.update(DATA_DIR=str(data),TMP=str(temporary),TEMP=str(temporary),TMPDIR=str(temporary),
        PYTHON_DOTENV_DISABLED='1',PYTHONDONTWRITEBYTECODE='1',FEISHU_LOGIN_REQUIRED='false',LLM_API_KEY=key,
        LLM_API_BASE=plan['gateway'],LLM_MODEL_SETTINGS_FILE=str(data/'model_settings.json'),
        REPORT_AUDIT_CONTROL_DIR=str(data/'audit_control'),INTERVIEW_V2_DATA_DIR=str(data/'interview_v2'),
        RESEARCH_ASSET_STORAGE_DIR=str(data/'research_assets'),FEISHU_WIKI_AUTO_UPDATE_ENABLED='false',
        GOOGLE_FORMS_QUALITATIVE_ENABLED='false',REPORT_AUDIT_TARGET_ENABLED='true',REPORT_AUDIT_RANGE_ENABLED='false',
        LLM_POSTWRITE_MODEL=plan['routes']['supplement']['model'],LLM_POSTWRITE_REASONING='medium',
        LLM_AUDIT_REGISTRATION_MODEL=plan['routes']['registration']['model'],LLM_AUDIT_REGISTRATION_REASONING='medium',
        LLM_AUDIT_VERIFIER_MODEL=plan['routes']['meaning']['model'],LLM_AUDIT_VERIFIER_REASONING='medium',
        REPORT_AUDIT_CAPABILITIES=json.dumps(plan['routes']),REPORT_AUDIT_REPORT_CONCURRENCY='1',
        REPORT_AUDIT_GLOBAL_CONCURRENCY='1',LLM_REPORT_MAX_ATTEMPTS='1',HTTP_PROXY='',HTTPS_PROXY='',ALL_PROXY='',
        http_proxy='',https_proxy='',all_proxy='',NO_PROXY=urlparse(plan['gateway']).hostname)
    sys.dont_write_bytecode=True;os.chdir(root);sys.path.insert(0,str(REPO))
    guard=LiveGuard(root,tuple(Path(p).resolve() for p in plan['protected_data_roots']),urlparse(plan['gateway']).hostname,addresses)
    sys.addaudithook(guard.audit)
    from app.services import report_audit_jobs as jobs,report_history as history,report_versions as versions
    from app.services import report_audit_packing as packing
    from app.storage import history as history_storage,sessions
    from app.storage.report_audit_jobs import JobStore
    from app.integrations.llm_client import collect_chat_completion
    from app.core.llm_limits import AttemptGate,bind_attempt_gate
    sessions._SESSION_DIR=data/'sessions'
    frozen=json.loads((root/'frozen.json').read_text('utf-8'));prompts=json.loads((root/'prompts.json').read_text('utf-8'))
    body=(root/'report-excerpt.md').read_text('utf-8');store=JobStore()
    version={'version':1,'title':'隔离S003小节冒烟','report_md':body,'input_snapshot':frozen,'report_mode':'insight',
        'report_audit':{'protocol':'postwrite-target-v1.3','status':'registration_pending','body_hash':fingerprint(body)},'report_status':'partial'}
    entry={'id':'isolated-smoke-s003','mode':'standard','owner_key':'local:anonymous'}
    versions.append_report_version(entry,version);history_storage._save_history([entry])
    job=jobs.create_job(version,history_id=entry['id'],login=None,prompts=prompts,writer_state={'draft':body,'calls':[]},store=store)
    history.require_target_audit_binding(job,None,write=True)
    if job['state']!='queued':raise PermissionError('原生任务预检未放行：'+job.get('reason',''))
    await history.publish_target_audit_job(job)
    write_json(root/('offline-integration.json' if offline_check else 'execution-started.json'),
        {'job_id':job['id'],'started_at':datetime.now(timezone.utc).isoformat(),'plan_sha256':fingerprint(plan),'real_calls':0})
    if offline_check:
        write_json(root/'offline-integration.json',{'job_id':job['id'],'state':job['state'],'native_binding_passed':True,
            'native_publish_passed':True,'route_protocols':{p:r['protocol'] for p,r in job['routes'].items()},'real_calls':0})
        print(json.dumps({'offline_native_integration':'passed','real_calls':0}));return 0
    budget=LiveBudget(plan['rates']);records=[];started=asyncio.get_running_loop().time()
    def stop(reason):
        budget.stopped=True
        store.mutate(job['id'],lambda current:current.update(stop_requested=True,state='blocked',reason=reason))
    async def bounded_collect(messages,**options):
        active=[c for c in store.read(job['id'])['calls'] if c['state']=='dispatching']
        if len(active)!=1:stop('无法唯一绑定实际阶段');raise PermissionError('阶段绑定失败')
        phase=active[0]['phase'];route=job['routes'][phase]
        if (phase not in PHASES or options.get('models')!=[route['model']] or options.get('max_http_attempts')!=1
                or options.get('max_tokens')!=PHASES[phase][1] or options.get('reasoning_effort')!=route['reasoning']):
            stop('请求参数偏离批准计划');raise PermissionError('请求参数不符')
        if not records:
            first=json.loads((root/'initial-C-request.json').read_text('utf-8'))
            if phase!='registration' or messages!=first['messages']:stop('首C与已确认输入不符');raise PermissionError('首C变化')
        input_reserve=packing.measure(messages,route)['input_upper_estimate']+FRAMING_RESERVE
        try:reserved=budget.reserve(phase,input_reserve)
        except (PermissionError,ValueError):stop('达到批准的阶段/次数/费用/输入额度');raise
        call_dir=root/('call-'+str(len(records)+1).zfill(2)+'-'+phase);call_dir.mkdir()
        record={'phase':phase,'model':route['model'],'protocol':route['protocol'],'input_reserve':input_reserve,
            'max_output_tokens':options['max_tokens'],'reserved_usd':str(reserved),'http_attempts':0,'events':[],
            'status':'reserved','request_sha256':fingerprint(messages)}
        records.append(record)
        write_json(call_dir/'request.json',{'messages':messages,'parameters':{k:v for k,v in options.items() if k!='on_attempt_event'}})
        write_json(root/'budget-ledger.json',{'reserved_usd':str(budget.reserved),'counts':budget.counts,'requests':records})
        native_observer=options.pop('on_attempt_event');attempts=0
        def before_attempt():
            nonlocal attempts
            if attempts or budget.stopped:raise PermissionError('每次只准一次HTTP尝试，禁止重试/回退')
            attempts+=1;record['http_attempts']=attempts
            write_json(call_dir/'result.json',record)
        async def observe(event):
            safe=deepcopy(event);record['events'].append(safe)
            write_json(call_dir/'result.json',record)
            await native_observer(event)
        options.update(on_attempt_event=observe,api_key=key)
        gate=AttemptGate(asyncio.Semaphore(1),1,before_attempt)
        print(json.dumps({'dispatch':len(records),'phase':phase,'model':route['model'],'reserved_usd':str(reserved)},ensure_ascii=False),flush=True)
        try:
            guard.allow_network=True
            with bind_attempt_gate(gate):answer,actual=await collect_chat_completion(messages,**options)
            (call_dir/'response.txt').write_bytes(answer.encode('utf-8'))
            valid=terminal_usage_valid(record['events'],input_reserve,options['max_tokens'],route['model'],route['protocol'])
            if actual!=route['model'] or not valid:
                stop('实际路由、结束证明或最终用量不完整/超限；不追加请求');raise PermissionError('真实响应未通过传输/用量门禁')
            record['status']='completed';record['usage_complete']=True
            return answer,actual
        except BaseException as exc:
            record['status']='failed';record['error_type']=type(exc).__name__
            stop('本次请求失败或未确认完整，停止后续请求；不自动重试')
            raise
        finally:
            guard.allow_network=False
            write_json(call_dir/'result.json',record)
            write_json(root/'budget-ledger.json',{'reserved_usd':str(budget.reserved),'counts':budget.counts,'stopped':budget.stopped,'requests':records})
    await jobs.run_job(job['id'],store=store,collect=bounded_collect,get_key=lambda login:key,publish=history.publish_target_audit_job)
    final=store.read(job['id']);view=jobs.job_view(final)
    write_json(root/'final-job.json',final);write_json(root/'final-view.json',view)
    bound=history.require_target_audit_binding(final,None)
    costs=[]
    for record in records:
        terminal=next((e for e in reversed(record['events']) if e.get('status') in ('completed','failed')),None)
        if not terminal or not terminal.get('usage_complete'):costs.append(None);continue
        usage=terminal['usage'];inp=usage['input_tokens'];out=usage['output_tokens']
        if record['phase']=='supplement':
            cost=(Decimal(inp)*Decimal('3.68')+Decimal(out)*Decimal('18.40')+
                Decimal(usage.get('cache_read_input_tokens',0))*Decimal('.18')+Decimal(usage.get('cache_creation_input_tokens',0))*Decimal('4.60'))/Decimal(1000000)
        else:
            if usage.get('cache_read_input_tokens',0) or usage.get('cache_creation_input_tokens',0):
                costs.append(None);continue  # No invented gateway cache unit price.
            cost=(Decimal(inp)*Decimal(plan['quoted_registration_discounted_input_per_million'])+
                Decimal(out)*Decimal(plan['quoted_registration_discounted_output_per_million']))/Decimal(1000000)
        costs.append(str(cost))
    result={'state':final['state'],'reason':final.get('reason'),'http_requests':sum(x['http_attempts'] for x in records),
        'logical_requests':len(records),'phase_counts':budget.counts,'reserved_usd':str(budget.reserved),
        'normal_rate_cost_upper_estimate_usd':str(sum(Decimal(c) for c in costs)) if all(c is not None for c in costs) else None,
        'cost_estimate_note':'Usage-based quote estimate, not a gateway invoice; cache discounts not assumed',
        'per_request_estimates_usd':costs,'elapsed_seconds':round(asyncio.get_running_loop().time()-started,3),
        'registration_complete':view['registration_complete'],'comparison_complete':view['comparison_complete'],
        'tiers':view['tiers'],'body_unchanged':bound['report_md']==body,'input_unchanged':bound['input_snapshot']==frozen,
        'source_evidence_unchanged':all(file_sha(Path(plan['source_evidence']['source_run'])/name)==plan['source_evidence'][field]
            for name,field in [('request.json','source_request_sha256'),('report.md','source_report_sha256'),('result.json','source_result_sha256')]),
        'network_blocks':guard.network_blocks,'outside_write_blocks':guard.outside_write_blocks,'range_enabled':False,
        'acceptance_scope':plan['acceptance_scope'],'commit':False,'merge':False}
    write_json(root/'smoke-result.json',result)
    print(json.dumps(result,ensure_ascii=False),flush=True)
    return 0


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-run',type=Path)
    parser.add_argument('--heading')
    parser.add_argument('--run-name',default=uuid.uuid4().hex[:8])
    parser.add_argument('--live',action='store_true')
    parser.add_argument('--prepare-live',action='store_true')
    parser.add_argument('--prepared-dir',type=Path)
    parser.add_argument('--plan-sha')
    parser.add_argument('--env-file',type=Path)
    parser.add_argument('--offline-integration',action='store_true')
    parser.add_argument('--guard-probe',choices=('network','outside-write'))
    args=parser.parse_args(argv)
    if args.live:return live_dispatch(run_dir=OUTPUT_BASE/args.run_name,plan_sha=args.plan_sha,env_file=args.env_file)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,36}',args.run_name):parser.error('运行目录名无效')
    root=OUTPUT_BASE/args.run_name
    if args.guard_probe:
        guard=configure_offline(root)
        blocked=False
        try:
            if args.guard_probe=='network':
                import socket
                with socket.socket() as client:client.connect(('127.0.0.1',9))
            else:(root.parent/'outside-probe.txt').write_text('must not write',encoding='utf-8')
        except PermissionError:blocked=True
        write_json(root/'guard-probe.json',{'probe':args.guard_probe,'blocked':blocked,'network_blocks':guard.network_blocks,'outside_write_blocks':guard.outside_write_blocks})
        return 0 if blocked else 1
    metadata=subprocess.check_output(['git','worktree','list','--porcelain'],cwd=REPO,text=True,encoding='utf-8')
    protected=[Path(line[9:])/'data' for line in metadata.splitlines() if line.startswith('worktree ')]
    baseline=subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()
    if args.prepare_live:
        result=prepare_live(args.prepared_dir,root,protected,baseline)
        print(json.dumps(result,ensure_ascii=False));return 0
    if args.offline_integration:
        plan=validate_live_plan(root,args.plan_sha)
        if (root/'execution-started.json').exists():raise PermissionError('不能对已执行目录重建任务')
        return asyncio.run(execute_live(root,plan,'offline-no-secret',set(),offline_check=True))
    if not args.source_run or not args.heading:parser.error('必须指定已保存A结果和唯一小节标题')
    evidence=prepare(args.source_run,args.heading,root,protected,baseline=baseline)
    print(json.dumps({k:evidence[k] for k in ('sample','excerpt_chars','included_source_units','initial_C_reserved_usd','worst_case_total_reserved_usd','real_generation_requests','live_authorized')},ensure_ascii=False))
    print(str(root.resolve()))
    return 0


if __name__=='__main__':raise SystemExit(main())
