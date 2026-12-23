// ============================================================
// 历史记录抽屉
// ============================================================

const HISTORY_REPORT_MODES = {
  quick: '快速总结',
  insight: '观点洞察',
  statistics: '统计解读',
  legacy: '历史默认',
};
const HISTORY_DEFAULT_FILTERS = { type: 'all', from: '', to: '', reportMode: 'all', groupKey: '' };
const historyNarrowLayout = window.matchMedia('(max-width: 820px)');

const historyState = {
  all: [],
  loaded: false,
  filters: { ...HISTORY_DEFAULT_FILTERS },
  view: 'flat',
  openVersionCardId: null,
  collapsedGroups: new Set(),
};
let historyEntryLoadSerial = 0;
let historyListRequestSerial = 0;
let historyListLoadSerial = 0;

function openHistoryDrawer() {
  openDrawer('history-drawer');
  loadHistory();
  window.ReportJobs?.refresh();
}

// The initial document already contains a spinner for this drawer.
$('history-body').querySelector(':scope > .hist-empty > .spinner')?.parentElement.remove();
$('btn-open-history').addEventListener('click', openHistoryDrawer);

function visibleHistoryItems(list) {
  return Array.isArray(list) ? list.filter(item => item && item.mode !== 'annotate') : [];
}

async function loadHistory() {
  const body = $('history-body');
  const serial = ++historyListRequestSerial;
  historyListLoadSerial = serial;
  const spinnerTimer = historyState.loaded ? null : setTimeout(() => {
    if (serial !== historyListLoadSerial || historyState.loaded) return;
    body.innerHTML = `<div id="history-report-jobs"></div><div class="hist-empty"><div class="spinner" style="margin:0 auto"></div></div>`;
    window.ReportJobs?.renderHistory();
  }, 150);
  try {
    const resp = await fetch('/api/history');
    const list = await resp.json();
    if (!resp.ok) throw new Error((list && list.detail) || '加载失败');
    if (serial !== historyListLoadSerial) return;
    historyState.loaded = true;
    historyState.all = visibleHistoryItems(list);
    renderHistoryPanel();
  } catch (e) {
    if (serial !== historyListLoadSerial) return;
    if (historyState.loaded) {
      showToast('刷新历史失败：' + e.message, 'error');
      return;
    }
    body.innerHTML = `<div id="history-report-jobs"></div><div class="hist-empty">加载历史失败：${esc(e.message)}</div>`;
    window.ReportJobs?.renderHistory();
  } finally {
    clearTimeout(spinnerTimer);
  }
}

async function refreshHistoryEntryAfterGeneration(historyId) {
  const targetId = String(historyId || '').trim();
  if (!targetId) return null;

  const serial = ++historyListRequestSerial;
  const listResp = await fetch('/api/history');
  const list = await listResp.json().catch(() => []);
  if (!listResp.ok) throw new Error((list && list.detail) || '刷新历史记录失败');
  if (serial >= historyListLoadSerial) {
    historyListLoadSerial = serial;
    historyState.loaded = true;
    historyState.all = visibleHistoryItems(list);
    if ($('history-drawer')?.classList.contains('drawer--open')) renderHistoryPanel();
  }
  const summary = historyState.all.find(item => String(item.id) === targetId) || null;

  const isActiveTarget = state.viewMode === 'history'
    && String(state.historyReport.id || state.historyId || '') === targetId;
  if (isActiveTarget) {
    const selectedVersion = activeVersionNumber(state.historyReport);
    const detailUrl = selectedVersion
      ? `/api/history/${encodeURIComponent(targetId)}?version=${encodeURIComponent(selectedVersion)}`
      : `/api/history/${encodeURIComponent(targetId)}`;
    const detailResp = await fetch(detailUrl);
    const detail = await detailResp.json().catch(() => ({}));
    if (
      detailResp.ok
      && state.viewMode === 'history'
      && String(state.historyReport.id || '') === targetId
      && activeVersionNumber(state.historyReport) === selectedVersion
    ) {
      syncReportVersionMeta(state.historyReport, {
        partial_rerun: detail.partial_rerun,
        report_audit: detail.report_audit || null,
        input_snapshot: detail.input_snapshot || null,
        report_mode: detail.report_mode,
        report_status: detail.report_status,
        versions: detail.report_versions || summary?.report_versions || [],
        active_version: detail.active_report_version || detail.active_version || summary?.active_report_version,
        selected_version: selectedVersion,
        max_versions: detail.max_versions || summary?.max_versions,
        can_generate_version: false,
        report_duration_seconds: detail.report_duration_seconds,
        report_completed_at: detail.report_completed_at,
        report_llm_usage: detail.report_llm_usage,
      });
      updateReportVersionUi();
      updateReportContextSwitch();
    }
  }
  return summary;
}

function renderHistoryPanel() {
  const body = $('history-body');
  const list = visibleHistoryItems(historyState.all);
  if (!list.length) {
    body.innerHTML = `<div id="history-report-jobs"></div><div class="hist-empty">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M3.05 13A9 9 0 1 0 6 5.3L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/></svg>
        暂无历史记录，生成报告后会自动保存最近 20 份
      </div>`;
    window.ReportJobs?.renderHistory();
    return;
  }

  const canFilterSurveys = ['all', 'survey'].includes(historyState.filters.type);
  const groups = groupHistorySurveys(list);
  const selectedGroup = groups.get(historyState.filters.groupKey);
  if (!selectedGroup) historyState.filters.groupKey = '';
  const filtered = filterHistoryList(list);
  if (!filtered.some(item => String(item.id) === historyState.openVersionCardId && item.version_cards?.length > 1)) {
    historyState.openVersionCardId = null;
  }
  body.innerHTML = `
    <div class="hist-filter-bar">
      ${renderHistoryFilters(filtered.length, list.length)}
      ${canFilterSurveys ? renderHistorySurveyFilters() : ''}
      ${selectedGroup ? renderHistoryGroupBanner(selectedGroup[0].source_group_label, filtered) : ''}
    </div>
    <div id="history-report-jobs"></div>
    ${filtered.length
      ? canFilterSurveys && historyState.view === 'grouped'
        ? renderHistoryGroups(filtered)
        : renderHistoryGrid(filtered, groups)
      : `<div class="hist-empty">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M3.05 13A9 9 0 1 0 6 5.3L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/></svg>
          没有符合筛选条件的历史记录
        </div>`}`;
  window.ReportJobs?.renderHistory();
}

function renderHistoryFilters(count, total) {
  const f = historyState.filters;
  return `
    <div class="hist-filters">
      <div class="hist-filter hist-filter--type">
        <span>报告类型</span>
        <div class="hist-type-filter" role="group" aria-label="报告类型筛选">
          <button type="button" class="${f.type === 'all' ? 'active' : ''}" data-hist-filter-type="all">全部类型</button>
          <button type="button" class="${f.type === 'survey' ? 'active' : ''}" data-hist-filter-type="survey">问卷分析</button>
          <button type="button" class="${f.type === 'interview' ? 'active' : ''}" data-hist-filter-type="interview">访谈报告</button>
          <button type="button" class="${f.type === 'comment' ? 'active' : ''}" data-hist-filter-type="comment">评论分析</button>
        </div>
      </div>
      <label class="hist-filter">
        <span>生成时间</span>
        <input type="date" data-hist-filter-from value="${esc(f.from)}">
      </label>
      <label class="hist-filter hist-filter--compact">
        <span>至</span>
        <input type="date" data-hist-filter-to value="${esc(f.to)}">
      </label>
      <button class="hist-filter__clear" type="button" data-hist-filter-clear>重置</button>
      <div class="hist-filter__count">显示 ${esc(count)} / ${esc(total)} 份</div>
    </div>`;
}

function renderHistorySurveyFilters() {
  const renderOptions = (options, current, attr) => Object.entries(options).map(([key, label]) => `
    <button type="button" data-hist-${attr}="${key}" aria-pressed="${key === current}">${label}</button>`).join('');
  return `
    <div class="hist-subbar">
      <div class="hist-subbar__control">
        <span>报告方式</span>
        <div class="hist-segments" role="group" aria-label="报告方式筛选">
          ${renderOptions({ all: '全部方式', ...HISTORY_REPORT_MODES }, historyState.filters.reportMode, 'filter-report-mode')}
        </div>
      </div>
      <div class="hist-subbar__control">
        <span>视图</span>
        <div class="hist-segments" role="group" aria-label="历史记录视图">
          ${renderOptions({ flat: '卡片平铺', grouped: '按问卷归组' }, historyState.view, 'view')}
        </div>
      </div>
    </div>`;
}

function groupHistorySurveys(items) {
  const groups = new Map();
  for (const item of items) {
    const key = item.source_group_key;
    if (!key || historyTypeKey(item.mode) !== 'survey') continue;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }
  return groups;
}

function historyVersionCount(item) {
  return Number(item.version_cards?.length || item.report_versions?.length || item.version_count) || 1;
}

function historyGroupStats(items) {
  const versions = items.reduce((sum, item) => sum + historyVersionCount(item), 0);
  return `${items.length} 份报告 · 合计 ${versions} 个版本`;
}

function renderHistoryGroupBanner(label, items) {
  return `
    <div class="hist-group-banner">
      <div class="hist-group-banner__text">
        <strong>已筛选同一份问卷：</strong>
        <span class="hist-ellipsis" title="${esc(label)}">${esc(label)}</span>
        <span>（${historyGroupStats(items)}）</span>
      </div>
      <button class="hist-small-btn" type="button" data-hist-clear-group>查看全部问卷 ×</button>
    </div>`;
}

function renderHistoryGroups(items) {
  const groups = groupHistorySurveys(items);
  const ungrouped = items.filter(item => !groups.has(item.source_group_key) || historyTypeKey(item.mode) !== 'survey');
  const sections = [...groups].map(([key, reports]) => {
    const collapsed = historyState.collapsedGroups.has(key);
    const label = esc(reports[0].source_group_label);
    const modes = new Set(reports.map(item => item.display_report_mode));
    return `
      <section class="hist-group">
        <button class="hist-group__head" type="button" data-hist-toggle-group="${esc(key)}" aria-expanded="${!collapsed}">
          <span class="hist-group__summary">
            <span class="hist-group__arrow" aria-hidden="true">${collapsed ? '▾' : '▴'}</span>
            <strong class="hist-ellipsis" title="${label}">${label}</strong>
            <span class="hist-group__stats">${historyGroupStats(reports)}</span>
          </span>
          <span class="hist-group__modes">${[...modes].map(mode => renderHistoryModePill(mode, true)).join('')}</span>
        </button>
        ${collapsed ? '' : `<div class="hist-group__body">${renderHistoryGrid(reports)}</div>`}
      </section>`;
  });
  if (ungrouped.length) sections.push(renderHistoryGrid(ungrouped));
  return `<div class="hist-groups">${sections.join('')}</div>`;
}

function renderHistoryGrid(items, groups = new Map()) {
  const cells = [];
  const columns = historyNarrowLayout.matches ? 1 : 2;
  for (let offset = 0; offset < items.length; offset += columns) {
    const row = items.slice(offset, offset + columns);
    for (const item of row) {
      cells.push(renderHistoryCard(item, groups.get(item.source_group_key)?.length || 0));
    }
    const expanded = row.findIndex(item => isHistoryVersionExpanded(item));
    if (expanded !== -1) {
      cells.push(renderHistoryVersionPanel(row[expanded], expanded === 0 ? 'left' : 'right'));
    }
  }
  return `<div class="hist-list">${cells.join('')}</div>`;
}

function filterHistoryList(list) {
  const { type, from, to, reportMode, groupKey } = historyState.filters;
  return list.filter(item => {
    const itemType = historyTypeKey(item.mode);
    if (type !== 'all' && itemType !== type) return false;
    if (reportMode !== 'all' && (itemType !== 'survey' || item.display_report_mode !== reportMode)) return false;
    if (groupKey && (itemType !== 'survey' || item.source_group_key !== groupKey)) return false;
    const date = historyDateKey(item.created_at);
    if ((from || to) && !date) return false;
    if (from && date && date < from) return false;
    if (to && date && date > to) return false;
    return true;
  });
}

function historyDateKey(value) {
  return formatBeijingTime(value).slice(0, 10);
}

function historyTypeKey(mode) {
  if (mode === 'interview') return 'interview';
  if (mode === 'comment') return 'comment';
  return 'survey';
}

function historyReportNumber(h) {
  return String(h.report_no || '').trim()
    || (h.id ? `R-${String(h.id).slice(0, 4).toUpperCase()}` : 'R-?');
}

function renderHistoryModePill(mode, compact = false) {
  const key = Object.hasOwn(HISTORY_REPORT_MODES, mode) ? mode : 'legacy';
  return `<span class="hist-mode-pill hist-mode-pill--${key}${compact ? ' hist-mode-pill--compact' : ''}">${HISTORY_REPORT_MODES[key]}</span>`;
}

function isHistoryVersionExpanded(item) {
  return historyState.openVersionCardId === String(item.id) && item.version_cards?.length > 1;
}

function renderHistoryVersionBadge(item) {
  const count = historyVersionCount(item);
  if (count <= 1 || !item.version_cards?.length) {
    return `<span class="hist-version-badge">${count} 个版本</span>`;
  }
  const open = isHistoryVersionExpanded(item);
  return `<button class="hist-version-badge hist-version-badge--toggle" type="button" data-hist-toggle-versions="${esc(item.id)}" aria-expanded="${open}">
    ${count} 个版本 <span aria-hidden="true">${open ? '▴' : '▾'}</span>
  </button>`;
}

function renderHistoryVersionPanel(item, side) {
  return `
    <div class="hist-ver-panel hist-ver-panel--${side}">
      <div class="hist-ver-panel__head">
        <div class="hist-ver-panel__summary">
          <span class="hist-card__no">${esc(historyReportNumber(item))}</span>
          <strong class="hist-ellipsis" title="${esc(item.title)}">${esc(item.title)}</strong>
          <span class="hist-ver-panel__count">· 共 ${historyVersionCount(item)} 个版本</span>
        </div>
        <button class="hist-small-btn" type="button" data-hist-close-versions>收起 ✕</button>
      </div>
      <div class="hist-ver-panel__rows">
        ${[...item.version_cards].sort((a, b) => b.version - a.version).map(version => renderHistoryVersionRow(item.id, version, item.version_cards)).join('')}
      </div>
    </div>`;
}

function renderHistoryVersionRow(historyId, version, cards = []) {
  const manual = version.kind === 'manual';
  const label = manual ? '手工版' : 'V' + esc(version.version);
  const duration = formatReportDuration(version.report_duration_seconds);
  const time = [formatTime(version.created_at) || '时间未记录', duration].filter(Boolean).join(' · ');
  const target = version.rerun_details?.target_label;
  const qa = version.qa_count > 0 ? `已追问 ${version.qa_count} 轮` : version.has_qa ? '已追问' : '';
  let revision = '首次生成';
  if (manual) {
    revision = `基于 V${version.base_version} · 最后保存于 ${time}`;
  } else if (version.kind !== 'initial') {
    const fromManual = cards.some(v => v.kind === 'manual' && v.version === version.base_version);
    const base = fromManual ? '基于手工版 ' : version.base_version != null ? `基于 V${version.base_version} ` : '';
    const action = target ? `局部重做（${target}）` : '重新生成';
    revision = [base + action, version.instruction].filter(Boolean).join(' · ');
  }
  return `
    <div class="hist-ver-row${version.is_active ? ' hist-ver-row--current' : ''}">
      <div class="hist-ver-row__main">
        <div class="hist-ver-row__meta">
          <span class="hist-ver-row__number${manual ? ' report-manual-pill' : ''}" title="${esc(revision)}">${label}</span>
          ${version.is_active ? '<span class="hist-ver-row__current">当前生效</span>' : ''}
          ${renderHistoryModePill(version.display_report_mode, true)}
          ${qa ? `<span class="hist-ver-row__qa">${esc(qa)}</span>` : ''}
          <span class="hist-ver-row__time">${esc(time)}</span>
        </div>
        <div class="hist-ellipsis" title="${esc(revision)}">${esc(revision)}</div>
      </div>
      <button class="hist-small-btn hist-ver-row__open" type="button" data-hist-open-version="${esc(version.version)}" data-hist-entry-id="${esc(historyId)}">打开 ${label}</button>
    </div>`;
}

function renderHistoryCard(h, sameGroupCount) {
  const isActive = (state.viewMode === 'history' && state.historyId === h.id)
    || (h.mode === 'interview' && ivState.fromHistory && ivState.sessionId === h.id);
  const isExpanded = isHistoryVersionExpanded(h);
  const source = historySourceMeta(h.mode);
  const isSurvey = source.key === 'survey' && h.display_report_mode !== '';
  const qa = historyQaMeta(h);
  const quantity = historyQuantityText(h);
  const action = h.can_edit === false ? '' : `<button class="hist-card__edit" type="button" data-hist-edit title="修改报告名称" aria-label="修改报告名称">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M12 20h9"/>
            <path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/>
          </svg>
          <span>改名</span>
        </button>`;
  const duration = formatReportDuration(h.report_duration_seconds);
  const durationText = duration ? `总耗时 ${duration}` : '';
  return `
    <div class="hist-card hist-card--${esc(source.key)}${isActive ? ' hist-card--active' : ''}${isExpanded ? ' hist-card--expanded-source' : ''}" data-hist-id="${esc(h.id)}">
      <div class="hist-card__top">
        <span class="hist-card__no">${esc(historyReportNumber(h))}</span>
        ${isSurvey ? renderHistoryVersionBadge(h) : ''}
        ${isSurvey ? renderHistoryModePill(h.display_report_mode) : `<span class="hist-card__source hist-card__source--${esc(source.key)}">${esc(source.label)}</span>`}
      </div>
      <div class="hist-card__title-row">
        <div class="hist-card__title" data-hist-title>${esc(h.title)}</div>
      </div>
      <div class="hist-card__meta-list">
        <div class="hist-card__meta" title="${esc(h.filename || '文件未记录')}">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/></svg>
          <span>${esc(h.filename || '文件未记录')}</span>
          ${isSurvey && sameGroupCount > 1 && !historyState.filters.groupKey
            ? `<button class="hist-small-btn hist-card__same-group" type="button" data-hist-filter-group="${esc(h.source_group_key)}">同问卷 ${sameGroupCount} 份</button>`
            : ''}
        </div>
        <div class="hist-card__meta">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 3v18h18"/><path d="M7 15l4-4 3 3 5-7"/></svg>
          <span>${esc(quantity)}</span>
        </div>
        <div class="hist-card__meta">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>
          <span>${esc(formatTime(h.created_at))}${durationText ? ` · ${esc(durationText)}` : ''}</span>
        </div>
      </div>
      <div class="hist-card__foot">
        <span class="hist-card__qa hist-card__qa--${esc(qa.key)}">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"/></svg>
          ${esc(qa.label)}
        </span>
        ${action}
      </div>
    </div>`;
}

function historySourceMeta(mode) {
  if (mode === 'interview') return { key: 'interview', label: '访谈报告' };
  if (mode === 'comment') return { key: 'comment', label: '评论分析' };
  if (mode === 'crosstab') return { key: 'survey', label: '问卷分析' };
  return { key: 'survey', label: '问卷分析' };
}

function historyQaMeta(h) {
  if (h.mode === 'interview') return { key: 'disabled', label: '证据型报告' };
  if (h.mode === 'comment') return { key: 'disabled', label: '无追问功能' };
  if (Array.isArray(h.qa_versions)) {
    if (!h.qa_versions.length) return { key: 'pending', label: '未追问' };
    const versions = [...h.qa_versions].sort((a, b) => a - b).map(version =>
      h.version_cards?.some(v => v.kind === 'manual' && v.version === version) ? '手工版' : `V${version}`);
    const label = historyVersionCount(h) > 1 ? `已追问（${versions.join('、')}）` : '已追问';
    return { key: 'done', label };
  }
  if (Number(h.qa_count || 0) > 0 || h.has_qa) return { key: 'done', label: '已追问' };
  return { key: 'pending', label: '未追问' };
}

function historyQuantityText(h) {
  if (h.mode === 'interview') {
    const players = Number(h.interview_player_count || 0);
    const modules = Number(h.interview_module_count || 0);
    if (players && modules) return `${players} 位玩家 · ${modules} 个模块`;
    if (modules) return `${modules} 个模块`;
    return `${Number(h.interview_sheet_count || 0)} 个 Sheet`;
  }
  if (h.mode === 'comment') {
    return `有效 ${h.comment_valid_count || 0} 条`;
  }
  const rowCount = Number(h.row_count || h.total_rows || 0);
  return rowCount > 0 ? `有效样本 ${rowCount} 份` : '有效样本未记录';
}

function formatTime(iso) {
  return formatBeijingTime(iso, { seconds: false, fallback: iso || '' });
}

function setHistoryVersionExpansion(id, focusId = id) {
  historyState.openVersionCardId = id;
  renderHistoryPanel();
  if (focusId) {
    [...$('history-body').querySelectorAll('[data-hist-toggle-versions]')]
      .find(button => button.dataset.histToggleVersions === focusId)?.focus({ preventScroll: true });
  }
}

historyNarrowLayout.addEventListener('change', () => {
  if (historyState.openVersionCardId && $('history-drawer').classList.contains('drawer--open')) {
    renderHistoryPanel();
  }
});

document.addEventListener('keydown', e => {
  if (e.key !== 'Escape' || e.defaultPrevented || !historyState.openVersionCardId) return;
  if (!$('history-drawer').classList.contains('drawer--open')) return;
  if (e.target.closest?.('.hist-card-title-edit') || document.querySelector('.workflow-dialog[open]')) return;
  e.preventDefault();
  e.stopPropagation();
  setHistoryVersionExpansion(null, historyState.openVersionCardId);
}, true);

$('history-body').addEventListener('change', e => {
  if (e.target.matches('[data-hist-filter-from]')) historyState.filters.from = e.target.value;
  else if (e.target.matches('[data-hist-filter-to]')) historyState.filters.to = e.target.value;
  else return;
  renderHistoryPanel();
});

$('history-body').addEventListener('click', async e => {
  const button = e.target.closest('button');
  if (button?.matches('[data-hist-close-versions]')) {
    e.stopPropagation();
    setHistoryVersionExpansion(null, historyState.openVersionCardId);
    return;
  }
  if (button?.matches('[data-hist-open-version]')) {
    e.stopPropagation();
    await openHistoryEntry(button.dataset.histEntryId, button.dataset.histOpenVersion);
    return;
  }
  if (e.target.closest('.hist-ver-panel')) {
    e.stopPropagation();
    return;
  }
  if (button?.matches('[data-hist-toggle-versions]')) {
    e.stopPropagation();
    const id = button.dataset.histToggleVersions;
    setHistoryVersionExpansion(historyState.openVersionCardId === id ? null : id, id);
    return;
  }
  if (button?.matches('[data-hist-toggle-group]')) {
    e.stopPropagation();
    const key = button.dataset.histToggleGroup;
    const { collapsedGroups } = historyState;
    if (collapsedGroups.has(key)) {
      collapsedGroups.delete(key);
    } else {
      collapsedGroups.add(key);
      if (button.closest('.hist-group').querySelector('.hist-card--expanded-source')) {
        historyState.openVersionCardId = null;
      }
    }
    renderHistoryPanel();
    [...$('history-body').querySelectorAll('[data-hist-toggle-group]')]
      .find(toggle => toggle.dataset.histToggleGroup === key)?.focus({ preventScroll: true });
    return;
  }
  if (button?.matches('[data-hist-filter-type], [data-hist-filter-report-mode], [data-hist-view], [data-hist-filter-group], [data-hist-clear-group], [data-hist-filter-clear]')) {
    e.stopPropagation();
    const { histFilterType, histFilterReportMode, histView, histFilterGroup } = button.dataset;
    const { filters } = historyState;
    if (histFilterType) {
      filters.type = histFilterType;
      if (!['all', 'survey'].includes(histFilterType)) {
        filters.reportMode = 'all';
        filters.groupKey = '';
      }
    } else if (histFilterReportMode) {
      filters.reportMode = histFilterReportMode;
    } else if (histView) {
      historyState.view = histView;
    } else if (button.matches('[data-hist-filter-clear]')) {
      historyState.filters = { ...HISTORY_DEFAULT_FILTERS };
      historyState.view = 'flat';
      historyState.collapsedGroups.clear();
    } else {
      filters.groupKey = histFilterGroup || '';
    }
    historyState.openVersionCardId = null;
    renderHistoryPanel();
    return;
  }
  const editBtn = e.target.closest('[data-hist-edit]');
  if (editBtn) {
    e.stopPropagation();
    startHistoryTitleEdit(editBtn.closest('[data-hist-id]'));
    return;
  }
  if (e.target.closest('.hist-card-title-edit, .hist-card-title-action')) return;
  const card = e.target.closest('[data-hist-id]');
  if (!card) return;
  const id = card.dataset.histId;
  await openHistoryEntry(id);
});

async function openHistoryEntry(id, version = null, { when = null, quiet = false } = {}) {
  if (state.reportEdit && (when || !discardReportEdit())) return false;
  if (state.qaLoading || state.reportVersionLoading) {
    showToast('当前操作完成后才能切换历史报告', 'info');
    return;
  }
  const requestId = ++historyEntryLoadSerial;
  if (!when) state.historyLoading = true;
  updateReportVersionUi();
  applyQAAvailability();
  try {
    const url = `/api/history/${encodeURIComponent(id)}`;
    const resp = await fetch(version == null ? url : `${url}?version=${encodeURIComponent(version)}`);
    const entry = await resp.json();
    if (requestId !== historyEntryLoadSerial || (when && !when())) return;
    if (!resp.ok) throw new Error(entry.detail || '加载失败');
    if (state.qaLoading || state.reportVersionLoading) {
      showToast('当前操作完成后才能切换历史报告', 'info');
      return;
    }
    if (state.sessionReport.running && ['interview', 'comment', 'annotate'].includes(entry.mode)) {
      showToast('新报告生成期间可查看问卷历史报告；其他类型请在生成完成后打开', 'info');
      return;
    }
    state.historyLoading = false;
    updateReportVersionUi();
    applyQAAvailability();

    if (entry.mode === 'interview') {
      window.ReportJobs?.detach();
      closeDrawer('history-drawer');
      ivLoadHistoryEntry(entry);
      return;
    }

    if (entry.mode === 'comment') {
      switchMode('comment');
      cmState.sessionId = id;
      cmState.historyId = id;
      cmState.result = entry.comment_result || {
        report_md: entry.report_md,
        title: entry.title,
        post_title: entry.comment_post_title || '',
        themes: [],
        other_themes: [],
        sentiment_overall: {},
        sample_meta: entry.comment_sample_meta || {},
      };
      cmState.result.title = cmState.result.title || entry.title;
      cmState.result.post_title = cmState.result.post_title || entry.comment_post_title || '';
      cmState.preprocess = entry.comment_sample_meta || null;
      closeDrawer('history-drawer');
      cmRenderResult(cmState.result);
      cmGoStep(3);
      showToast('已载入评论历史报告', 'success');
      return;
    }

    if (currentMode !== 'survey') {
      await switchMode('survey');
      if (currentMode !== 'survey' || requestId !== historyEntryLoadSerial || (when && !when())) return;
    }
    window.ReportJobs?.detach();
    saveActiveReportUi();
    state.viewMode = 'history';
    state.historyId = id;
    state.historyReport.id = id;
    state.historyReport.canEdit = entry.can_edit !== false;
    state.historyReport.reportNo = entry.report_no || '';
    state.historyReport.reportMd = entry.report_md;
    state.historyReport.title = entry.title || reportTitleFromMarkdown(entry.report_md);
    state.historyReport.comparisonValidation = entry.comparison_validation || {};
    state.historyReport.createdAt = entry.created_at || '';
    state.historyReport.mode = entry.mode || 'survey';
    state.historyReport.reportDurationSeconds = entry.report_duration_seconds;
    state.historyReport.reportCompletedAt = entry.report_completed_at || '';
    state.historyReport.analystConvId = entry.analyst_conv_id || null;
    state.historyReport.planData = entry.plan || null;
    syncReportVersionMeta(state.historyReport, {
      partial_rerun: entry.partial_rerun,
      report_charts: entry.report_charts || null,
      report_audit: entry.report_audit || null,
      input_snapshot: entry.input_snapshot || null,
      report_mode: entry.report_mode,
      report_status: entry.report_status,
      versions: entry.report_versions || [],
      active_version: entry.active_report_version || entry.active_version || entry.version,
      version: entry.version || entry.active_report_version,
      selected_version: entry.selected_version || entry.version || entry.active_report_version,
      max_versions: entry.max_versions,
      can_generate_version: entry.can_generate_version,
      report_duration_seconds: entry.report_duration_seconds,
      report_completed_at: entry.report_completed_at,
      report_llm_usage: entry.report_llm_usage,
      report_style: entry.report_style,
    });
    state.historyReport.qaMessages = normalizeQAMessages(entry.qa_messages);
    state.historyReport.qaHtml = '';
    state.historyReport.feishuLinkHtml = '';

    closeDrawer('history-drawer');
    renderReportWorkspace(entry.report_md, { preserveQa: true });
    if (!quiet) showToast('已载入历史报告', 'success');
    return true;
  } catch (err) {
    if (requestId === historyEntryLoadSerial) {
      showToast(`载入失败：${err.message}`, 'error');
    }
  } finally {
    if (requestId === historyEntryLoadSerial) {
      state.historyLoading = false;
      updateReportVersionUi();
      applyQAAvailability();
    }
  }
}

function startHistoryTitleEdit(card) {
  if (state.reportEdit && !discardReportEdit()) return;
  if (state.qaLoading || state.reportVersionLoading || state.historyLoading || state.sessionReport.running) {
    showToast('当前操作完成后才能修改报告名称', 'info');
    return;
  }
  if (!card || card.querySelector('.hist-card-title-edit')) return;
  const titleEl = card.querySelector('[data-hist-title]');
  const editBtn = card.querySelector('[data-hist-edit]');
  const oldTitle = titleEl?.textContent.trim() || '';
  const historyId = card.dataset.histId;
  if (!titleEl || !historyId) return;

  const input = document.createElement('input');
  input.className = 'hist-card-title-edit';
  input.value = oldTitle;
  input.setAttribute('aria-label', '报告名称');

  const saveBtn = document.createElement('button');
  saveBtn.className = 'hist-card-title-action';
  saveBtn.type = 'button';
  saveBtn.textContent = '保存';

  const cancelBtn = document.createElement('button');
  cancelBtn.className = 'hist-card-title-action hist-card-title-action--ghost';
  cancelBtn.type = 'button';
  cancelBtn.textContent = '取消';

  const row = titleEl.closest('.hist-card__title-row');
  const finish = () => {
    input.remove();
    saveBtn.remove();
    cancelBtn.remove();
    titleEl.style.display = '';
    if (editBtn) editBtn.style.display = '';
  };
  const save = async () => {
    const nextTitle = input.value.trim();
    if (!nextTitle) { showToast('报告名称不能为空', 'error'); return; }
    saveBtn.disabled = true;
    try {
      const data = await updateReportTitle(historyId, nextTitle);
      titleEl.textContent = data.title;
      finish();
      const summary = historyState.all.find(item => String(item.id) === historyId);
      if (summary) summary.title = data.title;
      if (historyState.openVersionCardId === historyId) renderHistoryPanel();
      applyRenamedReport(data);
      updateReportContextSwitch();
      showToast('报告名称已更新', 'success');
    } catch (err) {
      saveBtn.disabled = false;
      showToast(`改名失败：${err.message}`, 'error');
    }
  };

  titleEl.style.display = 'none';
  if (editBtn) editBtn.style.display = 'none';
  row.prepend(input);
  row.append(saveBtn, cancelBtn);
  input.focus();
  input.select();
  saveBtn.addEventListener('click', save);
  cancelBtn.addEventListener('click', finish);
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); save(); }
    if (e.key === 'Escape') { e.preventDefault(); finish(); }
  });
}
