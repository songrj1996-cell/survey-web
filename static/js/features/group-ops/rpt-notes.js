/* 按周报截止日和群组存档。内部备注在预览时默认隐藏。 */
const rnSections=[
 ['topic','本周聊天话题','chat','成员讨论了什么？记录主题和不同看法。'],
 ['focus','关注问题与处理','alert','分别写明现象、可能原因、已采取的措施和待验证事项。'],
 ['plan','运营计划与预期','calendar','接下来准备做什么？用哪些变化判断是否达到预期？'],
 ['action','补人、移出与警告','users','记录本期补人需求、移出与警告情况及后续安排。'],
 ['profile','玩家画像结论','bars','概括本群玩家特征、样本偏差及待补充人群。'],
 ['player','玩家属性备注','user','仅使用玩家代号，记录需跟进的偏好或属性变化。',true],
 ['private','私信事件','shield','只写必要的事件摘要、处理结果和后续安排。',true]
];

let rnSelected='g1';
function rnGroups(){return groups.filter(g=>scopeOK(g.id))}
function rnGroup(){return rnGroups().find(g=>g.id===rnSelected)||rnGroups()[0]}

function rnNote(gid){
 const source=db.notes?.[rpWeek]?.[gid]||{};
 return Object.fromEntries(rnSections.map(([key])=>[key,String(source[key]||'').trim()]));
}
function rnCount(gid){return Object.values(rnNote(gid)).filter(Boolean).length}
function rnBadge(gid){
 return rnCount(gid)?pill('已登记','blue'):pill('未填写');
}
function rnField(item,notes,gid){
 const [key,title,symbol,hint,internal]=item;
 const value=notes[key],text=value?`<p class="rn-content">${e(value)}</p>`:`<p class="rn-missing">${e(hint)}</p>`;
 return `<article class="rn-row"><div class="rn-icon">${icon(symbol,17)}</div><div class="grow"><div class="between"><h3>${e(title)} ${internal?'<small>仅内部</small>':''}</h3>
 ${btn(value?'编辑':'填写',`rnEdit('${gid}','${key}')`,'link',value?'edit':'plus')}</div>
 ${internal&&value?`<details><summary>查看内部摘要</summary>${text}</details>`:text}</div></article>`;
}
function rnPage(){
 const g=rnGroup(),notes=rnNote(g.id),n=rnCount(g.id),all=rnGroups();
 return `<div class="card rn-main">
 ${all.length>1?`<div class="tabs rn-tabs">${all.map(x=>`<button class="${g.id===x.id?'active':''}" onclick="rnSelected='${x.id}';render()"><i style="--gc:${x.color}" class="dot"></i>${e(x.short)} <small>${rnCount(x.id)}/${rnSections.length}</small></button>`).join('')}</div>`:''}
 <div class="rn-header"><div class="between"><div class="row"><h2>${e(g.name)} · 运营记录</h2>${rnBadge(g.id)}</div>
 ${btn(n?'编辑本群记录':'填写本群记录',`rnEdit('${g.id}')`,'primary small','edit')}</div>
 <div class="hint">${e(rpWeek)} 周报 · 已填 ${n} / ${rnSections.length} 项。未填写表示暂无记录，不代表未发生。</div></div>
 <div class="rn-columns"><div>${rnSections.slice(0,3).map(x=>rnField(x,notes,g.id)).join('')}</div><div>${rnSections.slice(3).map(x=>rnField(x,notes,g.id)).join('')}</div></div>
 </div>`;
}
function rnEdit(gid,focus='',fromPreview=false){
 if(!scopeOK(gid)||!group(gid))return;
 const notes=rnNote(gid);
 const fields=rnSections.map(([key,label,symbol,hint,internal])=>{
   const rows=Math.min(8,Math.max(3,Math.ceil(notes[key].length/38)+1));
   return `<label class="field rn-label" for="rn-input-${key}"><span class="row">${icon(symbol)}<b>${e(label)}</b>${internal?pill('周报默认隐藏'):''}</span>
    <textarea id="rn-input-${key}" rows="${rows}" maxlength="4000" placeholder="${e(hint)}">${e(notes[key])}</textarea></label>`;
 }).join('');
 const cancel=fromPreview?'rnPreview()':'closeDrawer()';
 drawer('编辑运营记录',`<div class="stack"><div class="between"><h2>${e(group(gid).name)}</h2>${pill(rpWeek+' 归档','blue')}</div>
 <div class="notice">仅修改当前群本期的运营记录。请勿填写真实姓名、联系方式或私信原文。</div>${fields}</div>`,
 btn('取消',cancel)+btn('保存并预览',`rnSave('${gid}',true)`)+btn('保存记录',`rnSave('${gid}')`,'primary','check'),690);
 if(focus){
    const node=byId('rn-input-'+focus);
    node?.focus({preventScroll:true});
    node?.closest('.field')?.scrollIntoView({block:'center'});
 }
}
function rnSave(gid,preview=false){
 if(!scopeOK(gid)||!group(gid))return;
 const notes=Object.fromEntries(rnSections.map(([key])=>[key,byId('rn-input-'+key).value.trim()]));
 if(!Object.values(notes).some(Boolean)&&!rnCount(gid))return toast('请至少填写一项运营记录');
 if(JSON.stringify(rnNote(gid))!==JSON.stringify(notes)){
   db.notes??={};
   (db.notes[rpWeek]??={})[gid]=notes;
   logAction('保存运营记录 · '+group(gid).short+' · '+rpWeek);
 }
 rnSelected=gid;closeDrawer();render();
 if(preview)rnPreview();
 toast('已更新本期运营记录');
}
function rnNarrative(showInternal=false){
 return rnGroups().map(g=>{
   const notes=rnNote(g.id),entries=rnSections.filter(([k,,,,sensitive])=>notes[k]&&(!sensitive||showInternal));
   return `<section class="rn-section" style="--gc:${g.color}"><div class="between">
   <div class="row"><h2>${e(g.name)}</h2>${rnBadge(g.id)}</div>
   ${btn('编辑本群',`rnEdit('${g.id}','',true)`,'link','edit')}</div>
   ${entries.length?entries.map(([key,title,,,sensitive])=>`<div class="rn-detail"><h3>${e(title)} ${sensitive?pill('内部','amber'):''}</h3><p class="rn-content">${e(notes[key])}</p></div>`).join(''):`<p class="rn-missing">${rnCount(g.id)?'本期仅有内部备注，当前已隐藏。':'本期暂无运营记录。'}</p>`}
   </section>`;
 }).join('');
}
function rnPreview(){
 drawer('周报预览',`<div class="stack rn-report"><div class="between"><div><div class="hint">周报日期 · ${e(rpWeek)}</div>
 <h2>${e(scopeLabel())}运营周报</h2></div>${pill('内部预览','purple')}</div>
 <div class="notice">任务、回复与奖励按登记发奖日归档，不能据此推算自然周内的提交量或聊天活跃度。以下摘要取自各群本期运营记录。</div>
 <h2>任务与奖励 · ${dateMD(rpDate)} 发奖期</h2>${rpSummaryHTML()}${rpPreviewBits()}
 <div class="between rn-subhead"><h2>分群运营记录</h2><label class="row small"><input type="checkbox" onchange="byId('rn-preview-groups').innerHTML=rnNarrative(this.checked)">显示玩家备注和私信事件</label></div>
 <div id="rn-preview-groups">${rnNarrative()}</div></div>`,btn('关闭预览','closeDrawer()'),990);
}
