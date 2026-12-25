// Contract tests against the accepted 6b4740a copy and interactive validation.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const {execFileSync}=require('node:child_process');
const root=path.resolve(__dirname,'..');
const file=path.join(root,'static/js/features/group-tasks.js');
const source=fs.readFileSync(file,'utf8');
const old=execFileSync('git',['show','6b4740a:static/index.html'],{cwd:root,encoding:'utf8'});
const nodes=new Map(), toasts=[];
function element(){
  let html='', overallNote=null;
  return {
    value:'',checked:false,disabled:false,textContent:'',dataset:{},listeners:{},style:{},
    insertAdjacentHTML(position,markup){html+=markup;},setAttribute(){},
    classList:{add(){},remove(){},toggle(){},contains(){return false;}},
    addEventListener(type,listener){this.listeners[type]=listener;},querySelectorAll(){return [];},
    querySelector(selector){return selector==='[data-ann-quality-overall-note]'?overallNote:null;},
    get innerHTML(){return html;},
    set innerHTML(value){
      html=value;
      const field=html.match(/data-ann-quality-overall-note="([^"]+)" value="([^"]*)"/);
      overallNote=field?{dataset:{annQualityOverallNote:field[1]},value:field[2]}:null;
    },
  };
}
const $=id=>{if(!nodes.has(id))nodes.set(id,element());return nodes.get(id)};
let workflowRequest=async()=>({});
const context={window:{workflowRequest:(...args)=>workflowRequest(...args),addEventListener(){}},$: $,esc:String,document:{hidden:false},
  PlatformPermissions:{canUse:()=>true},setInterval(){},showToast(...args){toasts.push(args);},formatReportDuration(){return '';},console};
vm.createContext(context);
vm.runInContext(source.replace('return {open,list};','return {open,list,tests:{annTemplates,pipelineStages,renderPipeline,annState,annUpdateStartBtn,syncAnnotation,annQualityQuestionLabel,annQualityBaseline,annRenderQualityPlayerList,annRenderQualityProfile,annRenderQualityPreview,bindQualityReview,render,action,recordIssues,setTask(value){task=value;},setStep(value){step=value;}}};'),context);
const t=context.window.GroupTasks.tests;
assert(!t.annTemplates['6'].includes('专注审阅'),'results have a single readable split layout');
assert(!source.includes('进入名单与奖励核对'),'roster checking belongs to reward batches');
assert(!source.includes("btn('step','任务设置'"),'annotation stages have no settings shortcut');
for(const text of ['选择标注任务（可多选）','识别观点和实质内容可能由 AI 生成的回答；AI 润色单独展示，不作为违规依据','调研背景说明（可选）','仅帮助判断 AI 作答，不会写入导出结果','正在分批分析受访者回答，请耐心等待','先看候选人风险概览，再进入玩家档案逐题确认','确认标注结果，继续下一步','下载标注结果 Excel']){
  assert(old.includes(text),'reference must contain '+text);
  assert(Object.values(t.annTemplates).some(html=>html.includes(text)),'new view must retain '+text);
}
for(const html of Object.values(t.annTemplates))assert(!/id="ann-|id="task-/.test(html),'task views must not share DOM ids with legacy views');
assert(!source.includes('data-rule="ai_detect"'),'task choice must not appear in task rules');
const task={can_edit:true,rules:{requires_count:false},status:'ready',headers:[],feedback:[],annotation:{options:{ai_detect:true,quality:true,background:''},review_ids:[],reviewed_ids:[],review_threshold:60,high_threshold:80}};
t.setTask(task);t.syncAnnotation();assert.equal(t.annState.tasks.ai_detect,false);assert.equal(t.annState.tasks.quality,false);
task.mapping={id_col:0,open_text_cols:[1]};t.syncAnnotation();assert.equal(t.annState.tasks.ai_detect,true);
task.mapping=null;task.annotation_options=task.annotation.options;t.syncAnnotation();assert.equal(t.annState.tasks.ai_detect,true,'saved choices survive a replacement upload');
task.mapping={id_col:0,open_text_cols:[1]};
t.annState.idCol=0;t.annState.openTextCols=[1];t.annState.tasks={ai_detect:false,quality:false};
t.annUpdateStartBtn();assert.equal($('ga-btn-start').disabled,true);assert.match($('gw-ann-validation').textContent,/至少选择一项/);
t.annState.tasks.quality=true;t.annUpdateStartBtn();assert.equal($('ga-btn-start').disabled,false);
t.annState.openTextCols=[0];t.annUpdateStartBtn();assert.match($('gw-ann-validation').textContent,/ID 列不能/);
t.annState.openTextCols=[1];task.rules.requires_count=true;$('gw-map-count').value='';$('gw-min-count').value='3';t.annUpdateStartBtn();assert.match($('gw-ann-validation').textContent,/数据校验列/);
$('gw-map-count').value='1';t.annUpdateStartBtn();assert.match($('gw-ann-validation').textContent,/不能.*重复/);
$('gw-map-count').value='2';$('gw-min-count').value='2.5';t.annUpdateStartBtn();assert.equal($('ga-btn-start').disabled,true);
$('gw-min-count').value='3';t.annUpdateStartBtn();assert.equal($('ga-btn-start').disabled,false);
task.can_edit=false;t.annUpdateStartBtn();assert.equal($('ga-btn-start').disabled,true);
task.can_edit=true;task.status='running';t.annUpdateStartBtn();assert.equal($('ga-btn-start').disabled,true);
const steps=(options, annotation={})=>Array.from(t.pipelineStages(options,annotation));
assert.deepEqual(steps({}),['setup','confirm']);
assert.deepEqual(steps({ai_detect:true}),['setup','confirm','ai_run','results']);
assert.deepEqual(steps({quality:true}),['setup','confirm','quality_run','results']);
assert.deepEqual(steps({ai_detect:true,quality:true},{phase:'ai_review',review_ids:['q']}),['setup','confirm','ai_run','ai_review','quality_run','results']);
assert.deepEqual(steps({ai_detect:true,quality:true},{phase:'ai_review',review_ids:[]}),['setup','confirm','ai_run','quality_run','results']);
assert.deepEqual(steps({ai_detect:true,quality:true},{phase:'results',quality_review:{}}),['setup','confirm','ai_run','quality_run','quality_review','results']);
t.setStep(2);
t.renderPipeline({ai_detect:false,quality:true});
const pipeline=$('gw-annotation-navigation').innerHTML;
assert.match(pipeline,/data-stage="confirm"\s+aria-current="step"/);
assert.match(pipeline,/data-stage="quality_run"\s+disabled/);
assert.doesNotMatch(pipeline,/data-stage="ai_run"|step-bar/);
task.status='confirmed';task.annotation.complete=true;
t.annState.headers=['ID','题目一','题目二'];t.annState.headersZh=[];t.annState.openTextCols=[1,2];
const result={id:'p1',overall:'有效反馈',overall_reason:'完整回答判断',originals:{col_1:'实际回答',col_2:''},q_labels:{},q_reasons:{}};
assert.equal(t.annQualityQuestionLabel(result,'col_1'),'待补齐','a missing label is not invalid feedback');
assert.equal(t.annQualityBaseline(result,'col_1').label,'待补齐');
assert.equal(t.annQualityQuestionLabel(result,'col_2'),'N/A','a blank answer stays N/A');
t.annState.qualityResults=[result];t.annState.qualityReviewPlayerId='p1';t.annState.qualityQuestionIndex=0;
t.annRenderQualityPlayerList([result]);t.annRenderQualityProfile([result]);
assert(!$('ga-quality-player-list').innerHTML.includes('尚未修改'));
assert(!$('ga-quality-profile-pane').innerHTML.includes('尚未修改'));
assert.match($('ga-quality-profile-pane').innerHTML,/质量标签待补齐/);
assert.equal(($('ga-quality-profile-pane').innerHTML.match(/data-ann-quality-label="[^"]+" aria-pressed="false" disabled/g)||[]).length,3);
result.q_labels.col_1='有效反馈';t.annRenderQualityProfile([result]);
assert.match($('ga-quality-profile-pane').innerHTML,/当前采用 AI 标签；如有异议，可按需调整/);
result.human_reviews={col_1:{from_label:'优秀反馈',to_label:'有效反馈'}};
t.annRenderQualityPlayerList([result]);assert.match($('ga-quality-player-list').innerHTML,/已人工调整 1 道题/);

async function checkOverallReview() {
  const modelQuality={overall:'有效反馈',overall_reason:'模型原始整体理由',q_labels:{col_1:'有效反馈'}};
  const feedback={id:'response-1',player_id:'same-player',source_row:2,quality_complete:true,quality:modelQuality,
    answers:[{column:1,answer:'原回答'}]};
  const other={...feedback,id:'response-2',source_row:3};
  const savedTask={...task,id:'task-1',version:10,mapping:{id_col:0,open_text_cols:[1]},headers:['ID','题目一'],
    feedback:[feedback,other],annotation:{...task.annotation,options:{ai_detect:false,quality:true}}};
  t.setTask(savedTask);t.syncAnnotation();
  t.annState.qualityReviewPlayerId=feedback.id;
  const overallFilter=$('ga-quality-overall-filter'), questionFilter=$('ga-quality-question-filter');
  const adjustmentFilter=$('ga-quality-adjustment-filter');
  for(const filter of [overallFilter,questionFilter,adjustmentFilter])filter.value='all';
  const pane=$('ga-quality-profile-pane'), list=$('ga-quality-player-list'), summary=$('ga-quality-summary-grid');
  const input=()=>pane.querySelector('[data-ann-quality-overall-note]');
  t.annRenderQualityPreview();t.bindQualityReview();
  assert.match(pane.innerHTML,/修改玩家整体标签/);
  assert.match(pane.innerHTML,/整体调整说明（选填）/);
  assert.match(list.innerHTML,/第 2 行[\s\S]*第 3 行/);
  assert.match(pane.innerHTML,/ann-quality-profile-header[\s\S]*data-ann-quality-player-nav="next"[\s\S]*ann-quality-overall-card/);
  assert.match(pane.innerHTML,/待结算奖励/);

  const calls=[];
  let fail=false, expectedTask=savedTask;
  workflowRequest=async (url,{method,body})=>{
    calls.push({...body});
    assert.equal(url,'/api/group-tasks/task-1/feedback/response-1/quality');
    assert.equal(method,'PUT');
    assert.equal(body.expected_version,expectedTask.version);
    assert.equal('column_index' in body,false);
    if(fail)throw new Error('合成接口保存失败');
    const next={...expectedTask.feedback[0]};
    if(body.restore)delete next.manual_quality;
    else next.manual_quality={label:body.label,note:body.note};
    expectedTask={...expectedTask,version:expectedTask.version+1,feedback:[next,other]};
    return expectedTask;
  };
  function clickOverall(label, restore=false) {
    const button={dataset:{annQualityOverallLabel:label},hasAttribute:()=>restore};
    return pane.listeners.click({target:{closest:selector=>selector.startsWith('[data-ann-quality-overall-label]')?button:null}});
  }
  input().value='  完整作答经人工核对  ';
  await clickOverall('优秀反馈');
  assert.equal(calls[0].note,'完整作答经人工核对');
  assert.equal(input().value,'');
  assert.match(pane.innerHTML,/人工判定/);
  assert.match(pane.innerHTML,/原判 有效反馈 · 模型原始整体理由/);
  assert.match(list.innerHTML,/人工判定整体标签/);
  assert.match(summary.innerHTML,/优秀反馈<\/span><strong>1 位/);
  assert.match($('ga-done-text').innerHTML,/优秀反馈 1 条，有效反馈 1 条，无效反馈 0 条/);
  assert.equal(t.annState.qualityResults[0].overall,'有效反馈');
  assert.equal(t.annState.qualityResults[1].manual_quality,undefined);

  overallFilter.value='优秀反馈';
  adjustmentFilter.value='adjusted';
  questionFilter.value='有效反馈';
  t.annRenderQualityPreview();
  assert.match(list.innerHTML,/data-ann-quality-player-id="response-1"/);
  assert.doesNotMatch(list.innerHTML,/data-ann-quality-player-id="response-2"/);
  overallFilter.value='all';
  adjustmentFilter.value='untouched';
  t.annRenderQualityPreview();
  assert.doesNotMatch(list.innerHTML,/data-ann-quality-player-id="response-1"/);
  assert.match(list.innerHTML,/data-ann-quality-player-id="response-2"/);
  adjustmentFilter.value='all';
  t.annState.qualityReviewPlayerId=feedback.id;
  t.annRenderQualityPreview();

  await clickOverall('无效反馈');
  assert.equal(calls[1].note,'人工调整整体质量');
  assert.match(summary.innerHTML,/无效反馈<\/span><strong>1 位/);
  await clickOverall('有效反馈');
  assert.match(summary.innerHTML,/有效反馈<\/span><strong>2 位/);

  fail=true;
  input().value='保留这条说明以便重试';
  const failedSave=clickOverall('优秀反馈');
  assert.match(pane.innerHTML,/data-ann-quality-overall-label="优秀反馈" aria-pressed="false" disabled/);
  assert.equal($('ga-btn-download').disabled,true);
  await failedSave;
  assert.equal(t.annState.qualityReviewSaving,false);
  assert.equal($('ga-btn-download').disabled,false);
  assert.equal(t.annState.qualityResults[0].manual_quality.label,'有效反馈');
  assert.equal(input().value,'保留这条说明以便重试');
  assert.match(summary.innerHTML,/有效反馈<\/span><strong>2 位/);
  assert.equal(toasts.at(-1)[0],'合成接口保存失败');
  assert.equal(toasts.at(-1)[1],'error');
  fail=false;
  input().value='';
  await clickOverall(undefined,true);
  assert.equal(calls.at(-1).restore,true);
  assert.equal(calls.at(-1).note,'恢复整体质量原判');
  assert.doesNotMatch(pane.innerHTML,/人工判定|人工说明：/);
  assert.match(pane.innerHTML,/data-ann-quality-overall-restore disabled/);
  assert.match(pane.innerHTML,/模型原始整体理由/);
  assert.match(summary.innerHTML,/有效反馈<\/span><strong>2 位/);
}

async function checkSkipFlow() {
  context.esc=value=>String(value).replaceAll('<','&lt;').replaceAll('>','&gt;');
  for(const panel of ['ga-panel-3','ga-panel-5','ga-panel-6']){
    $(panel).querySelector=selector=>$(panel+selector);
  }
  const detail={stage:'ai',reason:'中文翻译缺失',details:[
    {col_index:1,col_name:'游戏体验',content:'<sample>',issue:'中文翻译缺失'}]};
  const stuck={id:'a',source_row:2,player_id:'1234567890123456789',model_error_detail:detail,
    answers:[{column:1,answer:'<sample>'},{column:2,answer:'另一道题的原文'}]};
  const good={...stuck,id:'b',source_row:3,ai_complete:true,model_error_detail:null};
  const annotation={...task.annotation,phase:'ai_progress',complete:false,stuck_ids:['a'],total:2,ai_done:1,
    quality_done:0,quality_total:2,options:{ai_detect:true,quality:true}};
  const start={id:'skip-test',version:7,rules:{ai_detect:true},status:'ready',can_edit:true,
    headers:['ID','游戏体验','建议'],mapping:{id_col:0,open_text_cols:[1,2]},summary:{feedback_count:2,complete_count:0},
    feedback:[stuck,good],workflow:{max_step:3},annotation};
  const skipped={...stuck,model_error_detail:null,annotation_skipped:{stage:'ai',reason:detail.reason,detail}};
  const afterSkip={...start,version:8,feedback:[skipped,good],workflow:{max_step:4},
    annotation:{...annotation,phase:'quality_progress',stuck_ids:[],ai_complete:true,total:1,quality_total:1,skipped_count:1}};
  const results={...afterSkip,status:'awaiting_confirmation',workflow:{max_step:5},
    feedback:[skipped,{...good,quality_complete:true,quality:{overall:'有效反馈',q_labels:{col_1:'有效反馈'}}}],
    annotation:{...afterSkip.annotation,complete:true,phase:'results',quality_done:1,quality_complete:true}};
  const click=(gw,id)=>t.action({dataset:{gw,id}});

  const qualityDetail={stage:'quality',reason:'质量标签缺失',details:[
    {col_index:1,col_name:'游戏体验',content:'Lancar',issue:'质量标签缺失'}]};
  const qualityStuck={...stuck,id:'q',ai_complete:true,model_error_detail:qualityDetail,
    answers:[{column:1,answer:'Lancar'},{column:2,answer:''}],
    ai:{translations:{col_1:'运行<流畅>'+'！'.repeat(154)+'全文结尾'}},quality:{translations:{col_1:'  '}}};
  const completed={...results.feedback[1],ai:{translations:{col_1:'识别译文',col_2:'保留译文'}},
    quality:{...results.feedback[1].quality,translations:{col_1:'质量译文'}}};
  t.setTask({...afterSkip,feedback:[qualityStuck,completed],
    annotation:{...afterSkip.annotation,stuck_ids:['q'],skipped_count:0,quality_total:2,quality_done:1}});
  t.setStep(4);t.render();
  const reference=/<p>Lancar<\/p>\s*<p>中文参考：运行&lt;流畅&gt;！{154}<\/p>/;
  assert.match($('ga-quality-warn-log').innerHTML,reference);
  const qualitySkipped={...qualityStuck,model_error_detail:null,
    annotation_skipped:{stage:'quality',reason:qualityDetail.reason,detail:qualityDetail}};
  t.setTask({...results,feedback:[qualitySkipped,completed]});t.render();
  await click('show-skipped');
  const profile=$('ga-quality-profile-pane').innerHTML;
  assert.match(profile,reference);
  assert.match(profile,/ann-quality-answer-grid[\s\S]*主观题原文 · 第 2 列[\s\S]*Lancar[\s\S]*中文翻译<\/span><p>运行&lt;流畅&gt;！{154}全文结尾<\/p>/);
  assert.deepEqual({...t.annState.qualityResults[1].translations},{col_1:'质量译文',col_2:'保留译文'});
  t.annState.qualityQuestionIndex=1;t.annRenderQualityProfile(t.annState.qualityResults);
  assert.match($('ga-quality-profile-pane').innerHTML,/主观题原文 · 第 3 列[\s\S]*（未作答）[\s\S]*中文翻译<\/span><p>（无内容）<\/p>/);

  const calls=[], replies=[afterSkip,results];
  workflowRequest=async (url,{method,body})=>{
    calls.push({url,method,...body});
    return replies.shift();
  };
  t.setTask(start);t.setStep(3);t.render();
  const cards=$('ga-ai-warn-log').innerHTML;
  assert.match(cards,/第 2 行[\s\S]*1234567890123456789[\s\S]*跳过此条并继续/);
  assert.match(cards,/中文翻译缺失[\s\S]*第 2 列 · 游戏体验[\s\S]*&lt;sample&gt;/);
  assert.match($('gw-content').innerHTML,/跳过全部卡住条目并继续/);
  await click('skip-stuck');
  assert.equal(calls[0].url,'/api/group-tasks/skip-test/skip-stuck');
  assert.deepEqual(Array.from(calls[0].response_ids),['a']);
  assert.equal(calls[0].expected_version,7);
  assert.equal(calls[1].stage,'quality');
  assert.equal(calls[1].expected_version,8);
  const banner=$('ga-skip-notice'), pane=$('ga-quality-profile-pane'), list=$('ga-quality-player-list');
  assert.match(banner.innerHTML,/1 条反馈已跳过[\s\S]*第 2 行[\s\S]*只看未校验条目/);
  assert.equal($('ga-btn-download').disabled,false);
  await click('show-skipped');
  assert.match(list.innerHTML,/已跳过 · 未校验/);
  assert.doesNotMatch(list.innerHTML,/data-ann-quality-player-id="b"/);
  assert.match(pane.innerHTML,/AI 作答识别[\s\S]*中文翻译缺失[\s\S]*人工补标整体质量/);
  assert.match(pane.innerHTML,/ann-quality-answer-grid[\s\S]*主观题原文 · 第 2 列[\s\S]*&lt;sample&gt;[\s\S]*中文翻译<\/span><p>暂无中文翻译/);
  assert.doesNotMatch(pane.innerHTML,/中文参考：/);
  assert.doesNotMatch(pane.innerHTML,/data-ann-quality-label=|AI 原始标签/);
  pane.listeners.click({target:{closest:selector=>selector==='[data-ann-quality-question-nav]'?
    {dataset:{annQualityQuestionNav:'next'}}:null}});
  assert.match(pane.innerHTML,/另一道题的原文/);
  assert.match(t.recordIssues(),/排除本条奖励/);
  const excluded={...results,version:9,feedback:[{...skipped,skip_reward_excluded:true,reward_excluded:true},results.feedback[1]]};
  replies.push(excluded);
  await click('skip-reward','a');
  assert.equal(calls[2].reward_excluded,true);
  assert.match(banner.innerHTML,/已排除奖励/);
  assert.match(pane.innerHTML,/恢复本条奖励/);
  const labeled={...excluded,version:10,feedback:[{...excluded.feedback[0],manual_quality:{label:'优秀反馈'}},results.feedback[1]],
    annotation:{...excluded.annotation,skipped_count:0}};
  replies.push(labeled);
  const labelButton={dataset:{annQualityOverallLabel:'优秀反馈'},hasAttribute:()=>false};
  await pane.listeners.click({target:{closest:selector=>selector.startsWith('[data-ann-quality-overall-label]')?labelButton:null}});
  assert.equal(calls[3].note,'人工补标整体质量');
  assert.equal(banner.hidden,true);
  assert.match(pane.innerHTML,/人工判定[\s\S]*撤销人工补标/);
  t.setTask({...excluded,quality_edit_lock:{status:'paid'}});
  await assert.rejects(click('unskip','a'),/已锁定/);
  t.setTask(excluded);
  replies.push({...start,version:10},{...start,version:10,status:'queued'});
  await click('unskip','a');
  assert.equal(calls[4].url,'/api/group-tasks/skip-test/feedback/a/unskip');
  assert.equal(calls[5].stage,'ai');
  assert.deepEqual(Array.from(calls[5].response_ids),['a']);
}

checkOverallReview().then(checkSkipFlow).then(() => {
  console.log('Annotation selection and overall-review UI contracts passed.');
}).catch(error => {
  console.error(error);
  process.exitCode=1;
});
