const crewChoice=(value,label,sel)=>`<option value="${e(value)}" ${String(sel)===String(value)?'selected':''}>${e(label)}</option>`;
const crewFilterTitles={hit:'拟清退',safe:'保护跳过',unknown:'数据待核对',keep:'未命中'};
function crewRulePage(){
 const gid=crewGid,plan=crewRules[gid],r=plan.draft,gs=groups.filter(g=>scopeOK(g.id));
 const check=crewEvaluate(gid,r,plan.clock);
 return `<div class="stack">${gs.length>1?`<div class="crew-groups">${gs.map(g=>`<button onclick="crewSetG('${g.id}')" class="card ${gid===g.id?'crew-active':''}">${groupGlyph(g)}<div class="grow"><b>${g.name}</b><div class="hint">${members(g.id).length} 在群 · ${crewRules[g.id].enabled?'已启用自动清退':'未启用自动清退'}</div></div>${g.id===gid?icon('checkCircle',17):''}</button>`).join('')}</div>`:''}
 <div class="crew-grid">
 <section class="card pad crew-edit">
 <div class="between"><h2>${group(gid).short} · 清退条件</h2>${btn('重置草稿','crewReset()','link','refresh')}</div>
 <div class="between"><span class="muted small">以下条件</span><div class="seg">${['all','any'].map((v,i)=>`<button class="${r.join===v?'active':''}" onclick="crewDraft().join='${v}';crewRedraw()">${i?'满足任一':'全部满足'}</button>`).join('')}</div></div>
 <div class="crew-conditions">${r.criteria.map((c,i)=>crewLine(c,i)).join('')}</div>
 ${r.criteria.length<5?`<div>${btn('添加条件','crewAddLine()','link','plus')}</div>`:''}
 ${crewUsesHistory(r)?`<label class="field">统计期 · 历史发奖日<select aria-label="统计期" onchange="crewDraft().period=Number(this.value);crewRedraw()">${[1,2,3].map(i=>crewChoice(i,'最近 '+i+' 期　'+(histDates.length<i?'期次不足':histDates.slice(0,i).reverse().map(dateMD).join('、')),r.period)).join('')}</select></label>`:''}
 <div class="divider"></div>
 <div class="between"><h3>保护设置</h3>${btn('保留名单 '+r.exclude.length,'crewExempt()','link','shield')}</div>
 <label class="row crew-grace">入群不足<input type="number" min="0" max="3650" step="1" aria-label="新人保护天数" value="${r.grace??''}" oninput="crewDraft().grace=this.value===''?null:Number(this.value);crewSync()">天的新人先保留</label>
 <p class="hint">自动跳过缺少指标或奖励待发放的成员。设有保护期时，入群时间不明也会跳过。${gid==='hero'?'仅有入群月份的成员按月末计算。':''}</p>
 <div class="divider"></div>
 <div class="between"><h3>周期执行</h3>${plan.enabled?pill('已启用','green'):pill(plan.saved?'已暂停':'默认关闭')}</div>
 <div class="form-grid crew-schedule"><label class="field">执行频率<select aria-label="执行频率" onchange="crewDraft().freq=this.value;crewSync()">${Object.entries(crewFreq).map(([v,l])=>crewChoice(v,l,r.freq)).join('')}</select></label><label class="field">首次执行日<input type="date" min="${plan.clock}" max="2099-12-31" value="${r.start}" aria-label="首次执行日" onchange="crewDraft().start=this.value;crewSync()"></label></div>
 <div class="hint" id="crew-sched-desc">${crewScheduleText()}</div>
 <div class="crew-actions">${btn('仅执行一次',`crewConfirm('手动')`,'','checkCircle')}${btn(plan.enabled?'更新自动计划':'启用自动清退',`crewConfirm('自动')`,'primary','clock')}</div>
 </section>
 <div class="card crew-results"><div class="between blockHead"><div><h2>清退预览</h2><p class="hint">${group(gid).name} · ${plan.clock} 当前名单</p></div>${btn('数据口径','crewHelp()','link','help')}</div>
 <div id="crew-results">${crewResultMarkup(check)}</div></div></div>
 ${plan.enabled?`<div class="notice between"><span>生效中　${e(crewText(plan.saved))} · 下次 ${plan.next}</span>${btn('查看自动计划',`crewGo('plans')`,'small')}</div>`:''}</div>`
}
function crewScheduleText(){
 const r=crewDraft(),a=crewRules[crewGid];
 if(crewCheck(r,a.clock))return e(crewCheck(r,a.clock));
 return `${crewDueNow(r.start)?'启用时先执行首轮':r.start+' 09:00 首轮'}，之后${crewFreq[r.freq]} 09:00 执行。下一轮 ${crewNext(r.freq,r.start,r.start)}。`
}
function crewLine(c,i){
 const m=crewMetrics[c.k],n=i+1;
 return `<div class="crew-cond"><select aria-label="条件 ${n} 指标" onchange="crewSetMetric(${i},this.value)">${Object.entries(crewMetrics).map(([k,v])=>crewChoice(k,v[0],c.k)).join('')}</select>
 ${m[1]?`<select aria-label="条件 ${n} 比较" onchange="crewDraft().criteria[${i}].op=this.value;crewSync()">${[['lt','小于'],['le','不高于'],['eq','等于'],['ge','至少'],['gt','大于']].map(([k,l])=>crewChoice(k,l,c.op)).join('')}</select>
 <label class="crew-num"><input type="number" min="0" max="${m[1]==='%'?100:1000000}" step="1" aria-label="条件 ${n} 数值" value="${c.n??''}" oninput="crewDraft().criteria[${i}].n=this.value===''?null:Number(this.value);crewSync()"><span>${m[1]}</span></label>`:`<span class="hint" style="grid-column:span 2">${c.k==='none'?'仅明确选择时使用':'只计明确未更新'}</span>`}
 ${crewDraft().criteria.length>1?ib('close',`crewDraft().criteria.splice(${i},1);crewRedraw()`,'移除条件 '+n):'<span></span>'}</div>`
}
function crewReset(){const a=crewRules[crewGid];a.draft=crewDefaults(crewGid);a.draft.start=a.clock;crewRedraw()}
function crewSetMetric(i,key){crewDraft().criteria[i]={k:key,n:crewMetrics[key][2],op:'lt'};crewRedraw()}
function crewAddLine(){
 const r=crewDraft(),k=['valid','count','chat','rate','good','info','none'].find(k=>!r.criteria.some(x=>x.k===k));if(!k||r.criteria.length>=5)return;
 r.criteria.push({k,op:'lt',n:crewMetrics[k][2]});crewRedraw()
}
function crewRedraw(){crewFilterReset();render()}
function crewSync(){
 crewFilterReset();byId('crew-results').innerHTML=crewResultMarkup(crewEvaluate(crewGid,crewDraft(),crewDay(crewGid)));
 byId('crew-sched-desc').innerHTML=crewScheduleText()
}
function crewSwitch(k){
 crewFilter=k;crewSearch='';crewLimit=40;
 byId('crew-results').innerHTML=crewResultMarkup(crewEvaluate(crewGid,crewDraft(),crewDay(crewGid)))
}
function crewResultMarkup(b){
 const r=crewDraft(),err=crewCheck(r,'');
 if(err)return `<div class="pad"><div class="notice">${e(err)}</div></div>`;
 const n=b.rows.length,channel=crewChannel(crewGid);
 return `<div class="crew-metrics">${Object.entries(crewFilterTitles).map(([k,t])=>`<button class="${k===crewFilter?'current':''}" onclick="crewSwitch('${k}')"><span>${t}</span><b>${b[k].length}</b></button>`).join('')}</div>
 <div class="crew-outcome"><div class="row"><span>在群 <b>${n}</b></span>${icon('arrow')}<strong>${n-b.hit.length} 人</strong><span class="hint">按当前规则预估</span></div><div class="hint">本次清退会生成 ${b.hit.length} 条 ${channel} 待办</div></div>
 ${r.criteria.some(c=>c.k==='none')?'<div class="notice crew-note">“无关联记录”只表示在所选期次找不到已关联的任务，可能含未匹配记录。建议先查看名单。整个群缺数据的期次仍跳过。</div>':''}
 <div class="between crew-search"><b>${crewFilterTitles[crewFilter]}名单</b><input type="search" placeholder="搜索玩家、账号" aria-label="搜索清退预览" oninput="crewSearch=this.value;crewLimit=40;crewListRefresh()"></div>
 <div id="crew-hits">${crewList(b)}</div>`
}
function crewListRefresh(){byId('crew-hits').innerHTML=crewList(crewEvaluate(crewGid,crewDraft(),crewDay(crewGid)))}
function crewList(b){
 const r=crewDraft(),rows=b[crewFilter].filter(x=>[x.p.name,x.pid,crewAccount(x.p,crewGid),x.p.ori].join(' ').toLowerCase().includes(crewSearch.toLowerCase().trim()));
 return rows.length?`<div class="table-wrap crew-table"><table><thead><tr><th>玩家 / 社群账号</th>${r.criteria.map(c=>`<th>${crewMetrics[c.k][0]}</th>`).join('')}<th>${crewFilter==='hit'?'预计处理':'状态说明'}</th><th>操作</th></tr></thead><tbody>${rows.slice(0,crewLimit).map(({pid,p,reason,cols,state})=>`<tr class="clickable" onclick="openPlayer('${pid}')"><td><div class="row" style="flex-wrap:nowrap">${avatar(p)}<div><b>${e(p.name)}</b><div class="hint">${e(crewAccount(p,crewGid)||pid)}</div></div></div></td>${cols.map(c=>`<td class="${c.hit?'crew-low':''}">${e(c.display)}</td>`).join('')}<td>${state==='hit'?pill(p.groups.length>1?'仅退本群':'退群','amber'):`<span class="hint">${e(reason)}</span>`}</td>
 <td onclick="event.stopPropagation()">${state==='hit'||r.exclude.includes(pid)?btn(state==='hit'?'保留':'解除保留',`crewExcept('${pid}')`,'link'):btn('档案',`openPlayer('${pid}')`,'link')}</td></tr>`).join('')}</tbody></table></div>
 <div class="between crew-result-foot"><span class="hint">${crewSearch?'匹配 '+rows.length+' 人 · 搜索不改变执行范围':'共 '+rows.length+' 人 · 点击玩家查看档案'}</span>${rows.length>crewLimit?btn('加载更多','crewLimit+=40;crewListRefresh()','small'):''}</div>`:empty(crewSearch?'未找到匹配玩家':crewFilter==='hit'&&b.unknown.length?'暂无命中，可查看「数据待核对」或调整条件':'暂无'+crewFilterTitles[crewFilter]+'成员')
}
function crewExcept(pid){
 const r=crewDraft(),s=new Set(r.exclude);if(s.has(pid))s.delete(pid);else s.add(pid);r.exclude=[...s];crewSearch='';render();
}
let crewExSet;
function crewExempt(){
 crewExSet=new Set(crewDraft().exclude);modal('保留名单 · '+group(crewGid).short,`<div class="stack"><p class="hint">勾选成员将跳过本次和后续按该规则的清退。已有计划须更新后生效。</p><input id="crew-ex-search" type="search" placeholder="搜索玩家姓名、账号" oninput="crewExView()"><div id="crew-ex-list" style="max-height:43vh;overflow:auto"></div></div>`,btn('取消','closeModal()')+btn('应用到草稿','crewDraft().exclude=[...crewExSet];closeModal();crewRedraw()','primary'),525);crewExView()
}
function crewExView(){
 const q=byId('crew-ex-search').value.toLowerCase().trim();
 byId('crew-ex-list').innerHTML=members(crewGid).sort((a,b)=>Number(crewExSet.has(b.id))-Number(crewExSet.has(a.id))).filter(p=>[p.name,p.id,crewAccount(p,crewGid)].join(' ').toLowerCase().includes(q)).map(p=>`<label class="row crew-ex"><input type="checkbox" ${crewExSet.has(p.id)?'checked':''} onchange="if(this.checked)crewExSet.add('${p.id}');else crewExSet.delete('${p.id}')">${avatar(p)}${e(p.name)}<span class="hint">${e(crewAccount(p,crewGid))}</span></label>`).join('')||empty('未找到匹配玩家')
}
function crewHelp(){
 drawer('清退条件与保护设置',`<div class="stack intro"><div class="notice">按平台登记数据试算。启用自动计划后，每次到期都会重新筛选并直接更新在群状态，启用前请核对统计范围和保留名单。</div>
 <h3>只处理当前群</h3><p>清退会结束该群的在群状态。玩家档案、任务、奖励和其他群的身份都保留。手动勾选清退独立于自动规则。</p>
 <h3>名单指标</h3><p>近两月发言数和名单任务数取自本群最近登记的数据。不同群的任务统计周期可能不同，不将名单任务数当作自然月完成数。资料未更新只认明确的否。</p>
 <h3>历史任务指标</h3><p>可选最近 1 至 3 期。按发奖日归档，每条有效反馈计一条。有效率按反馈有效标记计算，优秀率按优秀奖励标记计算。所在群的历史记录不足时应先核对。</p>
 <h3>如何处理缺失数据</h3><p>已选指标缺失、相关标记不完整、设置保护期但无法判断入群日期时，先保留。只有明确选择“无关联任务记录”，才会考虑入群早于统计期且没有匹配记录的成员。缺少整群数据的期次仍不作判断。</p>
 <h3>处理后需要做什么</h3><p>在处理名单核对渠道账号、角色和原因。按名单到 Discord 或 WhatsApp 操作后，回来勾选已处理。平台不直接修改外部群。下载的名单请妥善保管。</p></div>`,btn('明白了','closeDrawer()','primary'),570)
}
