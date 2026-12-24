// Executable UI behavior checks using the production scripts and a minimal DOM double.
// No browser dependencies, network, or real model calls are needed.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '..');
const source = name => fs.readFileSync(path.join(root, 'static/js/features', name), 'utf8');
const coreSource = fs.readFileSync(path.join(root, 'static/js/core/core.js'), 'utf8');
const sseGetSource = coreSource.slice(
  coreSource.indexOf('async function consumeSSEGet'),
  coreSource.indexOf('// ── SSE from POST', coreSource.indexOf('async function consumeSSEGet')),
);

function jsonResponse(status, body) {
  const text = JSON.stringify(body);
  return {
    ok: status >= 200 && status < 300, status,
    headers: {get: name => name.toLowerCase() === 'content-type' ? 'application/json' : ''},
    text: async () => text, json: async () => body,
  };
}

function sseResponse(chunks) {
  let index = 0;
  return {
    ok: true, status: 200,
    headers: {get: name => name.toLowerCase() === 'content-type' ? 'text/event-stream; charset=utf-8' : ''},
    body: {getReader: () => ({
      read: async () => index < chunks.length ? {done: false, value: chunks[index++]} : {done: true},
      cancel: async () => {},
    })},
  };
}

const completion = (ids, total = 2, parts = ['第2列质量判断']) => ({
  partial: ids.length > 0, total, complete: total - ids.length, missing_ids: ids,
  gaps: Object.fromEntries(ids.map(id => [id, parts])),
});

const flushAsync = () => new Promise(resolve => setImmediate(resolve));

function sseEnvironment(fetch) {
  const context = {console, fetch, TextDecoder, Uint8Array, Set};
  vm.createContext(context);
  vm.runInContext(sseGetSource, context);
  return context;
}

function environment() {
  const nodes = new Map(), downloads = [], messages = [];
  class Element {
    constructor(id = '') { this.id = id; this.style = {}; this.dataset = {}; this.events = {}; this.hidden = false;
      this.value = 'all'; this.checked = false; this.disabled = false; this.children = new Map(); this.inputs = [];
      this.classList = {add() {}, remove() {}, toggle() {}}; }
    set innerHTML(value) {
      this.html = value;
      this.inputs = [...value.matchAll(/data-partial-id value="([^"]+)"/g)].map(match => {
        const input = new Element(); input.value = match[1]; return input;
      });
    }
    get innerHTML() { return this.html || ''; }
    addEventListener(type, action) { this.events[type] = action; }
    setAttribute() {}
    append() {}
    appendChild() {}
    remove() {}
    scrollTo() {}
    focus() {}
    click() { if (this.download) downloads.push({name: this.download, href: this.href}); }
    insertAdjacentElement(where, element) { nodes.set(element.id, element); }
    querySelector(selector) {
      if (!this.children.has(selector)) this.children.set(selector, new Element(selector));
      return this.children.get(selector);
    }
    querySelectorAll(selector) {
      if (selector === '[data-partial-id]') return this.inputs;
      if (selector === '[data-partial-id]:checked') return this.inputs.filter(input => input.checked);
      return [];
    }
  }
  const $ = id => {
    if (!nodes.has(id)) nodes.set(id, new Element(id));
    return nodes.get(id);
  };
  const context = {console, URLSearchParams, Blob, AbortController, Set, Map, TextDecoder, Uint8Array,
    URL: {createObjectURL: () => 'blob:result', revokeObjectURL() {}},
    setTimeout: () => 1, clearTimeout() {}, $, annPanels: [],
    esc: value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;'),
    formatReportDuration: () => '', showToast: (message, type) => messages.push({message, type}),
    fetch: async () => ({ok: false, status: 400, json: async () => ({detail: '模拟下载失败'})}),
    document: {getElementById: $, querySelectorAll: () => [], querySelector: $,
      createElement: () => new Element(), body: new Element()},
  };
  context.window = context;
  context.location = {href: 'http://test/task'};
  vm.createContext(context);
  vm.runInContext(sseGetSource, context);
  vm.runInContext(fs.readFileSync(path.join(root, 'static/js/core/excel-sheet-picker.js'), 'utf8'), context);
  vm.runInContext(source('annotate.js'), context);
  vm.runInContext(source('annotate_review.js'), context);
  const run = code => vm.runInContext(code, context);
  run(`Object.assign(annState, {
    sessionId: 'original-task', tasks: {quality: true, ai_detect: false}, openTextCols: [1],
    missingQualityIds: ['P1', 'P2'], missingOverallIds: ['P1', 'P2'],
    completion: {partial:true, total:2, complete:0, missing_ids:['P1','P2'], gaps:{P1:['质量判断'],P2:['质量判断']}},
    qualityResults: [], historySaved:true
  });`);
  return {context, run, $, messages, downloads};
}

async function check() {
  const pageSource = fs.readFileSync(path.join(root, 'static/index.html'), 'utf8');
  const styleSource = fs.readFileSync(path.join(root, 'static/style.css'), 'utf8');
  assert.match(pageSource, /class="btn btn--primary ann-quality-preview-button"[^>]* hidden/,
    'partial preview is presented as a primary button and starts hidden');
  assert.match(styleSource, /\.ann-quality-preview-button\[hidden\]\s*\{\s*display:\s*none/,
    'button display rules cannot override its hidden state');

  // Production GET SSE reader: chunked UTF-8, multiple events, real errors and early EOF.
  const payload = Buffer.from(
    'data: {"type":"progress","msg":"处理中"}\r\n\r\n'
    + 'data: {"type":"quality_done","count":1}\r\n\r\n',
  );
  const events = [];
  let sse = sseEnvironment(async () => sseResponse([
    new Uint8Array(payload.subarray(0, 38)),
    new Uint8Array(payload.subarray(38, 55)),
    new Uint8Array(payload.subarray(55)),
  ]));
  const terminal = await sse.consumeSSEGet('/stream', event => events.push(event), ['quality_done']);
  assert.equal(events[0].msg, '处理中');
  assert.equal(events.length, 2, 'multiple events in chunked stream are dispatched');
  assert.equal(terminal.type, 'quality_done');

  sse = sseEnvironment(async () => jsonResponse(400, {detail: '请选择当前仍有缺项的玩家'}));
  await assert.rejects(() => sse.consumeSSEGet('/stream', () => {}, ['quality_done']), /请选择当前仍有缺项的玩家/);
  sse = sseEnvironment(async () => sseResponse([new TextEncoder().encode('data: {"type":"error","message":"模型失败"}\n\n')]));
  await assert.rejects(() => sse.consumeSSEGet('/stream', () => {}, ['quality_done']), /模型失败/);
  sse = sseEnvironment(async () => sseResponse([new TextEncoder().encode('data: {"type":"progress"}\n\n')]));
  await assert.rejects(() => sse.consumeSSEGet('/stream', () => {}, ['quality_done']), /尚未收到完整结果/);
  sse = sseEnvironment(async () => sseResponse([new TextEncoder().encode('data: {"type":"quality_done"}\n\n')]));
  await assert.rejects(() => sse.consumeSSEGet('/stream', () => { throw new Error('渲染失败'); }, ['quality_done']), /渲染失败/);

  // Existing partial download behavior remains safe.
  let env = environment(), {context, run, $, messages, downloads} = env;
  run('annShowDone({refreshCompletion:false})');
  assert.equal($('ann-btn-download').disabled, false, 'all-failed results remain downloadable');
  assert.match($('ann-done-text').innerHTML, /部分完成/);
  await run('annDownloadResults()');
  assert.equal(context.location.href, 'http://test/task', 'HTTP error never navigates away');
  assert.match(messages.at(-1).message, /模拟下载失败/);
  assert.equal(downloads.length, 0);

  // An unrelated technical gap does not lock a complete question; the gap itself stays locked.
  env = environment(); ({context, run, $} = env);
  run(`Object.assign(annState, {
    headers:['ID','Q1'], headersZh:['ID','问题一'], missingQualityIds:['P2'], missingOverallIds:[],
    qualityResults:[
      {id:'P1', originals:{col_1:'具体回答'}, translations:{col_1:'具体回答'},
        q_labels:{col_1:'普通反馈'}, q_reasons:{col_1:'回答满足题意'}, q_evidence:{col_1:'具体回答'},
        overall:'普通反馈', overall_reason:'整体回答满足题意',
        q_review_signals:{col_1:{schema_version:1, applicable:true, validity_confidence:'low',
          review_recommended:true, reason_codes:['valid_invalid_boundary'], reason:'建议人工核对',
          source:'model_review', assessed_label:'普通反馈'}}},
      {id:'P2', originals:{col_1:'另一条回答'}, translations:{col_1:'另一条回答'},
        q_labels:{}, q_reasons:{}, q_evidence:{}, overall:'普通反馈', overall_reason:'整体回答满足题意',
        q_review_signals:{col_1:{schema_version:1, applicable:true, validity_confidence:'low',
          review_recommended:false, reason_codes:[], reason:'', source:'pending_quality', assessed_label:''}}}
    ]
  }); AnnotateReview.ingest(); AnnotateReview.render();`);
  let detail = $('ann-quality-review-enhanced').querySelector('#ar-detail').innerHTML;
  assert.match(detail, /本题结果完整，可先人工改标/);
  assert.doesNotMatch(detail, /data-ar-label="优秀反馈"[^>]* disabled/,
    'complete question remains editable while another player has a technical gap');
  const reviewRoot = $('ann-quality-review-enhanced');
  reviewRoot.events.click({target:{closest:() => ({disabled:false, dataset:{arStatus:'technical'}})}});
  detail = reviewRoot.querySelector('#ar-detail').innerHTML;
  assert.match(detail, /本题结果不完整，请先补齐/);
  assert.match(detail, /data-ar-label="优秀反馈"[^>]* disabled/,
    'the technical question itself stays read-only');

  // Translation is optional. A missing translation must not lock review, export or prompt a failed-row retry.
  env = environment(); ({context, run, $} = env);
  const translationGap = {...completion([], 1), missing_translation_ids:['P1']};
  const requests = [];
  context.consumeSSEGet = async (url, onEvent) => {
    requests.push(url);
    onEvent({type:'quality_done', count:1, complete_count:1, history_saved:true,
      missing_ids:[], missing_overall_ids:[], missing_translation_ids:['P1'], completion:translationGap,
      results:[{id:'P1', originals:{col_1:'Free Fire, PUBG'}, translations:{},
        q_labels:{col_1:'有效反馈'}, q_reasons:{col_1:'列出了两款游戏'}, overall:'有效反馈'}]});
  };
  await run('annRunQuality()');
  assert.equal(requests.length, 1);
  assert.equal(run('annHasIncompleteResults()'), false);
  assert.match($('ann-done-text').innerHTML, /1 行.*原文/);
  assert.doesNotMatch($('ann-done-text').innerHTML, /部分完成/);
  assert.equal($('ann-partial-retry').hidden, true);
  assert.equal($('ann-btn-download').disabled, false);
  const review = $('ann-quality-review-enhanced');
  review.events.click({target:{closest:() => ({dataset:{arStatus:'all'}})}});
  detail = review.querySelector('#ar-detail').innerHTML;
  assert.match(detail, /Free Fire, PUBG/);
  assert.doesNotMatch(detail, /data-ar-label="优秀反馈"[^>]* disabled|重试技术缺项/);
  review.events.click({target:{closest:() => ({dataset:{arView:'export'}})}});
  assert.doesNotMatch(review.querySelector('#ar-export-view').innerHTML, /部分完成/);
  assert.match(review.querySelector('#ar-export-view').innerHTML, /可直接下载.*保留原文/);
  assert.match($('ann-btn-quality-complete').textContent, /仅补译/);
  await $('ann-btn-quality-complete').events.click();
  assert.equal(requests.length, 2, 'translation retry is opt-in');
  assert.match(requests[1], /run-quality\?retry_ids=P1/);

  // Old sessions stored translation failures inside the blocking gaps.
  context.fetch = async () => jsonResponse(200, {annotate_completion:completion(['P1'], 1, ['第2列中文翻译'])});
  await run('annRefreshPartialRetry()');
  assert.equal(run('annHasIncompleteResults()'), false);
  assert.deepEqual([...run('annState.missingTranslationIds')], ['P1']);
  assert.equal($('ann-partial-retry').hidden, true);
  context.fetch = async () => jsonResponse(200, {annotate_completion:completion(['P1'], 1, ['第2列中文翻译','整体质量判断'])});
  await run('annRefreshPartialRetry()');
  assert.equal(run('annHasIncompleteResults()'), true);
  assert.deepEqual([...run("annState.completion.gaps.P1")], ['整体质量判断']);

  // An AI-only retry can fail without losing the user's confirmation or the download action.
  env = environment(); ({context, run, $, messages} = env);
  context.fetch = async () => jsonResponse(200, {annotate_completion:{...translationGap, ai_confirmation_complete:true}});
  run(`Object.assign(annState, {tasks:{quality:false, ai_detect:true}, aiResults:[{id:'P1'}],
    aiConfirmationComplete:true, confirmedAiIds:new Set(['P1'])})`);
  await run('annRefreshPartialRetry()');
  assert.deepEqual([...run('annState.missingTranslationIds')], ['P1']);
  context.consumeSSEGet = async url => { requests.push(url); throw new Error('模拟补译失败'); };
  await $('ann-btn-quality-complete').events.click();
  assert.match(requests.at(-1), /run-ai-detect\?retry_ids=P1/);
  assert.equal(run('annState.currentStep'), 6);
  assert.deepEqual([...run('annState.confirmedAiIds')], ['P1']);
  assert.equal($('ann-btn-download').disabled, false);
  assert.match(messages.at(-1).message, /已有 AI 结果仍可下载/);

  // AI-stage stale completion and stale missing arrays are replaced by the archived one-row truth.
  env = environment(); ({context, run, $, messages} = env);
  context.fetch = async url => {
    assert.match(String(url), /\/api\/history\/original-task$/);
    return jsonResponse(200, {id: 'original-task', annotate_completion: completion(['P1'])});
  };
  run('annShowDone()');
  assert.equal(run('annState.partialRetrySyncing'), true, 'retry is disabled while authoritative state loads');
  await flushAsync(); await flushAsync();
  assert.equal(run('annState.partialRetrySyncing'), false);
  assert.deepEqual([...run('annState.missingQualityIds')], ['P1']);
  assert.deepEqual([...run('annState.missingOverallIds')], []);
  assert.equal($('ann-partial-retry').inputs.length, 1);
  assert.equal($('ann-partial-retry').inputs[0].value, 'P1');

  // A second server check filters players completed since the panel was rendered.
  run(`Object.assign(annState, {
    completion: ${JSON.stringify(completion(['P1', 'P2']))},
    missingQualityIds:['P1','P2'], missingOverallIds:[], missingTranslationIds:[],
    partialRetrySyncedCompletion:null
  }); annShowDone({refreshCompletion:false});`);
  const urls = [];
  context.fetch = async () => jsonResponse(200, {id: 'original-task', annotate_completion: completion(['P1'])});
  context.consumeSSEGet = async (url, onEvent) => {
    urls.push(url);
    onEvent({type:'quality_done', count:2, complete_count:2, results:[],
      missing_ids:[], missing_overall_ids:[], missing_translation_ids:[], history_saved:true,
      completion:completion([])});
    return {type:'quality_done'};
  };
  let box = $('ann-partial-retry');
  box.querySelectorAll('[data-partial-id]').forEach(input => { input.checked = true; });
  await box.querySelector('[data-partial-run]').onclick();
  assert.equal(urls.length, 1);
  assert.match(urls[0], /retry_ids=P1/);
  assert.doesNotMatch(urls[0], /retry_ids=P2/);
  assert.ok(messages.some(item => /1 位已完成，本次只补 1 位/.test(item.message)));

  // If every selected player completed meanwhile, refresh the panel without calling the model.
  env = environment(); ({context, run, $, messages} = env);
  run('annShowDone({refreshCompletion:false})');
  context.fetch = async () => jsonResponse(200, {id: 'original-task', annotate_completion: completion([])});
  let modelCalls = 0;
  context.consumeSSEGet = async () => { modelCalls += 1; };
  box = $('ann-partial-retry'); box.querySelectorAll('[data-partial-id]')[0].checked = true;
  await box.querySelector('[data-partial-run]').onclick();
  assert.equal(modelCalls, 0);
  assert.equal($('ann-partial-retry').hidden, true);
  assert.ok(messages.some(item => /当前都已完成/.test(item.message)));

  // A delayed history response from an old task cannot overwrite a newly opened task.
  env = environment(); ({context, run} = env);
  let resolveHistory;
  context.fetch = () => new Promise(resolve => { resolveHistory = resolve; });
  const staleRefresh = run('annRefreshPartialRetry()');
  run(`annState.sessionId='new-task'; annState.partialRetrySyncVersion += 1;
    annState.partialRetrySyncing=false; annState.completion=${JSON.stringify(completion(['NEW']))};`);
  resolveHistory(jsonResponse(200, {id: 'original-task', annotate_completion: completion(['OLD'])}));
  await staleRefresh;
  assert.deepEqual([...run('annState.completion.missing_ids')], ['NEW']);

  // A failed GET handshake surfaces the backend detail, never a generic disconnect.
  env = environment(); ({context, run, messages} = env);
  run(`annState.qualityResults=[{id:'P0', originals:{col_1:'已有结果'}, q_labels:{col_1:'普通反馈'},
    q_reasons:{col_1:'已有可信结果'}, overall:'普通反馈', overall_reason:'已有可信结果'}]`);
  context.fetch = async () => jsonResponse(400, {detail: '所选玩家当前都没有缺项，请刷新结果后重新选择'});
  await run("annRunQuality({retryIds:['P1'], preserveReview:true})");
  assert.ok(messages.some(item => /所选玩家当前都没有缺项/.test(item.message)));
  assert.ok(!messages.some(item => /连接中断/.test(item.message)));

  // Batch results become previewable before the terminal event; a later disconnect keeps them in memory.
  env = environment(); ({context, run, $, messages} = env);
  let unexpectedHistoryReads = 0;
  context.fetch = async () => { unexpectedHistoryReads += 1; return jsonResponse(404, {detail:'历史记录不存在'}); };
  context.consumeSSEGet = async (url, onEvent) => {
    onEvent({type:'progress', done:1, total:1, complete_count:1,
      results:[{id:'P1', originals:{col_1:'具体回答'}, translations:{col_1:'具体回答'},
        q_labels:{col_1:'普通反馈'}, q_reasons:{col_1:'回答满足题意'}, q_evidence:{col_1:'具体回答'},
        overall:'普通反馈', overall_reason:'整体回答满足题意'}],
      missing_ids:['P2'], missing_overall_ids:['P2'], completion:completion(['P2'])});
    onEvent({type:'progress', phase:'translation', done:1, total:1,
      msg:'质量判断已返回，正在补齐中文翻译…'});
    throw new Error('模拟连接提前结束');
  };
  await run('annRunQuality()');
  assert.equal(run('annState.qualityResults.length'), 1);
  assert.equal(run('annState.qualityCount'), 1);
  assert.equal($('ann-btn-quality-preview').hidden, false);
  assert.equal($('ann-quality-progress-bar').style.width, '95%');
  assert.equal(run('annState.currentStep'), 6);
  assert.equal(unexpectedHistoryReads, 0, 'in-memory batch results avoid a premature history GET');
  assert.ok(messages.some(item => /已保留 1 条已返回结果/.test(item.message)));

  // Opening the partial preview while quality work is still running never reads absent or stale history.
  env = environment(); ({context, run, $} = env);
  run(`Object.assign(annState, {qualityReviewRunning:true, historySaved:true, qualityCount:1,
    qualityResults:[{id:'P1', originals:{col_1:'具体回答'}, q_labels:{col_1:'普通反馈'},
      q_reasons:{col_1:'回答满足题意'}, overall:'普通反馈', overall_reason:'整体回答满足题意'}],
    completion:${JSON.stringify(completion(['P2']))}, missingQualityIds:['P2'], missingOverallIds:['P2']})`);
  let previewHistoryReads = 0;
  context.fetch = async () => { previewHistoryReads += 1; return jsonResponse(404, {detail:'历史记录不存在'}); };
  $('ann-btn-quality-preview').events.click();
  await flushAsync();
  assert.equal(run('annState.currentStep'), 6);
  assert.equal(previewHistoryReads, 0, 'running preview must not replace live results with history');

  // Before any result record arrives, the preview stays hidden and no unknown history is requested.
  env = environment(); ({context, run, $, messages} = env);
  run('annState.historySaved=null');
  let unknownHistoryReads = 0;
  context.fetch = async () => { unknownHistoryReads += 1; return jsonResponse(404, {detail:'历史记录不存在'}); };
  context.consumeSSEGet = async () => { throw new Error('模拟首批前中断'); };
  await run('annRunQuality()');
  assert.equal($('ann-btn-quality-preview').hidden, true);
  assert.equal(unknownHistoryReads, 0, 'history recovery requires evidence that history was saved');

  // If history is unavailable, selection remains usable and the backend is still the final filter.
  env = environment(); ({context, run, $, messages} = env);
  run('annShowDone({refreshCompletion:false})');
  context.fetch = async () => jsonResponse(404, {detail: '历史记录不存在'});
  const fallbackUrls = [];
  context.consumeSSEGet = async (url, onEvent) => {
    fallbackUrls.push(url);
    onEvent({type:'quality_done', count:1, complete_count:1, results:[], missing_ids:['P2'],
      missing_overall_ids:[], missing_translation_ids:[], history_saved:true, completion:completion(['P2'])});
    return {type:'quality_done'};
  };
  box = $('ann-partial-retry'); box.querySelectorAll('[data-partial-id]')[0].checked = true;
  await box.querySelector('[data-partial-run]').onclick();
  assert.equal(fallbackUrls.length, 1);
  assert.ok(messages.some(item => /未能校正最新缺项/.test(item.message)));

  console.log('PASS: incremental quality preview, disconnect retention, hidden/button styling, translation progress and optional retries, safe history recovery, review editability, retry sync, and GET SSE framing');
}

function serveFixture() {
  const http = require('node:http');
  const page = fs.readFileSync(path.join(root, 'static/index.html'), 'utf8')
    .replace(/<script\b[^>]*>[\s\S]*?<\/script>/g, '')
    .replace('</body>', `<style>.sidebar{display:none}.main{margin-left:0;width:100%}#ann-partial-retry{padding:20px;border:1px solid #ccc;border-radius:12px;margin:20px 0}#ann-partial-retry button{margin:8px;padding:8px}</style>
      <script>
      const $=id=>document.getElementById(id);
      const annPanels=Array.from({length:6},(_,i)=>$('ann-panel-'+(i+1)));
      const esc=v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');
      const formatReportDuration=()=>'';
      const showToast=(message)=>{const p=document.createElement('p');p.setAttribute('role','alert');p.textContent=message;$('toast-container').appendChild(p)};
      </script>
      <script src="/static/js/features/annotate.js"></script>
      <script src="/static/js/features/annotate_review.js"></script>
      <script>
      document.querySelectorAll('.panel').forEach(p=>p.classList.add('panel--hidden'));
      Object.assign(annState,{sessionId:'synthetic',tasks:{quality:true,ai_detect:false},headers:['玩家','是否遇到问题'],openTextCols:[1],qualityCount:0,
        missingQualityIds:['P1','P2'],missingOverallIds:['P1','P2'],historySaved:true,
        completion:{partial:true,total:2,complete:0,missing_ids:['P1','P2'],gaps:{P1:['质量判断'],P2:['质量判断']}},
        qualityResults:['P1','P2'].map(id=>({id,originals:{col_1:'没有问题'},q_labels:{},q_reasons:{},overall_pending:true}))});
      async function consumeSSEGet(url, callback){
        const selected=new URL(url,location.href).searchParams.getAll('retry_ids');
        const results=annState.qualityResults.map(r=>selected.includes(r.id)?{...r,q_labels:{col_1:'有效反馈'},q_reasons:{col_1:'明确回答没有问题'},overall:'有效反馈',overall_pending:false,overall_reason:'回答满足题意'}:r);
        const missing=results.filter(r=>r.overall_pending).map(r=>r.id);
        callback({type:'quality_done',results,count:2,complete_count:2-missing.length,missing_ids:missing,missing_overall_ids:missing,missing_translation_ids:[],history_saved:true,
          completion:{partial:missing.length>0,total:2,complete:2-missing.length,missing_ids:missing,gaps:Object.fromEntries(missing.map(id=>[id,['质量判断']]))}});
      }
      if(new URLSearchParams(location.search).has('quality-running')){
        annState.qualityResults=[{id:'P1',originals:{col_1:'没有问题'},translations:{col_1:'没有问题'},
          q_labels:{col_1:'有效反馈'},q_reasons:{col_1:'明确回答没有问题'},overall:'有效反馈',overall_pending:false,
          overall_reason:'回答满足题意'}];
        annState.qualityCount=1;
        annGoStep(5);
        $('ann-quality-progress-bar').style.width='95%';
        $('ann-quality-progress-msg').textContent='质量判断已返回，正在补齐中文翻译…';
        $('ann-btn-quality-preview').hidden=false;
      }else{
        annGoStep(6);annShowDone({quiet:true});
      }
      </script></body>`);
  http.createServer((request, response) => {
    const pathname = new URL(request.url, 'http://localhost').pathname;
    if (pathname === '/') { response.setHeader('Content-Type','text/html; charset=utf-8'); response.end(page); return; }
    if (pathname.startsWith('/api/')) { response.writeHead(400, {'Content-Type':'application/json'}); response.end(JSON.stringify({detail:'模拟下载失败：页面和已有结果必须保留'})); return; }
    const file = path.resolve(root, '.' + pathname);
    if (!file.startsWith(path.join(root, 'static') + path.sep) || !fs.existsSync(file)) { response.writeHead(404); response.end(); return; }
    const type = file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'application/octet-stream';
    response.setHeader('Content-Type',type); fs.createReadStream(file).pipe(response);
  }).listen(8013, '127.0.0.1', () => console.log('Synthetic UI fixture http://127.0.0.1:8013/ (no model calls, no data writes)'));
}

if (require.main === module) {
  if (process.argv.includes('--serve')) serveFixture();
  else check().catch(error => { console.error(error); process.exitCode = 1; });
}
