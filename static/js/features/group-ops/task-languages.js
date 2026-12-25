const taskLanguages={zh:'中文',en:'English',id:'印尼语'};
const surveyMarker='【问卷链接】';

function taskCopyDraft(t){
 const source=t.archive?taskLanguageImport(t.note).localizations:(t.localizations||{});
 const result={};
 for(const [code,entry] of Object.entries(source)){
  // Never reuse a previous survey in a new task, even if a note contained several forms.
  let text=(entry.text||'').replaceAll('[问卷链接]',surveyMarker);
  const urls=[entry.link,...Object.values(t.surveyLinks||{}),...taskSurveyLinks(text)];
  for(const url of urls.filter(Boolean).sort((a,b)=>b.length-a.length))text=text.replaceAll(url,surveyMarker);
  if(text.trim())result[code]={text,link:''};
 }
 return result;
}

function taskValidLink(link){
 if(link.length>2048||!/^https?:\/\/[^/]/i.test(link)||/[\s\\<>"\x00-\x1f\x7f]/.test(link))return false;
 try{
  const url=new URL(link);
  return !!url.hostname&&!url.username&&!url.password&&!/^https?:\/\/[^/?#]*@/i.test(link)&&url.port!=='0';
 }catch{return false}
}
function taskCopyKey(t,g){
 return JSON.stringify([Object.keys(taskLanguages).map(k=>t.localizations?.[k]?.text||''),t.surveyLinks?.[g]||'']);
}
// Earlier drafts kept the form link on a language. Only move a link when the
// original group announcement, or the selected language, identifies it.
function taskPrepareCopy(t){
 const copies=t.localizations||{};
 if(t.type!=='社群活动'&&t.type!=='运营事务'){
  t.surveyLinks??={};
  const urls=[...new Set(Object.values(copies).map(x=>x.link).filter(Boolean))];
  for(const g of t.groups){
   const used=urls.filter(link=>t.notices?.[g]?.includes(link));
   const language=taskDefaultLanguage(copies,g);
   const address=used.length===1?used[0]:!used.length?copies[language]?.link:'';
   if(!t.surveyLinks[g]&&address)t.surveyLinks[g]=address;
  }
  for(const item of Object.values(copies)){
   item.text=item.text.replaceAll('[问卷链接]',surveyMarker);
   if(item.link&&Object.values(t.surveyLinks).includes(item.link)){
    item.text=item.text.replaceAll(item.link,surveyMarker);
    item.link='';
   }
  }
 }
 t.originalCopy=Object.fromEntries(t.groups.map(g=>[g,taskCopyKey(t,g)]));
}
function taskDefaultLanguage(copies,g){
 return [g==='wa'?'id':'en','zh','en','id'].find(key=>copies[key]?.text?.trim());
}
function taskCopyMessage(text,link){
 if(!text?.trim())return '';
 text=text.replaceAll('[问卷链接]',surveyMarker);
 if(!link)return text;
 if(text.includes(surveyMarker))return text.replaceAll(surveyMarker,()=>link);
 return text.includes(link)?text:text+'\n\n'+link;
}
function taskGroupDraft(t,g,code){
 const choices=t.localizations||{};
 code=code||taskDefaultLanguage(choices,g);
 return taskCopyMessage(choices[code]?.text,t.surveyLinks?.[g]||choices[code]?.link);
}
function taskLanguageSelect(t,g){
 const options=Object.keys(taskLanguages).filter(code=>t.localizations?.[code]?.text?.trim());
 if(!options.length||!group(g))return '';
 return `<select aria-label="${e(group(g).short)} 选用文案" data-target="${e(g)}"
  onchange="tskEl('draft-'+this.dataset.target).value=taskGroupDraft(tskDraft,this.dataset.target,this.value);this.selectedIndex=0">
  <option value="" disabled selected>选用文案</option>${options.map(k=>`<option value="${k}">${taskLanguages[k]}</option>`).join('')}</select>`;
}

function taskLanguageCards(t){
 const {source,localizations,other}=t.archive?taskLanguageImport(t.note):{localizations:t.localizations||{}};
 const available=Object.keys(taskLanguages).filter(code=>localizations[code]?.text||localizations[code]?.link);
 const targets=t.archive?[]:(t.groups||[]).filter(group);
 const links=t.surveyLinks||{};
 const hasLinks=targets.some(g=>links[g])||available.some(k=>localizations[k].text?.includes(surveyMarker));
 if(!available.length&&!hasLinks&&!other&&!source)return '';
 const switcher=targets.length&&hasLinks?`<div class="tl-row"><strong>分群问卷链接</strong>
   <select aria-label="公告预览群组" onchange="taskCardGroup(this)">${targets.map(g=>
     `<option value="${e(g)}">${e(group(g).short)}</option>`).join('')}</select></div>`:'';
 const views=(switcher?targets:['']).map((g,i)=>{
  const address=links[g];
  const row=switcher?`<div class="tl-row"><span class="hint">${e(address||'该群尚未填写问卷链接')}</span>${address?btn('复制链接',"opsCopyText(this.previousElementSibling.textContent,'问卷链接')",'small link','copy'):''}</div>`:'';
  const languageSwitch=available.length<2?'':`<div class="tl-tabs" role="group" aria-label="查看公告语言">${available.map((k,idx)=>
    `<button type="button" aria-pressed="${!idx}" onclick="taskCardLanguage(this)">${taskLanguages[k]}</button>`).join('')}</div>`;
  const cards=available.map((code,idx)=>{
   const entry=localizations[code];
   const text=taskCopyMessage(entry.text,address||entry.link);
   const missing=!t.archive&&text.includes(surveyMarker);
   return `<section class="tl-card" ${idx?'hidden':''} aria-label="${taskLanguages[code]}公告">
    <div class="tl-row"><strong>${taskLanguages[code]}</strong>${entry.link?`<button type="button" class="btn small link" data-link="${e(entry.link)}" onclick="opsCopyText(this.dataset.link,'问卷链接')">复制问卷链接</button>`:''}
     ${missing?'<span class="hint">需补充该群问卷链接</span>':text?btn('复制文案',"opsCopyText(this.parentElement.nextElementSibling.textContent,'文案')",'small link','copy'):''}</div>
    <div class="tsk-note" lang="${code}" tabindex="0">${e(text)}</div></section>`;
  }).join('');
  return `<div class="tl-cards" ${i?'hidden':''}>${row}${languageSwitch}${cards}</div>`;
 }).join('');
 return `<section class="tl-details">${source?`<div class="hint">${e(source)}</div>`:''}${switcher}${views}
   ${other?`<div class="tsk-note">${e(other)}</div>`:''}
   ${t.archive&&available.length?`<details><summary>查看导入原文</summary><div class="tsk-note">${e(t.note)}</div></details>`:''}</section>`;
}
function taskCardLanguage(button){
 const block=button.closest('.tl-cards');
 const options=[...button.parentNode.children];
 for(const option of options)option.setAttribute('aria-pressed',String(option===button));
 block.querySelectorAll('.tl-card').forEach((card,i)=>card.hidden=options[i]!==button);
}
function taskCardGroup(select){
 select.closest('.tl-details').querySelectorAll('.tl-cards').forEach((view,i)=>view.hidden=i!==select.selectedIndex);
}

function taskLanguageTabs(active){
 return `<div class="tl-tabs" role="group" aria-label="公告语言">${Object.entries(taskLanguages).map(([code,label])=>
  `<button type="button" data-lang="${code}" aria-pressed="${active===code}" onclick="taskLanguageTab(this.dataset.lang)">${label}</button>`).join('')}</div>`;
}

function taskUsesPlatformTranslation(){
 return window.opsSandbox===false||window.opsPlatformTranslation===true;
}

function taskLanguageEditor(t,kind='task'){
 const activity=kind==='activity',selected=(t.groups||[]).filter(group),links=t.surveyLinks||{};
 const used=Object.keys(taskLanguages).find(k=>t.localizations?.[k]?.text);
 const active=used||'zh';
 const urls=activity?'':`<section class="tl-links" ${selected.length?'':'hidden'}>
  <div class="tl-row"><strong>分群问卷链接</strong><span class="hint" data-progress>已填 ${selected.filter(g=>links[g]?.trim()).length} / ${selected.length}</span></div>
  ${groups.map(({id,short})=>`<label class="tl-url" ${selected.includes(id)?'':'hidden'}>${groupTag(id)}
   <input type="url" autocomplete="off" maxlength="2048" data-url="${id}" id="tsk-link-${id}" aria-label="${e(short)} 问卷链接"
    placeholder="粘贴该群的问卷链接" value="${e(links[id])}" oninput="taskLinkCount()" ${selected.includes(id)?'':'disabled'}></label>`).join('')}
  </section>`;
 const inputs=Object.entries(taskLanguages).map(([code,label])=>`<textarea id="tsk-text-${code}" lang="${code}" data-original-link="${e(t.localizations?.[code]?.link)}" aria-label="${label}公告" maxlength="8000"
  oninput="taskLanguageChanged(this)" placeholder="${code==='zh'?'在这里写公告内容…':'填写'+label+'公告，或从中文稿一键翻译'}" ${code===active?'':'hidden'}>
${e(t.localizations?.[code]?.text)}</textarea>`).join('');
 const insert=activity?'':`<div class="tl-row tl-tool">${btn('插入问卷链接','taskInsertSurvey()','small link','plus')}
  <span class="hint" id="task-link-hint">${taskLinkHint(t.localizations?.[active]?.text)}</span></div>`;
 const compose=`<div class="tl-compose">
  <div class="tl-row">${activity?'':'<h3>公告内容</h3>'}${taskLanguageTabs(active)}
   <button type="button" class="btn small link" id="task-translate" aria-label="一键翻译中文到英文和印尼语" onclick="translateTaskDraft(this)">${icon('refresh')}一键翻译</button></div>
  <div class="tl-writing">${inputs}${insert}</div>
  <div class="hint" role="status" id="task-copy-status">${taskUsesPlatformTranslation()
   ?'仅在点击「一键翻译」时将中文公告发给平台模型，可能计费。不会发送分群问卷链接和内部备注。<div data-translation-result></div>'
   :'使用浏览器本地翻译，首次使用可能需要下载语言包。'}</div>
 </div>`;
 return `<section id="task-copy-editor" class="${activity?'is-activity':''}" data-active="${active}" data-groups="${selected.join(',')}">
  <div class="tl-edit">${urls}${activity?`<details id="task-announcement" ${used?'open':''}>
   <summary class="tl-row"><h3>活动公告</h3><span>${used?'展开公告':'＋ 撰写公告'}</span><span>收起公告</span></summary>${compose}</details>`:compose}</div>
  <section class="tl-preview" hidden></section>
 </section>`;
}

function taskLinkCount(){
 const fields=[...byId('task-copy-editor').querySelectorAll('input[data-url]:enabled')];
 byId('task-copy-editor').querySelector('[data-progress]').textContent=`已填 ${fields.filter(f=>f.value.trim()).length} / ${fields.length}`;
}
function taskLanguageGroups(gids){
 const box=byId('task-copy-editor');
 if(!box)return;
 const selected=[...new Set(gids)].filter(group);
 box.dataset.groups=selected.join(',');
 const links=box.querySelector('.tl-links');
 if(links){
  links.hidden=!selected.length;
  for(const field of links.querySelectorAll('input[data-url]')){
   field.disabled=!selected.includes(field.dataset.url);
   field.parentElement.hidden=field.disabled;
  }
  taskLinkCount();
 }
 if(box.classList.contains('is-preview'))taskShowPreview(box);
}
function taskLinkHint(text){
 return text?.includes(surveyMarker)?'预览时按群替换链接':'未插入标记时，链接会附在文末';
}
function taskLanguageChanged(field){
 field.dataset.revision=String(Number(field.dataset.revision||0)+1);
 const activity=byId('task-announcement');
 if(activity)activity.querySelector('summary span').textContent=Object.keys(taskLanguages).some(k=>tskEl('text-'+k).value.trim())?'展开公告':'＋ 撰写公告';
 const hint=byId('task-link-hint');
 if(hint&&!field.hidden)hint.textContent=taskLinkHint(field.value);
}
function taskInsertSurvey(){
 const field=tskEl('text-'+byId('task-copy-editor').dataset.active);
 if(field.value.length+surveyMarker.length-(field.selectionEnd-field.selectionStart)>8000)return toast('公告最多 8000 个字符');
 field.setRangeText(surveyMarker,field.selectionStart,field.selectionEnd,'end');
 field.focus();taskLanguageChanged(field);
}
function taskLanguageTab(code){
 const box=byId('task-copy-editor');
 box.dataset.active=code;
 box.querySelectorAll('.tl-edit [data-lang]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.lang===code));
 for(const k of Object.keys(taskLanguages))tskEl('text-'+k).hidden=k!==code;
 const hint=byId('task-link-hint');
 if(hint)hint.textContent=taskLinkHint(tskEl('text-'+code).value);
 if(box.classList.contains('is-preview'))taskShowPreview(box);
}

function readTaskLanguages(temporary=false){
 const box=byId('task-copy-editor'),localizations={},surveyLinks={};
 if(!box)return {localizations,surveyLinks};
 function invalid(field,message,code){
  if(box.classList.contains('is-preview'))previewTaskLanguages();
  if(byId('task-announcement'))byId('task-announcement').open=true;
  if(code)taskLanguageTab(code);
  field.focus();toast(message);return null;
 }
 for(const field of box.querySelectorAll('input[data-url]')){
  if(field.disabled&&!temporary)continue;
  const link=field.value.trim(),g=field.dataset.url;
  if(!link)continue;
  if(!temporary&&!taskValidLink(link))return invalid(field,'请检查'+group(g).short+' 的问卷链接，需填写完整的 HTTP 或 HTTPS 地址');
  surveyLinks[g]=link;
 }
 for(const [code,label] of Object.entries(taskLanguages)){
  const field=tskEl('text-'+code),text=field.value;
  if(!temporary&&text.length>8000)return invalid(field,label+'公告最多 8000 个字符',code);
  const link=field.dataset.originalLink||'';
  if(text.trim()||temporary&&text||link)localizations[code]={text,link};
 }
 return {localizations,surveyLinks};
}

function previewTaskLanguages(){
 const box=byId('task-copy-editor');
 if(!box)return;
 const show=box.classList.toggle('is-preview');
 box.querySelector('.tl-edit').hidden=show;
 box.querySelector('.tl-preview').hidden=!show;
 if(show){
  taskShowPreview(box);
  box.querySelector('.tl-preview button').focus();
 }else tskEl('text-'+box.dataset.active).focus();
}
function taskShowPreview(box,gid=box.dataset.preview){
 const {localizations,surveyLinks}=readTaskLanguages(true);
 const targets=box.dataset.groups.split(',').filter(group),active=box.dataset.active;
 if(!targets.includes(gid))gid=targets[0]||'';
 box.dataset.preview=gid;
 const text=localizations[active]?.text||'',address=surveyLinks[gid]||localizations[active]?.link||'';
 const survey=!!box.querySelector('.tl-links'),missing=survey&&text.includes(surveyMarker)&&!address;
 const invalid=address&&!taskValidLink(address);
 const notice=!targets.length?'尚未选择群组，当前仅预览文案。':missing?group(gid).short+' 尚未填写问卷链接。':invalid?'请核对该群的问卷链接。':'';
 const message=taskCopyMessage(text,address);
 const rendered=message?address?e(message).replaceAll(e(address),()=>`<span class="tl-inject">${e(address)}</span>`):
  missing?e(message).replaceAll(surveyMarker,'<span class="tl-warning">【待填写问卷链接】</span>'):e(message):
  `<span class="muted">尚未填写${taskLanguages[active]}公告</span>`;
 const panel=box.querySelector('.tl-preview');
 const focus=panel.contains(document.activeElement)?document.activeElement.dataset.lang?'lang':'target':'';
 panel.innerHTML=`<div class="tl-row"><h3>公告预览</h3>${btn('继续编辑','previewTaskLanguages()','small link','left')}</div>
  ${targets.length?`<div class="tl-tabs" role="group" aria-label="切换预览群组">${targets.map(g=>
   `<button type="button" aria-pressed="${g===gid}" data-target="${g}" onclick="taskShowPreview(byId('task-copy-editor'),this.dataset.target)">${groupTag(g)}</button>`).join('')}</div>`:''}
  <div class="tl-row">${taskLanguageTabs(active)}
   <button type="button" class="btn small link" onclick="opsCopyText(byId('task-preview-text').textContent,'公告')" ${!message||missing||invalid?'disabled':''}>${icon('copy')}复制公告</button></div>
  <div class="tsk-note" id="task-preview-text" lang="${active}" aria-live="polite">${rendered}</div>
  ${notice?`<div role="status" class="tl-warning">${e(notice)}</div>`:''}`;
 if(focus)panel.querySelector(`[data-${focus}][aria-pressed="true"]`)?.focus({preventScroll:true});
}

async function taskCheckLocalLanguages(){
 if(taskUsesPlatformTranslation())return;
 const status=byId('task-copy-status'),original=status.textContent;
 const guidance='此浏览器暂不支持本地翻译，可在桌面版 Chrome 打开此页，或直接填写译文。';
 if(!window.Translator?.create){status.textContent=guidance;return}
 if(!window.Translator.availability)return;
 try{
  const results=await Promise.all(['en','id'].map(targetLanguage=>window.Translator.availability({sourceLanguage:'zh',targetLanguage})));
  if(status.isConnected&&status.textContent===original&&results.every(x=>x==='unavailable'))status.textContent=guidance;
 }catch{/* Availability is advisory. Creation errors are handled on click. */}
}

async function taskLocalTranslation(text,code){
 // Keep line boundaries, Markdown prefixes, links and Discord fields outside the translator.
 const translator=await window.Translator.create({sourceLanguage:'zh',targetLanguage:code});
 try{
  const parts=text.split(/(\n|^[ \t]*(?:#{1,6} |[>*+-] |\d+[.)] *)|【问卷链接】|\[问卷链接\]|(?:https?:\/\/|www\.)[^\s<>\])。，；！？]+|<(?:t:\d+(?::[a-z])?|[@#][!&]?\d+|a?:\w+:\d+)>|@(?:everyone|here)\b|\$?\{\{?[^{}\n]+\}\}?)/gim);
  for(let i=0;i<parts.length;i+=2){
   const phrase=parts[i].trim();
   if(!/\p{L}/u.test(phrase))continue;
   const translated=(await translator.translate(phrase)).trim();
   if(!translated||/[\r\n]/.test(translated))throw new Error('Invalid translation');
   parts[i]=parts[i].replace(phrase,()=>translated);
  }
  return parts.join('');
 }finally{translator.destroy?.()}
}

async function translateTaskDraft(button){
 const box=byId('task-copy-editor'),hint=byId('task-copy-status');
 const status=hint.querySelector('[data-translation-result]')||hint;
 if(button.disabled)return;
 const before={};
 for(const code of Object.keys(taskLanguages)){
  const field=tskEl('text-'+code);
  before[code]={field,text:field.value,revision:field.dataset.revision};
 }
 const unchanged=code=>{
  const {field,text,revision}=before[code];
  return field.isConnected&&field.value===text&&field.dataset.revision===revision;
 };
 const report=(message,failed=false)=>{
  status.textContent=message;status.classList.toggle('tl-warning',failed);
 };
 const text=before.zh.text;
 if(!text.trim()){
  taskLanguageTab('zh');before.zh.field.focus();return report('先填写中文公告，也可以直接编辑其他语言。',true);
 }
 const local=!taskUsesPlatformTranslation();
 if(local&&!window.Translator?.create)return report('当前浏览器不支持本地翻译，请用桌面版 Chrome 重试，或手动填写译文。',true);
 let targets=['en','id'].filter(code=>!before[code].text.trim());
 if(!targets.length){
  if(!confirm('重新翻译会替换现有的英文和印尼语公告，保留中文原稿。确定继续吗？'))return;
  targets=['en','id'];
 }
 button.disabled=true;
 report(local?'正在本机翻译，首次使用可能需要下载语言包…':'正在翻译中文公告…');
 try{
  let translations;
  if(local){
   // Request both translators in the initiating click while user activation is available.
   const results=await Promise.allSettled(targets.map(k=>taskLocalTranslation(text,k)));
   translations=Object.fromEntries(targets.map((k,i)=>[k,results[i].value]));
  }else{
   ({translations}=await opsRequest('/translate',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({workspace:opsWorkspace,text,targets})}));
  }
  if(!box.isConnected)return;
  if(!unchanged('zh'))return report('中文稿已修改，本次译文未填入。请重新翻译。',true);
  const added=[],failed=[],edited=[],label=code=>code==='en'?'英文':'印尼语';
  for(const code of targets){
   const value=translations?.[code];
   if(!unchanged(code)){edited.push(label(code));continue}
   if(typeof value!=='string'||!value.trim()||value.length>8000){failed.push(label(code));continue}
   before[code].field.value=value;
   taskLanguageChanged(before[code].field);
   added.push(code);
  }
  const notes=[];
  if(added.length)notes.push('已生成'+added.map(label).join('和')+'公告，请核对后保存。');
  if(edited.length)notes.push('保留了手动修改的'+edited.join('和')+'公告。');
  if(failed.length)notes.push(failed.join('和')+'翻译未成功，'+(local?'请用桌面版 Chrome 重试，':'请重试，')+'或手动填写。');
  report(notes.join(''),!!failed.length);
  if(added.length&&!box.classList.contains('is-preview')&&box.dataset.active==='zh')taskLanguageTab(added[0]);
  if(box.classList.contains('is-preview'))taskShowPreview(box);
 }catch(err){
  report(err.code?err.message:'翻译未成功，请重试或手动填写。',true);
 }finally{button.disabled=false}
}
