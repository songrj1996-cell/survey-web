// Report sources and versioned export links.
'use strict';

function reportExportUrl(url, version, scope = 'body') {
  const target = new URL(url, window.location.origin);
  if (version) target.searchParams.set('version', String(version));
  target.searchParams.set('scope', scope === 'evidence' ? 'evidence' : 'body');
  return target.pathname + target.search;
}

let reportSourceContext=null;
let reportSourceSerial=0;
function renderReportSourcesToolbar(ctx) {
  const host = $('report-evidence-tools');
  if (!host) return;
  host.replaceChildren();
  const questions = ctx.inputSnapshot?.source_questions || [];
  if (!questions.some(question => question.sources?.length)) return;
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'btn btn--ghost report-sources-trigger';
  button.textContent = '查看回答原文';
  button.setAttribute('aria-haspopup', 'dialog');
  button.addEventListener('click', () => openReportSources(questions));
  host.append(button);
}

function openReportSources(questions) {
  const ctx = activeReportCtx();
  reportSourceContext = {
    id: activeReportId(), historyId: state.viewMode === 'history' ? state.historyId : null,
    version: activeVersionNumber(ctx) || 1, reportContext: ctx, viewMode: state.viewMode,
    questionKey: '', offset: 0, limit: 50, query: '', pageItems: [],
    readingBody: document.querySelector('#panel-5 .report-document .report-body'),
  };
  reportSourceContext.readingPosition = reportSourceContext.readingBody?.scrollTop;
  $('report-sources-context').textContent = 'V' + reportSourceContext.version + ' · ' + reportModeLabel(ctx.reportMode)
    + ' · 原文只代表对应回答，中文译文在首次查看本页时生成';
  const filter = $('report-sources-question');
  filter.replaceChildren(new Option('全部题目', ''));
  questions.filter(question => question.sources?.length).forEach(question => {
    filter.add(new Option(question.question, question.question_key));
  });
  $('report-sources-query').value = '';
  $('report-sources-dialog').showModal();
  loadReportSources();
}

function reportSourceRequestCurrent(context, serial) {
  return context === reportSourceContext && serial === reportSourceSerial
    && context.reportContext === activeReportCtx() && context.viewMode === state.viewMode
    && context.id === activeReportId() && context.version === (activeVersionNumber(activeReportCtx()) || 1);
}
function sourcePlayerFields(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return [];
  return Object.entries(value).filter(([key, item]) => key && (typeof item === 'string' || typeof item === 'number') && String(item).trim());
}
function renderSourcePlayerInfo(item) {
  const entries = [...sourcePlayerFields(item.ids), ...sourcePlayerFields(item.profile)];
  if (!entries.length) return null;
  const info = document.createElement('dl'); info.className = 'report-source-player';
  entries.forEach(([name, value]) => {
    const field = document.createElement('div'); field.className = 'report-source-player__field';
    const label = document.createElement('dt'); label.textContent = name;
    const text = document.createElement('dd'); text.textContent = String(value);
    field.append(label, text); info.append(field);
  });
  return info;
}
function renderReportSourceItems(items, context, serial = reportSourceSerial) {
  $('report-sources-list').replaceChildren();
  items.forEach(item => {
    const row = document.createElement('article'); row.className = 'report-source-item';
    const title = document.createElement('strong'); title.textContent = `${context.questionKey ? '' : item.question+' · '}原文 ${item.response_id}`;
    const translation = document.createElement('div'); translation.className = 'report-source-translation';
    translation.dataset.status = item.translation_status || 'pending';
    const translationLabel = document.createElement('span'); translationLabel.className = 'report-source-label'; translationLabel.textContent = '中文译文';
    const translatedText = document.createElement('p');
    if (item.translation_status === 'complete') {
      translatedText.textContent = item.translation_zh;
    } else if (item.translation_status === 'failed') {
      const reason = ({call_timeout:'本次翻译超时，请重试',page_timeout:'本页翻译超时，请重试',
        input_budget_exceeded:'这条回复过长，暂时无法完成翻译',model_error:'翻译服务暂不可用，请重试',
        missing_translation:'未收到完整译文，请重试',invalid_structure:'未收到有效译文，请重试',
        invalid_translation:'未收到有效中文译文，请重试',translation_unavailable:'翻译服务暂不可用，请重试',
        cancelled:'翻译已中断，请重试'})[item.translation_error] || item.translation_error;
      translatedText.textContent = `翻译未完成${reason ? `：${reason}` : ''}`;
    } else {
      translatedText.textContent = '正在翻译…首次查看本页时需要稍等。';
    }
    translation.append(translationLabel, translatedText);
    if (item.translation_status === 'failed') {
      const retry = document.createElement('button'); retry.type = 'button'; retry.className = 'btn btn--ghost report-source-retry';
      retry.textContent = '重试翻译';
      retry.addEventListener('click', () => {
        if (reportSourceRequestCurrent(context, serial) && item.translation_status === 'failed') {
          translateReportSourceItems(context, serial, [item.response_id]);
        }
      });
      translation.append(retry);
    }
    const original = document.createElement('div'); original.className = 'report-source-original';
    const originalLabel = document.createElement('span'); originalLabel.className = 'report-source-label'; originalLabel.textContent = '原文';
    const text = document.createElement('p'); text.textContent = item.text || '';
    original.append(originalLabel, text);
    row.append(title);
    const playerInfo = renderSourcePlayerInfo(item);
    if (playerInfo) row.append(playerInfo);
    row.append(translation, original); $('report-sources-list').append(row);
  });
}
function prepareReportSourcePage(items, context, serial) {
  // The server owns translation caching; only this visible page is retained here.
  context.pageItems = items.map(item => ({
    response_id: String(item.response_id), text: String(item.text || ''),
    question: item.question || context.question, question_key: item.question_key || context.questionKey,
    profile: item.profile || {}, ids: item.ids || {},
    translation_zh: '', translation_status: 'pending', translation_error: '',
  }));
  renderReportSourceItems(context.pageItems, context, serial);
}
async function translateReportSourceItems(context, serial, retryIds = null) {
  if (!reportSourceRequestCurrent(context, serial)) return;
  const pageItems = context.pageItems;
  const requestedIds = retryIds ? new Set(retryIds.map(String)) : null;
  const requested = pageItems.filter(item => requestedIds
    ? requestedIds.has(item.response_id) && item.translation_status === 'failed'
    : item.translation_status === 'pending');
  if (!requested.length) return;
  requested.forEach(item => { item.translation_status = 'pending'; item.translation_error = ''; });
  renderReportSourceItems(pageItems, context, serial);
  const body = {version: context.version, response_ids: requested.map(item => item.response_id)};
  if (context.historyId) body.history_id = context.historyId;
  try {
    const response = await fetch(`/api/report/${encodeURIComponent(context.id)}/sources/translate`, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '翻译服务暂不可用');
    if (!reportSourceRequestCurrent(context, serial) || context.pageItems !== pageItems) return;
    const translated = new Map((Array.isArray(data.items) ? data.items : []).map(item => [String(item.response_id), item]));
    requested.forEach(item => {
      const result = translated.get(item.response_id);
      const sameSource = result && result.text === item.text && result.question_key === item.question_key;
      if (sameSource) {
        if (result.profile) item.profile = result.profile;
        if (result.ids) item.ids = result.ids;
      }
      if (sameSource && result.translation_status === 'complete' && typeof result.translation_zh === 'string' && result.translation_zh.trim()) {
        item.translation_zh = result.translation_zh;
        item.translation_status = 'complete';
      } else {
        item.translation_status = 'failed';
        item.translation_error = result && !sameSource ? '原文版本不匹配，请重新打开证据'
          : String(result?.translation_error || '未获取到中文译文，请重试').slice(0, 180);
      }
    });
  } catch (error) {
    if (!reportSourceRequestCurrent(context, serial) || context.pageItems !== pageItems) return;
    requested.forEach(item => {
      item.translation_status = 'failed'; item.translation_error = String(error.message || '翻译服务暂不可用').slice(0, 180);
    });
  }
  if (reportSourceRequestCurrent(context, serial) && context.pageItems === pageItems) renderReportSourceItems(pageItems, context, serial);
}
async function loadReportSources() {
  const context=reportSourceContext, serial=++reportSourceSerial;
  if(!context)return;
  context.pageItems=[];
  $('report-sources-list').textContent='正在读取原文…';
  $('report-sources-prev').disabled=true;$('report-sources-next').disabled=true;
  const params=new URLSearchParams({version:String(context.version||1),question_key:context.questionKey,offset:String(context.offset),limit:String(context.limit),q:context.query});
  if(context.historyId)params.set('history_id',context.historyId);
  try {
    const response=await fetch(`/api/report/${encodeURIComponent(context.id)}/sources?${params}`);const data=await response.json();
    if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:'原文读取失败');
    if(!reportSourceRequestCurrent(context,serial))return;
    prepareReportSourcePage(data.items || [], context, serial);
    if(!data.items?.length)$('report-sources-list').textContent='没有匹配的回答原文。';
    const total=Number(data.total)||0;
    $('report-sources-page').textContent=`${total?context.offset+1:0}–${Math.min(context.offset+context.limit,total)} / ${total} 条`;
    $('report-sources-prev').disabled=context.offset===0;
    $('report-sources-next').disabled=context.offset+context.limit>=total;
    await translateReportSourceItems(context,serial);
  } catch(error){if(reportSourceRequestCurrent(context,serial))$('report-sources-list').textContent=error.message;}
}
$('report-sources-question').addEventListener('change', event => {
  if (!reportSourceContext) return;
  reportSourceContext.questionKey = event.target.value;
  reportSourceContext.offset = 0;
  loadReportSources();
});
$('report-sources-search').addEventListener('submit',event=>{event.preventDefault();if(!reportSourceContext)return;reportSourceContext.query=$('report-sources-query').value.trim();reportSourceContext.offset=0;loadReportSources();});
$('report-sources-prev').addEventListener('click',()=>{if(!reportSourceContext)return;reportSourceContext.offset=Math.max(0,reportSourceContext.offset-reportSourceContext.limit);loadReportSources();});
$('report-sources-next').addEventListener('click',()=>{if(!reportSourceContext)return;reportSourceContext.offset+=reportSourceContext.limit;loadReportSources();});
$('report-sources-close').addEventListener('click',()=>{$('report-sources-dialog').close();});
let reportSourceBackdropPressed = false;
function isReportSourceBackdrop(event) {
  const dialog = $('report-sources-dialog');
  if (event.target !== dialog) return false;
  const bounds = dialog.getBoundingClientRect();
  return event.clientX < bounds.left || event.clientX > bounds.right
    || event.clientY < bounds.top || event.clientY > bounds.bottom;
}
$('report-sources-dialog').addEventListener('pointerdown', event => {
  reportSourceBackdropPressed = event.button === 0 && isReportSourceBackdrop(event);
});
$('report-sources-dialog').addEventListener('pointercancel', () => { reportSourceBackdropPressed = false; });
$('report-sources-dialog').addEventListener('click', event => {
  const shouldClose = reportSourceBackdropPressed && isReportSourceBackdrop(event);
  reportSourceBackdropPressed = false;
  if (shouldClose) $('report-sources-dialog').close();
});
$('report-sources-dialog').addEventListener('close',()=>{
  reportSourceBackdropPressed = false;
  const context = reportSourceContext;
  if (context && reportSourceRequestCurrent(context, reportSourceSerial) && context.readingBody) {
    context.readingBody.scrollTop = context.readingPosition;
  }
  reportSourceContext=null;reportSourceSerial++;
});
