window.RewardBatches = (() => {
  const root=$('reward-batches-panel'),h=value=>esc(String(value??''));
  const SKIP_IDENTITY_CHOICE='__skip__';
  let scopeEpoch=0,lifecycleBusy=false,otherDraft=null;
  const request=window.workflowRequest;
  const api=async(...args)=>{
    const epoch=scopeEpoch;
    try{
      const value=await request(...args);
      if(epoch!==scopeEpoch)throw Object.assign(new Error('查看范围已变更，已忽略旧请求结果'),{scopeChanged:true});
      return value;
    }catch(e){
      if(epoch!==scopeEpoch)throw Object.assign(new Error('查看范围已变更，已忽略旧请求结果'),{scopeChanged:true});
      throw e;
    }
  };
  let data={tasks:[],other_rewards:[],imports:[],groups:[],batches:[]},dates=new Set(),selectedTasks=new Set(),selectedOthers=new Set(),selectedImports=new Set(),preview=null,batch=null,generationKey=null;
  let rewardTab='create',previewTab='issues',previewDraft=null,previewBusy=false;
  let renameDraft=null;
  const button=(action,label,primary=false,disabled=false,extra='')=>`<button type="button" class="btn ${primary?'btn--primary':'btn--ghost'}" data-rb="${action}" ${disabled?'disabled':''} ${extra}>${label}</button>`;
  const batchStatus=b=>b.status||'pending';
  const batchTitle=b=>b.name||('#'+String(b.id||'').slice(0,8));
  const canRenameBatch=b=>b&&batchStatus(b)!=='voided'&&PlatformPermissions.canUse('reward')&&b.can_manage!==false;
  const batchBadge=b=>`<span class="workflow-badge rb-status--${h(batchStatus(b))}">${h({pending:'待发放',paid:'已发放',voided:'已作废'}[batchStatus(b)]||'状态待确认')}</span>`;
  const batchHistoryRow=item=>`<button type="button" class="rb-history-item" data-rb="batch" data-id="${h(item.id)}" aria-current="${batch?.id===item.id}"><span>${batchBadge(item)} <strong>${item.total_diamonds} 钻</strong></span><strong title="编号 #${h(item.id.slice(0,8))}">${h(batchTitle(item))}</strong><small>${h(item.dates.join('、'))} · ${h(item.owner_name)} · ${item.unique_accounts} 个账号</small></button>`;
  function createGenerationKey(){
    if(typeof window.crypto.randomUUID==='function')return window.crypto.randomUUID();
    // getRandomValues also works on HTTP pages where randomUUID is unavailable.
    const bytes=new Uint8Array(16);
    window.crypto.getRandomValues(bytes);
    return Array.from(bytes,byte=>byte.toString(16).padStart(2,'0')).join('');
  }
  async function open({home=false,batchId=null}={}){
    renameDraft=null;
    if(home){rewardTab='create';dates.clear();selectedTasks.clear();selectedOthers.clear();selectedImports.clear();preview=null;previewDraft=null;batch=null;generationKey=null;}
    if(batchId){rewardTab='batches';batch=null;}
    root.classList.remove('panel--hidden');
    const wizard=typeof rrGoStep==='function' ? $('rr-wizard') : null;
    if(wizard)$('rr-wizard-parking').append(wizard);
    root.innerHTML='<header class="rb-module-heading"><div class="workflow-heading"><h1 class="panel__title">奖励整理</h1></div></header><div id="rb-loading" class="workflow-empty" role="status">正在加载…</div>';
    try{
      data=await api('/api/reward-batches/choices');
      if(batchId){
        try{batch=await api(`/api/reward-batches/${encodeURIComponent(batchId)}`);}
        catch(e){if(!e.scopeChanged)render();throw e;}
      }else if(rewardTab==='batches'&&batch){batch=await api(`/api/reward-batches/${batch.id}`);}
      render();
      if(batchId){
        const target=$('rb-body').querySelector('.rb-batch-detail');
        target.classList.add('rb-batch-target');
        target.setAttribute('tabindex','-1');
        target.focus({preventScroll:true});
        target.scrollIntoView({block:'start'});
      }
    }catch(e){
      if(e.scopeChanged)return;
      const loading=$('rb-loading');
      if(loading)loading.innerHTML=`奖励列表加载失败。 ${button('refresh','刷新奖励列表')}`;
      showToast(e.message,'error');
    }
  }
  function render(){
    const wizard=typeof rrGoStep==='function' ? $('rr-wizard') : null;
    if(wizard)$('rr-wizard-parking').append(wizard);
    const tabs=[['create','发起新发奖'],['batches','发奖批次记录'],['extras','其他奖励 / 导入 Excel']];
    root.innerHTML=`<header class="rb-module-heading"><div class="workflow-heading"><div><h1 class="panel__title">奖励整理</h1><p class="panel__desc">明确选择日期与来源，核对最新名单，再保存发奖 TXT 批次。</p></div>${window.GroupNav?.teamButton('rewards')||''}${button('refresh','刷新奖励列表',false,false,'title="更新任务、其他奖励与导入记录；核对名单请点击读取最新名单并预览"')}</div>
      <nav class="rb-feature-tabs" aria-label="奖励整理功能">${tabs.map(([id,label])=>button(id==='batches'?'history':'feature-tab',label,rewardTab===id,false,`data-tab="${id}" aria-current="${rewardTab===id}"`)).join('')}</nav></header><div id="rb-other"></div><div id="rb-body"></div>`;
    if(rewardTab==='batches'){renderHistory();return;}
    if(rewardTab==='extras'){
      renderExtras();
      if(wizard&&PlatformPermissions.canUse('reward')){
        $('rb-excel-card').append(wizard);
        rrRenderBackgrounds(data.groups);
        rrGoStep(rrState.currentStep);
      }
      return;
    }
    if(preview){renderPreview();return;}
    renderChoices();
  }
  function renderHistory(){
    $('rb-body').innerHTML=`<div class="rb-history-layout"><section class="workflow-card" id="rb-history"><h2>发奖批次记录</h2><div class="rb-history-list">${data.batches.slice().reverse().map(batchHistoryRow).join('')||'<p class="workflow-muted">尚未生成批次。</p>'}</div></section>
      ${batch?batchDetails(): '<section class="workflow-card"><p class="workflow-muted">选择批次查看来源和已保存的 TXT。</p></section>'}</div>`;
  }
  function renderExtras(){
    const groups=new Map();
    for(const row of data.other_rewards){
      const key=row.bulk_id||row.id;
      if(!groups.has(key))groups.set(key,{...row,count:0,total:0});
      const item=groups.get(key);item.count++;item.total+=row.amount;
    }
    const recent=[...groups.values()].reverse();
    $('rb-body').innerHTML=`<div class="rb-extras-layout"><section class="workflow-card"><h2>独立其他奖励</h2>
      <p class="workflow-muted">用于抽奖、小活动等独立补发。录入后可在「发起新发奖 → 其他奖励」中选择。</p>
      ${button('other','+ 录入其他奖励',true,!PlatformPermissions.canUse('reward'))}<div class="rb-recent-other"><strong>已录入记录：</strong>
      ${recent.map(item=>`<p>${h(item.reason)} · ${h(item.identity?.group_name)} · ${h(item.payout_date)} · ${item.count} 人 · ${item.total} 钻</p>`).join('')||'<p>尚无记录。</p>'}</div></section>
      <section class="workflow-card" id="rb-excel-card">${PlatformPermissions.canUse('reward')?'':'<h2>导入已有奖励 Excel（4 步向导）</h2><p class="workflow-muted">当前权限可查看奖励列表。</p>'}</section></div>`;
  }
  function availableDates(){
    return [...new Set([...data.tasks.map(t=>t.rules.payout_date),...data.other_rewards.map(r=>r.payout_date),...data.imports.flatMap(i=>i.analysis_request?.reward_dates||[])].filter(Boolean))].sort();
  }
  function dateBranchDates(input){
    const prefix=input.dataset.rbDateGroup==='all'?'':input.dataset.rbDatePrefix;
    return availableDates().filter(date=>date.startsWith(prefix));
  }
  function syncDates(){
    const tree=$('rb-date-tree');
    tree.querySelectorAll('[data-rb-date]').forEach(input=>{input.checked=dates.has(input.dataset.rbDate);});
    tree.querySelectorAll('[data-rb-date-group]').forEach(input=>{
      const items=dateBranchDates(input),count=items.filter(date=>dates.has(date)).length;
      input.checked=items.length>0&&count===items.length;
      input.indeterminate=count>0&&count<items.length;
    });
    $('rb-date-selected-count').textContent=dates.size?`已选 ${dates.size} 个日期`:'未选择';
    renderSources();
  }
  function renderChoices(){
    $('rb-body').innerHTML=`<div class="rb-choices-layout"><section class="workflow-card"><div class="rr-config-module__head"><div><h2>1. 选择奖励发放日期</h2><p>可按年、月或具体日期多选，只纳入本次选中的日期。</p></div><span class="rr-selection-count" id="rb-date-selected-count">未选择</span></div><div class="rr-date-tree" id="rb-date-tree" aria-label="奖励发放日期"></div></section><section class="workflow-card" id="rb-sources"></section></div>`;
    const allDates=availableDates(),groups=new Map();
    allDates.forEach(date=>{
      const [year,month]=date.split('-');
      if(!groups.has(year))groups.set(year,new Map());
      const months=groups.get(year);
      if(!months.has(month))months.set(month,[]);
      months.get(month).push(date);
    });
    const tree=$('rb-date-tree');
    const branchLabel=(kind,prefix,label,count)=>`<label><input type="checkbox" data-rb-date-group="${kind}" data-rb-date-prefix="${h(prefix)}"><span>${h(label)}</span><em>${count} 个日期</em></label>`;
    tree.innerHTML=allDates.length?`<label class="rr-date-all"><input type="checkbox" data-rb-date-group="all"><span>全选日期</span><em>${allDates.length} 个日期</em></label>`+
      [...groups.entries()].sort(([a],[b])=>b.localeCompare(a)).map(([year,months])=>`<details class="rr-date-branch rr-date-year" open><summary>${branchLabel('year',year+'-',year+' 年',[...months.values()].flat().length)}</summary><div class="rr-date-months">${[...months.entries()].map(([month,items])=>`<details class="rr-date-branch rr-date-month" open><summary>${branchLabel('month',year+'-'+month+'-',Number(month)+' 月',items.length)}</summary><div class="rr-date-days">${items.map(date=>`<label class="rr-date-day"><input type="checkbox" data-rb-date="${h(date)}" aria-label="${h(date)}"><span>${Number(date.split('-')[2])} 日</span></label>`).join('')}</div></details>`).join('')}</div></details>`).join(''):
      '<div class="rr-empty">暂无可选日期。完成质量标注或录入其他奖励后即可选择。</div>';
    tree.querySelectorAll('summary input').forEach(input=>input.addEventListener('click',event=>event.stopPropagation()));
    tree.querySelectorAll('[data-rb-date]').forEach(input=>input.onchange=()=>{input.checked?dates.add(input.dataset.rbDate):dates.delete(input.dataset.rbDate);syncDates();});
    tree.querySelectorAll('[data-rb-date-group]').forEach(input=>input.onchange=()=>{dateBranchDates(input).forEach(date=>input.checked?dates.add(date):dates.delete(date));syncDates();});
    syncDates();
  }
  function otherRewardGroups(){
    const groups=new Map();
    data.other_rewards.filter(row=>dates.has(row.payout_date)).forEach(row=>{
      const key=row.bulk_id||row.id;
      if(!groups.has(key))groups.set(key,{id:key,bulk:Boolean(row.bulk_id),rows:[]});
      groups.get(key).rows.push(row);
    });
    return [...groups.values()];
  }
  function otherRewardChoices(groups){
    return groups.map(group=>{
      const first=group.rows[0];
      if(!group.bulk)return `<label class="workflow-source-choice"><input type="checkbox" data-rb-other="${h(first.id)}" ${selectedOthers.has(first.id)?'checked':''} ${!first.selectable?'disabled':''}><span>${h(first.player_id)} · ${first.amount} 钻<small>${h(first.reason)} · ${h(first.identity.group_name)} · ${first.payout_date}${first.consumed?' · 已进入批次':''}</small></span></label>`;
      const selectable=group.rows.filter(row=>row.selectable),consumed=group.rows.filter(row=>row.consumed).length;
      const total=group.rows.reduce((sum,row)=>sum+row.amount,0),remaining=selectable.reduce((sum,row)=>sum+row.amount,0);
      return `<div class="workflow-subcard" data-rb-other-recording="${h(group.id)}"><label class="workflow-source-choice"><input type="checkbox" data-rb-other-group="${h(group.id)}" ${!selectable.length?'disabled':''}><span><strong>${h(first.reason)}</strong><small>${h(first.identity.group_name)} · ${h(first.payout_date)} · 共 ${group.rows.length} 人 · 总额 ${total} 钻</small><small>${selectable.length?`本次可选 ${selectable.length} 人 · ${remaining} 钻`:'当前无可选奖励'}${consumed?` · 已进入批次 ${consumed} 人`:''}</small><small>录入人：${h(first.owner_name)}${first.created_at?` · 录入时间：${h(workflowTime(first.created_at))}`:''}</small></span></label><details class="reward-disclosure"><summary>查看玩家明细 · ${group.rows.length} 人</summary><div class="reward-detail-scroll">${group.rows.map(row=>`<div class="reward-detail-row"><strong>${h(row.player_id)}</strong><p class="workflow-muted">${row.amount} 钻${row.consumed?' · 已进入批次':!row.selectable?' · 当前仅可查看':''}</p></div>`).join('')}</div></details></div>`;
    }).join('')||'<p class="workflow-muted">所选日期没有其他奖励。</p>';
  }
  function renderSources(){
    const otherGroups=otherRewardGroups();
    $('rb-sources').innerHTML=`<h2>2. 选择奖励来源</h2><section class="rb-source-section"><h3>质量标注任务</h3>${data.tasks.filter(t=>dates.has(t.rules.payout_date)).map(t=>`<div class="workflow-source-choice"><label class="workflow-import-label"><input type="checkbox" data-rb-task="${h(t.id)}" ${selectedTasks.has(t.id)?'checked':''} ${!t.selectable?'disabled':''}><span><strong>${h(t.rules.name)}</strong><small>${t.rules.group_name?h(t.rules.group_name)+' · ':''}${t.rules.payout_date} · ${h(t.owner_name)} · ${t.summary.base+t.summary.excellent} 钻${t.consumed?' · 已进入历史批次':!t.selectable?' · '+h(t.reward_block_reason||'标注未完成或无操作权限'):''}</small></span></label>${t.consumed?button('batch','查看原批次',false,false,`data-id="${h(t.consumed)}"`):''}</div>`).join('')||'<p class="workflow-muted">所选日期没有可用的质量标注任务。</p>'}</section>
      <section class="rb-source-section"><h3>其他奖励</h3>${otherRewardChoices(otherGroups)}</section>
      <section class="rb-source-section"><h3>已有表格导入</h3>${data.imports.filter(i=>(i.analysis_request?.reward_dates||[]).some(date=>dates.has(date))).map(i=>`<div class="workflow-source-choice"><label class="workflow-import-label"><input type="checkbox" data-rb-import="${h(i.id)}" ${selectedImports.has(i.id)?'checked':''} ${i.selectable===false?'disabled':''}><span>${h(i.filename)}<small>上传人：${h(i.owner_name)} · 导入时间：${typeof i.created_at==='string'?h(workflowTime(i.created_at)):'旧记录未记录时间'}</small><small>发奖日期：${h((i.analysis_request?.reward_dates||[]).join('、'))}${i.selectable===false?' · 当前仅可查看':''}</small></span></label>${i.can_delete?button('delete-import','删除',false,false,`data-id="${h(i.id)}" aria-label="删除导入 ${h(i.filename)}"`):''}</div>`).join('')||'<p class="workflow-muted">所选日期没有已检查通过的导入记录。</p>'}</section>
      <div class="rb-source-footer"><span class="workflow-muted">预计总额 <strong id="rb-estimated-total"></strong></span>${button('preview','读取最新名单并预览 →',true)}</div>`;
    const sourceInputs=[];
    [['task',selectedTasks],['other',selectedOthers],['import',selectedImports]].forEach(([name,set])=>root.querySelectorAll(`[data-rb-${name}]`).forEach(input=>{
      const id=input.dataset['rb'+name[0].toUpperCase()+name.slice(1)];
      sourceInputs.push([input,set,id]);
      input.onchange=()=>{input.checked?set.add(id):set.delete(id);syncSourceChoices();};
    }));
    const groupById=new Map(otherGroups.map(group=>[group.id,group]));
    const groupInputs=[...root.querySelectorAll('[data-rb-other-group]')].map(input=>{
      const rows=groupById.get(input.dataset.rbOtherGroup).rows.filter(row=>row.selectable);
      input.onchange=()=>{
        rows.forEach(row=>input.checked?selectedOthers.add(row.id):selectedOthers.delete(row.id));
        syncSourceChoices();
      };
      return [input,rows];
    });
    function syncSourceChoices(){
      for(const [input,set,id] of sourceInputs)input.checked=set.has(id);
      for(const [input,rows] of groupInputs){
        const selected=rows.filter(row=>selectedOthers.has(row.id)).length;
        input.checked=rows.length>0&&selected===rows.length;
        input.indeterminate=selected>0&&selected<rows.length;
      }
      const selection=currentSelection();
      const estimate=data.tasks.reduce((sum,item)=>sum+(Object.hasOwn(selection.task_versions,item.id)?item.summary.base+item.summary.excellent:0),0)
        +data.other_rewards.reduce((sum,item)=>sum+(selectedOthers.has(item.id)&&item.selectable&&dates.has(item.payout_date)?item.amount:0),0)
        +data.imports.reduce((sum,item)=>sum+(selectedImports.has(item.id)&&item.selectable!==false?[...dates].reduce((total,date)=>total+Number(item.estimated_totals?.[date]||0),0):0),0);
      $('rb-estimated-total').textContent=`${estimate} 钻`;
      const trigger=root.querySelector?.('[data-rb=preview]');
      if(trigger)trigger.disabled=!PlatformPermissions.canUse('reward')||!hasSources(selection);
    }
    syncSourceChoices();
  }
  function currentSelection(){
    return {dates:[...dates].sort(),
      task_versions:Object.fromEntries(data.tasks.filter(t=>t.selectable&&selectedTasks.has(t.id)&&dates.has(t.rules.payout_date)).map(t=>[t.id,t.version])),
      other_reward_ids:data.other_rewards.filter(r=>r.selectable&&selectedOthers.has(r.id)&&dates.has(r.payout_date)).map(r=>r.id),
      imported_session_ids:data.imports.filter(i=>i.selectable!==false&&selectedImports.has(i.id)&&(i.analysis_request?.reward_dates||[]).some(date=>dates.has(date))).map(i=>i.id)};
  }
  const hasSources=selection=>selection.dates.length&&Boolean(Object.keys(selection.task_versions).length||selection.other_reward_ids.length||selection.imported_session_ids.length);
  function renderPreview(){
    const p=preview;
    const issueCount=p.identity_issues.length+p.unresolved_conflicts.length;
    const generationHint=previewDraft||issueCount?'请保存待处理身份与冲突的决定，再生成 TXT 批次。':
      p.ready?'生成批次后可下载正式 TXT。':'本次没有可发放奖励。';
    const tabs=[['issues','异常与名单差异 ('+issueCount+')'],['accounts','按人核对'],['tasks','按任务核对'],
      ['excluded','本次不发放 ('+p.excluded_rows.length+')'],['txt','TXT 预览']];
    const choiceByRow=previewDraft?.identities||p.identity_choices;
    const identity=p.identity_issues.map(issue=>'<article class="workflow-subcard"><strong>'+h(issue.player_id)+' · '+h(issue.task)+'</strong><p class="workflow-error">'+h(issue.message)+'</p>'+
      (issue.can_choose?'<select data-rb-identity="'+h(issue.row_id)+'" aria-label="选择 '+h(issue.player_id)+' '+h(issue.task)+' 的名单身份"><option value="">请选择匹配身份</option>'+
      issue.candidates.map(candidate=>'<option value="'+h(candidate.key)+'" '+(candidate.key===(choiceByRow[issue.row_id]??issue.selected_key)?'selected':'')+'>'+h(candidate.group_name)+' · '+h(candidate.ori)+' · '+h(candidate.status)+' · 第 '+candidate.row_number+' 行</option>').join('')+'</select>':
      '<p class="workflow-muted">请在「玩家管理」核对账号与在群状态。若确认本次无需发放，可勾选下方选项。</p>'+
      '<label class="rr-review-confirm"><input type="checkbox" data-rb-identity-skip="'+h(issue.row_id)+'" '+
      (choiceByRow[issue.row_id]===SKIP_IDENTITY_CHOICE?'checked':'')+'> 确认本次不发放（跳过该身份，移入「本次不发放」）</label>')+'</article>').join('');
    const conflicts=p.conflicts.map(conflict=>{
      const draft=previewDraft?.conflicts[conflict.conflict_id];
      const saved=draft?.reviewed??Object.hasOwn(p.selections,conflict.conflict_id);
      const rows=draft?.rows??p.selections[conflict.conflict_id]??[];
      const duplicate=conflict.reasons.some(reason=>reason==='cross_sheet_same_task'||reason==='same_sheet_duplicate');
      return '<fieldset class="workflow-conflict" data-conflict="'+h(conflict.conflict_id)+'"><legend>'+h(conflict.account)+' · '+
        conflict.reasons.map(reason=>h(rrReasonLabel(reason))).join(' / ')+'</legend><p class="workflow-muted">'+
        (duplicate?'同日同一任务最多保留一笔。':'请逐项勾选本次保留的来源。')+' 勾选完成后确认保留范围并保存。</p>'+
        conflict.rows.map(row=>'<label class="workflow-source-choice"><input type="checkbox" data-conflict-row="'+h(row.row_id)+'" '+
          (rows.includes(row.row_id)?'checked':'')+'><span>'+h(row.task)+' · '+row.total_reward+
          ' 钻<small>'+h(row.date)+' · '+sourceLocation(row)+' · '+h(row.player_id)+' · 基础 '+row.normal_reward+' + 优秀 '+row.excellent_reward+' + 其他 '+row.other_reward+'</small></span></label>').join('')+
        '<label class="rr-review-confirm"><input type="checkbox" data-conflict-reviewed '+(saved?'checked':'')+'> 我已核对该账号的保留范围</label></fieldset>';
    }).join('');
    const changes=p.roster_changes.length?'<details class="reward-disclosure" open><summary>最新名单与来源信息的差异 · '+p.roster_changes.length+' 条</summary><div class="reward-detail-scroll">'+
      p.roster_changes.map(change=>'<div class="workflow-subcard"><strong>'+h(change.player_id)+' · '+h(change.task||'')+'</strong><p class="workflow-muted">'+
        (change.source_kind==='import'?'上传 Excel：'+h(change.filename)+' / '+h(change.sheet)+' / 第 '+change.row_number+' 行':'任务保存时的信息')+' · '+h(change.date||'')+'</p>'+
        ((change.fields||['account','status']).includes('account')?'<p><strong>游戏账号：</strong>来源中 '+h(change.before.ori||'未提供')+' → 最新名单 '+h(change.after.ori)+'</p>':'')+
        ((change.fields||['account','status']).includes('status')?'<p><strong>群内状态：</strong>来源中 '+h(change.before.status||'未提供')+' → 最新名单 '+h(change.after.status)+'</p>':'')+
        '<p class="workflow-muted">最新名单位置：'+h(change.after.group_name)+' · 第 '+change.after.row_number+' 行</p></div>').join('')+'</div></details>':'';
    const issues=changes+(identity?'<h3>待处理身份</h3>'+identity:'')+(conflicts?'<h3>冲突核对</h3>'+conflicts:'')+
      (identity||conflicts?'<div class="workflow-toolbar">'+button('resolve','保存身份与冲突决定',true)+'</div>':'')+
      (!identity&&!conflicts&&!changes?'<p class="workflow-muted">当前无名单差异或待处理事项。</p>':'');
    const content={
      issues,accounts:accountDetails(p.result,'accounts'),tasks:accountDetails(p.result,'tasks'),
      excluded:p.excluded_rows.map(row=>'<p>'+h(row.player_id)+' · '+h(row.task)+' · 来源金额 '+row.total_reward+' 钻 · '+h(row.exclusion_reason)+'</p>').join('')||'<p>本次没有不发放记录。</p>',
      txt:'<p class="workflow-muted">Tab 分隔 · zoneid / uid / 301-钻石。'+(p.ready?'生成时将再次校验最新名单。':'仅显示当前已确认的部分。')+'</p><pre class="workflow-pre workflow-txt">'+h(p.result.txt_preview||'暂无可导出的账号')+'</pre>',
    };
    $('rb-body').innerHTML='<section class="workflow-card rb-preview"><div class="workflow-heading"><div><h2>核对奖励预览</h2><p class="workflow-muted">名单读取：'+h(workflowTime(p.roster_snapshot.read_at))+' · 日期：'+h(p.selection.dates.join('、'))+
      '</p></div><div class="workflow-toolbar">'+button('refresh-preview','重新读取名单')+button('choices','重新选择来源')+'</div></div>'+
      '<div class="rb-preview-summary">'+[['可发放账号',p.result.unique_accounts],['当前汇总',p.result.total_diamonds+' 钻'],['待处理身份',p.identity_issues.length],['待处理冲突',p.unresolved_conflicts.length]].map(([label,value])=>'<div><span>'+label+'</span><strong>'+value+'</strong></div>').join('')+'</div>'+
      (p.generation_difference?'<div class="workflow-notice"><strong>生成前发现名单变化，请重新核对</strong><p>原预览 '+p.generation_difference.before_total+' 钻 → 当前 '+p.generation_difference.after_total+' 钻</p></div>':'')+
      '<div class="rb-preview-tabs" role="tablist" aria-label="预览核对">'+tabs.map(([id,label])=>button('preview-tab',label,false,false,'id="rb-preview-tab-'+id+'" data-tab="'+id+'" role="tab" aria-controls="rb-preview-panel-'+id+'" aria-selected="'+(previewTab===id)+'"')).join('')+'</div>'+
      tabs.map(([id])=>'<div class="rb-preview-pane" id="rb-preview-panel-'+id+'" role="tabpanel" aria-labelledby="rb-preview-tab-'+id+'" data-rb-preview-pane="'+id+'" '+(previewTab===id?'':'hidden')+'>'+content[id]+'</div>').join('')+
      '<div class="rb-source-footer"><span class="workflow-muted">'+generationHint+'</span>'+button('generate','核对最新名单并生成 TXT 批次',true,!p.ready||Boolean(previewDraft))+'</div></section>';
  }
  function sourceLocation(row){
    return [row.sheet,row.source_filename,row.import_sheet].filter(Boolean).map(h).join(' / ');
  }
  function accountDetails(result, view){
    const tasks=new Map();
    result.accounts.forEach(account=>(account.sources||[]).forEach(row=>{const key=JSON.stringify([row.sheet,row.task]);if(!tasks.has(key))tasks.set(key,{sheet:row.sheet,task:row.task,total:0,accounts:new Set(),rows:[]});const item=tasks.get(key);item.total+=row.total_reward;item.accounts.add(account.account);item.rows.push({...row,account:account.account});}));
    const rows=items=>`<div class="reward-detail-scroll">${items.map(row=>`<div class="reward-detail-row"><strong>${h(row.task)} · ${sourceLocation(row)}</strong><p>玩家 ID：${h(row.player_id)}${row.account?` · 游戏账号：${h(row.account)}`:''}</p><p class="workflow-muted">${h(row.date)} · 基础 ${row.normal_reward} + 优秀追加 ${row.excellent_reward} + 其他 ${row.other_reward} = ${row.total_reward} 钻</p></div>`).join('')}</div>`;
    const byAccount=`<section class="reward-checklist"><h3>按人核对 · ${result.unique_accounts} 个账号 · ${result.total_diamonds} 钻</h3><p class="workflow-muted">每个游戏账号只出现一次，展开查看该账号的奖励来源。</p><div class="reward-checklist-scroll">${result.accounts.map(account=>`<details class="reward-disclosure reward-account"><summary><span>${h(account.account)}<small>${(account.sources||[]).length} 条奖励来源</small></span><strong>${account.total_diamonds} 钻</strong></summary>${rows(account.sources||[])}</details>`).join('')||'<p>当前没有可发放账号。</p>'}</div></section>`;
    const byTask=`<section class="reward-checklist"><h3>按任务核对 · ${tasks.size} 项 · ${result.total_diamonds} 钻</h3><p class="workflow-muted">按来源群和任务分别统计；同一账号参加不同任务，会分别计入对应任务人数。</p><div class="reward-checklist-scroll">${[...tasks.values()].map(item=>`<details class="reward-disclosure reward-task"><summary><span>${h(item.task)}<small>${h(item.sheet)} · ${item.accounts.size} 个账号</small></span><strong>${item.total} 钻</strong></summary>${rows(item.rows)}</details>`).join('')||'<p>当前没有可发放任务。</p>'}</div></section>`;
    if(view==='accounts')return byAccount;
    if(view==='tasks')return byTask;
    return `<div class="reward-checklist-grid">${byAccount}${byTask}</div>`;
  }
  function batchDetails(){
    const status=batchStatus(batch);
    const pending=status==='pending',voided=status==='voided';
    const manage=pending&&PlatformPermissions.canUse('reward')&&batch.can_manage!==false;
    const canRename=canRenameBatch(batch),editing=canRename&&renameDraft!==null;
    const canViewQuality=Object.keys(batch.task_versions||{}).length&&window.PlatformPermissions?.allowed?.('annotate')!==false;
    const actionNote=status==='paid'
      ? `已由 ${h(batch.paid_by)} 于 ${h(workflowTime(batch.paid_at))} 确认已发放。此记录由操作者确认。`
      : voided
        ? `已由 ${h(batch.voided_by)} 于 ${h(workflowTime(batch.voided_at))} 作废。奖励来源已释放，请使用重新生成的批次发奖。`
        : '此批次尚未确认发放。实际发奖完成后，请点击「确认已发放」。选错来源或需改标时，可作废并重新选择。';
    const taskVersions=Object.entries(batch.task_versions||{}).map(([id,entry])=>{
      const current=data.tasks.find(task=>task.id===id);
      return `<p>${h(entry.rules.name)} · 批次来源版本 ${entry.version}${current?` · 任务当前版本 ${current.version}`:''}</p>`;
    }).join('');
    return `<section class="workflow-card rb-batch-detail">
      <div class="workflow-heading"><div class="rb-batch-heading-text">
        <div class="rb-batch-title-row">
          <h2 title="${h(batch.id)}">已保存发奖批次${editing?'':` · ${h(batchTitle(batch))}`}</h2>
          ${batchBadge(batch)}
          ${canRename&&!editing?button('edit-name','编辑名称'):''}
        </div>
        ${editing?`<div class="rb-batch-rename-form">
          <input id="rb-batch-name-input" type="text" maxlength="100" aria-label="批次名称" value="${h(renameDraft)}">
          ${button('save-name','保存',true)}${button('cancel-name','取消')}
        </div>`:''}
        <p class="workflow-muted">${h(workflowTime(batch.created_at))} · ${h(batch.owner_name)} · ${h(batch.dates.join('、'))} · #${h(batch.id.slice(0,8))}</p>
      </div>${button('choices','返回来源选择')}</div>
      <div class="workflow-summary"><span>账号 <strong>${batch.unique_accounts}</strong></span><span>总额 <strong>${batch.total_diamonds} 钻</strong></span></div>
      <p class="workflow-notice">${actionNote}</p>
      <div class="workflow-toolbar rb-batch-actions">
        ${voided?'<span class="workflow-muted">已作废，TXT 下载和复制已停用</span>':
          `<a class="btn btn--primary" href="/api/reward-batches/${h(batch.id)}/download">下载 TXT</a>${button('copy-txt','复制 TXT 内容')}`}
        ${manage?button('confirm-paid','确认已发放',true)+button('void','作废批次并重新选择'):''}
        ${canViewQuality?button('view-quality','前往质量标注查看 →'):''}
      </div>
      <details open><summary>已保存 TXT 内容 · zoneid / uid / 301-钻石${voided?'（已作废，不可用于发奖）':''}</summary>
        <pre class="workflow-pre workflow-txt">${h(batch.txt_preview)}</pre></details>
      ${accountDetails(batch)}
      <details><summary>来源版本与金额</summary>${taskVersions}<pre class="workflow-pre">${h(batch.note_full)}</pre></details>
      ${versionDifferences()}
    </section>`;
  }
  function finishBatchRename(){
    renameDraft=null;
    renderHistory();
    root.querySelector('[data-rb="edit-name"]')?.focus();
  }
  async function saveBatchName(){
    if(lifecycleBusy||renameDraft===null||!canRenameBatch(batch))return;
    const input=$('rb-batch-name-input');
    const name=input.value.trim();
    if(!name){showToast('批次名称不能为空','error');input.focus();return;}
    const target=batch;
    lifecycleBusy=true;
    input.readOnly=true;
    try{
      const updated=await api(`/api/reward-batches/${target.id}/name`,{method:'PATCH',body:{expected_revision:target.revision||1,name}});
      if(batch!==target||renameDraft===null||root.classList.contains('panel--hidden'))return;
      batch={...target,...updated};
      data.batches=data.batches.map(item=>item.id===target.id?{...item,...updated}:item);
      finishBatchRename();
      showToast('批次名称已更新','success');
    }catch(e){
      if(!e.scopeChanged&&batch===target&&renameDraft!==null)showToast(e.message,'error',7000);
    }finally{
      lifecycleBusy=false;
      input.readOnly=false;
    }
  }
  function versionDifferences(){
    const differences=batch?.current_source_differences||[];
    if(!differences.length)return '';
    const labels={name:'任务名称',payout_date:'发奖日期',base_reward:'基础奖励',excellent_reward:'优秀追加',requires_count:'次数门槛',min_count:'最低次数',allow_repeat:'重复提交',announcement:'公告',ai_detect:'AI 作答识别'};
    const value=v=>v===null?'未填写':v===true?'开启':v===false?'关闭':String(v);
    return `<section class="rb-batch-differences"><h2>来源后续修改</h2><p class="workflow-notice">${batchStatus(batch)==='voided'?'以下任务在原批次生成后有改动。原批次已作废，重新生成时请核对当前任务结果。':'以下任务在生成批次后有改动。历史 TXT 保持原样，这些来源不能再次全额发放；差额或冲正需要另行核对处理。'}</p>${differences.map(d=>`<div class="workflow-subcard"><strong>${h(d.task_name)} · V${d.old_version} → V${d.current_version}</strong><p>任务计算总额：${d.old_total} → ${d.current_total??'待补齐'} 钻 · 玩家：${d.old_player_count} → ${d.current_player_count}</p>${Object.entries(d.rule_changes).map(([key,change])=>`<p>${h(labels[key]||key)}：${h(value(change.before))} → ${h(value(change.after))}</p>`).join('')}<p class="workflow-muted">任务计算总额包含当时因群内状态等原因未发放的部分，不等于应补发金额。</p></div>`).join('')}</section>`;
  }
  function otherForm(){
    otherDraft={busy:false,submission:null};
    $('rb-other').innerHTML=`<dialog id="rb-other-dialog" class="workflow-dialog" aria-label="录入独立其他奖励"><header class="rb-other-dialog-heading"><div><h2>录入独立其他奖励</h2><p class="workflow-muted">用于抽奖、小活动等。同批玩家使用相同奖励内容和每人金额，不改变反馈质量或任务基础奖励资格。</p></div><button class="btn btn--ghost rb-other-close" type="button" data-rb="cancel-other" aria-label="关闭">×</button></header><form id="rb-other-form"><div class="workflow-form-grid"><label class="workflow-field">奖励发放日期<input id="rb-other-date" type="date" required></label><label class="workflow-field">所属群<select id="rb-other-group" required><option value="">请选择</option>${data.groups.map(g=>`<option value="${h(g.id)}">${h(g.name)}</option>`).join('')}</select></label><label class="workflow-field">奖励内容<input id="rb-other-reason" maxlength="2000" placeholder="例如：每周活动参与奖" required></label><label class="workflow-field">奖励金额（每人，正整数钻石）<input id="rb-other-amount" type="number" min="1" max="2147483647" step="1" required></label></div><label class="workflow-field">玩家 playerid（每行一个）<textarea id="rb-other-players" rows="8" maxlength="2000000" placeholder="粘贴 playerid，每行一个玩家" aria-describedby="rb-other-summary" spellcheck="false" required></textarea></label><p id="rb-other-summary" class="workflow-muted" aria-live="polite"></p><div id="rb-other-errors" class="workflow-error" role="alert"></div><div class="workflow-toolbar">${button('cancel-other','取消')}${button('save-other','保存其他奖励',true)}</div></form></dialog>`;
    $('rb-other-form').onsubmit=event=>event.preventDefault();
    $('rb-other-form').oninput=()=>{$('rb-other-errors').innerHTML='';otherSummary();};
    $('rb-other-dialog').oncancel=event=>{
      event.preventDefault();
      if(!otherDraft?.busy){otherDraft=null;$('rb-other').innerHTML='';}
    };
    otherSummary();$('rb-other-dialog').showModal();
  }
  function otherSummary(){
    const count=$('rb-other-players').value.split(/\r\n|\r|\n/).filter(line=>line.trim()).length;
    const amount=Number($('rb-other-amount').value);
    $('rb-other-summary').textContent=Number.isInteger(amount)&&amount>0?`已填 ${count} 行 · 每人 ${amount} 钻 · 合计 ${count*amount} 钻；保存时核对名单，空行会忽略。`:`已填 ${count} 行 · 请填写每人奖励金额。空行会忽略。`;
  }
  async function saveOther(){
    if(!otherDraft||otherDraft.busy||!PlatformPermissions.canUse('reward')||!$('rb-other-form').reportValidity())return;
    const draft=otherDraft,form=$('rb-other-form');
    const body={payout_date:$('rb-other-date').value,source_id:$('rb-other-group').value,
      reason:$('rb-other-reason').value,amount:Number($('rb-other-amount').value),player_ids_text:$('rb-other-players').value};
    const fingerprint=JSON.stringify(body);
    if(draft.submission?.fingerprint!==fingerprint)draft.submission={fingerprint,key:createGenerationKey()};
    draft.busy=true;$('rb-other-errors').innerHTML='';
    form.querySelectorAll('input,select,textarea,button').forEach(input=>input.disabled=true);
    const saveButton=form.querySelector('[data-rb="save-other"]');saveButton.textContent='正在核对并保存…';
    try{
      const result=await api('/api/reward-batches/other-rewards/bulk',{method:'POST',body:{...body,idempotency_key:draft.submission.key}});
      $('rb-other-dialog').close();$('rb-other').innerHTML='';otherDraft=null;
      showToast(`已保存 ${result.count} 位玩家的其他奖励，共 ${result.total_diamonds} 钻`,'success');await open();
    }catch(err){
      if(!err.scopeChanged&&otherDraft===draft){
        const issues=err.detail?.issues||[];
        $('rb-other-errors').innerHTML=`<p>${h(err.message)}</p>${issues.length?`<ul>${issues.map(issue=>`<li>第 ${issue.line_number} 行：${h(issue.player_id)} · ${h(issue.message)}</li>`).join('')}</ul>`:''}`;
      }
      throw err;
    }finally{
      draft.busy=false;
      if(otherDraft===draft){form.querySelectorAll('input,select,textarea,button').forEach(input=>input.disabled=false);saveButton.textContent='保存其他奖励';}
    }
  }
  async function acceptImport(identifier,explicitDates){
    const epoch=scopeEpoch;
    dates=new Set(explicitDates);selectedImports.add(identifier);preview=null;rewardTab='create';
    generationKey=null;previewDraft=null;
    await open();
    if(epoch!==scopeEpoch)return;
    showToast('已保留导入映射和所选日期，请核对奖励来源后预览最新名单','success');
  }
  root.addEventListener('change',event=>{
    const input=event.target;
    if(!input.matches('[data-rb-identity],[data-rb-identity-skip],[data-conflict-row],[data-conflict-reviewed]'))return;
    if(input.matches('[data-conflict-row]'))input.closest('[data-conflict]').querySelector('[data-conflict-reviewed]').checked=false;
    previewDraft=readPreviewDraft();
    root.querySelector('[data-rb=generate]').disabled=true;
  });
  root.addEventListener('keydown',async event=>{
    if(event.target.id!=='rb-batch-name-input'||event.isComposing||!['Enter','Escape'].includes(event.key))return;
    event.preventDefault();
    if(lifecycleBusy||renameDraft===null)return;
    if(event.key==='Enter')await saveBatchName();
    else finishBatchRename();
  });
  function readPreviewDraft(){
    const identities={...preview.identity_choices};
    root.querySelectorAll('[data-rb-identity]').forEach(input=>{identities[input.dataset.rbIdentity]=input.value;});
    root.querySelectorAll('[data-rb-identity-skip]').forEach(input=>{
      identities[input.dataset.rbIdentitySkip]=input.checked?SKIP_IDENTITY_CHOICE:'';
    });
    const conflicts=Object.fromEntries([...root.querySelectorAll('[data-conflict]')].map(group=>[
      group.dataset.conflict,{
        reviewed:group.querySelector('[data-conflict-reviewed]').checked,
        rows:[...group.querySelectorAll('[data-conflict-row]:checked')].map(input=>input.dataset.conflictRow),
      },
    ]));
    return {identities,conflicts};
  }
  root.addEventListener('click',async e=>{
    const b=e.target.closest('[data-rb]');if(!b||b.disabled||lifecycleBusy||previewBusy||otherDraft?.busy)return;
    const epoch=scopeEpoch;
    const previewAction=['preview','refresh-preview','resolve','generate'].includes(b.dataset.rb);
    const controls=previewAction?[...root.querySelectorAll('.rb-preview-pane :is(input,select):not(:disabled)')]:[];
    if(previewAction){
      previewBusy=true;
      controls.forEach(input=>input.disabled=true);
    }
    b.disabled=true;
    try{
      const action=b.dataset.rb;
      if(action==='feature-tab'){
        renameDraft=null;rewardTab=b.dataset.tab;render();return;
      }
      if(action==='preview-tab'){
        previewTab=b.dataset.tab;
        root.querySelectorAll('[data-rb=preview-tab]').forEach(tab=>tab.setAttribute('aria-selected',String(tab===b)));
        root.querySelectorAll('[data-rb-preview-pane]').forEach(panel=>panel.hidden=panel.dataset.rbPreviewPane!==previewTab);
        return;
      }
      if(action==='edit-name'){
        if(canRenameBatch(batch)){
          renameDraft=batchTitle(batch);renderHistory();$('rb-batch-name-input').focus();
        }
        return;
      }
      if(action==='save-name'){await saveBatchName();return;}
      if(action==='cancel-name'){if(renameDraft!==null)finishBatchRename();return;}
      if(action==='void'||action==='confirm-paid'){
        if(!batch||batchStatus(batch)!=='pending'||batch.can_manage===false||!PlatformPermissions.canUse('reward'))return;
        const target=batch,epoch=scopeEpoch;
        lifecycleBusy=true;
        const message=action==='void'?`确认此批次尚未实际发放，并作废？\n${target.dates.join('、')} · ${target.unique_accounts} 个账号 · ${target.total_diamonds} 钻\n作废后释放奖励来源，返回重新选择。已下载的旧 TXT 请停止使用。`:
          `确认已经按本批次 TXT 完成实际发放？\n${target.dates.join('、')} · ${target.unique_accounts} 个账号 · ${target.total_diamonds} 钻\n确认后关联质量标注任务显示“已结算”，此批次不能再作废。`;
        if(!await workflowConfirm(message,action==='void'?'作废批次':'确认已发放')||scopeEpoch!==epoch||batch?.id!==target.id)return;
        renameDraft=null;
        batch=await api(`/api/reward-batches/${target.id}/${action}`,{method:'POST',body:{expected_revision:target.revision||1,confirmed:true}});
        data.batches=data.batches.map(item=>item.id===batch.id?{...item,...batch}:item);
        if(action==='void'){
          dates=new Set(target.dates);selectedTasks.clear();selectedOthers.clear();selectedImports.clear();preview=null;batch=null;generationKey=null;rewardTab='create';
          await open();showToast('批次已作废，请重新选择奖励来源','success');
        }else{render();showToast('已确认发放，关联质量标注任务已结算','success');}
      }
      if (action === 'copy-txt' && batch && batchStatus(batch) !== 'voided') {
        const text = batch.txt_preview;
        let copied = false;
        try {
          const clipboard = navigator.clipboard;
          if (typeof clipboard?.writeText === 'function') {
            await clipboard.writeText(text);
            copied = true;
          }
        } catch {
          // The Clipboard API may be blocked even when it is available.
        }

        if (!copied) {
          let textarea;
          try {
            textarea = document.createElement('textarea');
            textarea.readOnly = true;
            textarea.value = text;
            textarea.style.position = 'fixed';
            textarea.style.left = '-9999px';
            textarea.style.top = '0';
            document.body.appendChild(textarea);
            textarea.select();
            textarea.setSelectionRange(0, textarea.value.length);
            copied = document.execCommand('copy');
          } catch {
            // Some browsers also block the fallback copy command.
          } finally {
            textarea?.remove();
          }
        }

        if (copied) {
          showToast('已复制本批次 TXT 内容', 'success');
        } else {
          showToast('复制失败，请手动全选下方 TXT 内容复制', 'error');
        }
      }
      if(action==='view-quality'){
        const taskIds=Object.keys(batch?.task_versions||{});
        await switchMode('annotate',{home:true});
        if(taskIds.length===1){
          const entries=$('group-tasks-panel')?.querySelectorAll('#gw-task-list [data-gw="view"]')||[];
          [...entries].find(entry=>entry.dataset.id===taskIds[0])?.click();
        }
        return;
      }
      if(action==='refresh')await open();
      if(action==='delete-import'){
        const item=data.imports.find(i=>i.id===b.dataset.id);
        if(!item?.can_delete)return;
        if(!await workflowConfirm(`删除导入“${item.filename}”？删除后不能再用于新批次，已生成批次与防重复发放记录仍会保留。`,'删除导入'))return;
        await api(`/api/reward-batches/imports/${item.id}`,{method:'DELETE'});
        selectedImports.delete(item.id);if(typeof rrState!=='undefined'&&rrState.sessionId===item.id)rrReset(false);
        await open();showToast('已删除该表格导入','success');
      }
      if(action==='refresh-preview'){
        preview=await api('/api/reward-batches/previews',{method:'POST',body:preview.selection});generationKey=createGenerationKey();previewTab='issues';previewDraft=null;render();
      }
      if(action==='choices'){preview=null;generationKey=null;rewardTab='create';await open();}
      if(action==='other')otherForm();
      if(action==='cancel-other'){otherDraft=null;$('rb-other').innerHTML='';}
      if(action==='save-other')await saveOther();
      if(action==='preview'){
        preview=await api('/api/reward-batches/previews',{method:'POST',body:currentSelection()});generationKey=createGenerationKey();previewTab='issues';previewDraft=null;render();
      }
      if(action==='resolve'){
        const {conflicts,identities}=readPreviewDraft();
        const selections=Object.fromEntries(Object.entries(conflicts).filter(([,item])=>item.reviewed).map(([id,item])=>[id,item.rows]));
        const identity_choices=Object.fromEntries(Object.entries(identities).filter(([,choice])=>choice));
        preview=await api(`/api/reward-batches/previews/${preview.id}`,{method:'PUT',body:{expected_revision:preview.revision,selections,identity_choices}});generationKey=createGenerationKey();previewDraft=null;render();
      }
      if(action==='generate'&&preview?.ready&&!previewDraft){
        generationKey ||= createGenerationKey();
        batch=await api(`/api/reward-batches/previews/${preview.id}/generate`,{method:'POST',body:{expected_revision:preview.revision,idempotency_key:generationKey}});
        if(!data.batches.some(item=>item.id===batch.id))data.batches.push(batch);
        preview=null;rewardTab='batches';render();
        showToast('批次已保存，可下载 TXT','success');
      }
      if(action==='history'){
        renameDraft=null;rewardTab='batches';
        render();
        if(!batch&&data.batches.length){
          const target=data.batches.at(-1);
          const loaded=await api(`/api/reward-batches/${encodeURIComponent(target.id)}`);
          if(rewardTab==='batches'&&!batch){batch=loaded;render();}
        }
      }
      if(action==='batch'){
        if(renameDraft!==null){renameDraft=null;renderHistory();}
        batch=await api(`/api/reward-batches/${encodeURIComponent(b.dataset.id)}`);
        renameDraft=null;rewardTab='batches';render();
      }
    }catch(err){
      if(['void','confirm-paid'].includes(b.dataset.rb)&&batch&&!err.scopeChanged){
        try{batch=await api(`/api/reward-batches/${batch.id}`);render();}catch(refreshError){if(refreshError.scopeChanged)return;}
      }
      if(err.detail?.preview){preview=err.detail.preview;generationKey=createGenerationKey();previewTab='issues';previewDraft=null;render();}
      if(!err.scopeChanged)showToast(err.message,'error',7000);
    }finally{
      if(previewAction&&epoch===scopeEpoch)previewBusy=false;
      controls.forEach(input=>{if(input.isConnected)input.disabled=false;});
      if(['void','confirm-paid'].includes(b.dataset.rb))lifecycleBusy=false;
      if(b.isConnected)b.disabled=false;
    }
  });
  window.addEventListener?.('group-management-scope-changed',()=>{
    scopeEpoch++;data={tasks:[],other_rewards:[],imports:[],groups:[],batches:[]};
    dates.clear();selectedTasks.clear();selectedOthers.clear();selectedImports.clear();
    preview=null;batch=null;generationKey=null;otherDraft=null;rewardTab='create';previewDraft=null;previewBusy=false;renameDraft=null;
    if(typeof rrReset==='function'){rrReset(false);$('rr-wizard-parking').append($('rr-wizard'));}
    root.innerHTML='';
    if(!root.classList.contains('panel--hidden'))open();
  });
  return {open,acceptImport};
})();
