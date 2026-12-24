/* Detached report jobs share Step 4 with the existing foreground audit flow. */
window.ReportJobs = (() => {
  const endpoint = '/api/report-jobs';
  const runningPollMs = 4000;
  const idlePollMs = 30000;
  const watchKey = 'watchingJobId';
  const maxConcurrentJobs = 2;
  const notifiedKey = 'survey-report-job-notifications';
  const visitedKey = 'survey-report-job-visited';
  const trackedRunningKey = 'survey-report-job-tracked-running';
  const jobs = new Map();
  const managing = new Set();
  const opening = new Set();
  const failures = {failed: '生成失败', interrupted: '服务中断', cancelled: '已停止'};
  let watched = null;
  let stream = null;
  let watchingRequest = 0;
  let enabled = false;
  let restored = false;
  let pollTimer = null;
  let listRequest = null;
  let listRequestChanges = 0;
  let changes = 0;
  let startingReport = false;
  let progressView = null;
  let cachedPreview = null;

  function readSession(key) {
    try { return sessionStorage.getItem(key); } catch { return null; }
  }

  function writeSession(key, value) {
    try {
      if (value === null) sessionStorage.removeItem(key);
      else sessionStorage.setItem(key, value);
    } catch { /* Storage can be unavailable in some browser contexts. */ }
  }

  function readJobIds(key) {
    try {
      const items = JSON.parse(localStorage.getItem(key) || '[]');
      return Array.isArray(items) ? items : [];
    } catch { return []; }
  }

  const notified = new Set(readJobIds(notifiedKey));
  const visited = new Set(readJobIds(visitedKey));
  const trackedRunning = new Set(readJobIds(trackedRunningKey));

  function rememberJob(key, ids, jobId) {
    ids.add(jobId);
    try { localStorage.setItem(key, JSON.stringify([...new Set([...readJobIds(key), ...ids])])); }
    catch { /* Keep the state in this tab if storage is unavailable. */ }
  }

  async function api(path = '', method = 'GET', body) {
    const response = await fetch(endpoint + path, {
      method, cache: 'no-store',
      ...(body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {}),
    });
    if (response.status === 204) return null;
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = data.detail;
      throw new Error(typeof detail === 'string' ? detail : detail?.message || '后台任务请求失败，请重试');
    }
    return data;
  }

  const kindLabel = job => job.type === 'partial_rerun'
    ? '局部重做 · 基于 V' + job.base_version
    : reportModeLabel(job.report_mode);
  const duration = job => formatReportDuration(job.finished_at
    ? job.elapsed_seconds : Math.max(0, Math.floor(Date.now() / 1000 - job.started_at))) || '0 秒';

  function checkpointHint(job) {
    if (job.can_resume) return '已保存至「' + job.checkpoint_label + '」，继续时会检查并复用已完成产物。';
    if (job.can_continue) return '继续生成将从头执行本轮任务。';
    return '可从原分析或历史报告发起生成。';
  }

  function clockMarkup(job) {
    return '<span data-report-job-clock="' + esc(job.job_id) + '">' + esc(duration(job)) + '</span>';
  }

  function setMarkup(node, markup) {
    if (!node || node.reportJobsMarkup === markup) return;
    const action = node.contains(document.activeElement) ? document.activeElement : null;
    node.reportJobsMarkup = markup;
    node.innerHTML = markup;
    if (action?.dataset.jobAction) {
      [...node.querySelectorAll('[data-job-action]')].find(button =>
        button.dataset.jobAction === action.dataset.jobAction
        && button.dataset.jobId === action.dataset.jobId)?.focus({preventScroll: true});
    }
  }

  function renderGlobal() {
    const summaries = [...jobs.values()];
    const runningCount = summaries.filter(job => job.status === 'running').length;
    const visible = summaries.filter(job => job.status === 'running'
      || (job.status === 'completed' && trackedRunning.has(job.job_id) && !visited.has(job.job_id)));
    const unreadCompletedCount = visible.length - runningCount;
    const bar = $('report-jobs-bar');
    const archiveOnly = !visible.length && summaries.some(job => failures[job.status]);
    bar.hidden = !visible.length && !archiveOnly;
    bar.classList.toggle('report-jobs-bar--archive', archiveOnly);
    bar.classList.toggle('report-jobs-bar--completed', !runningCount && unreadCompletedCount > 0);
    $('report-jobs-badge').hidden = !runningCount;
    $('report-jobs-count').textContent = runningCount
      ? '后台生成中 (' + runningCount + '/' + maxConcurrentJobs + ')'
      : '后台已完成 (' + unreadCompletedCount + ')';
    $('report-jobs-badge').textContent = runningCount + ' 运行中';
    setMarkup($('report-jobs-tabs'), visible.map(job => {
      if (job.status === 'completed') {
        return '<button type="button" class="report-jobs-tab report-jobs-tab--completed" data-job-action="open" data-job-id="'
          + esc(job.job_id) + '"><span aria-hidden="true">✓</span><strong title="' + esc(job.title) + '">'
          + esc(job.title) + '</strong><span>' + esc(kindLabel(job)) + '</span><span>已完成 · 去查看</span></button>';
      }
      const viewing = watched?.job_id === job.job_id;
      return '<button type="button" class="report-jobs-tab" data-job-action="watch" data-job-id="' + esc(job.job_id)
        + '" aria-pressed="' + viewing + '"><strong title="' + esc(job.title) + '">' + esc(job.title)
        + '</strong><span>' + esc(kindLabel(job)) + '</span><span>' + esc(job.progress ? job.progress + '%' : job.phase_title)
        + '</span>' + clockMarkup(job)
        + (viewing ? '<span class="report-jobs-current">当前查看</span>' : '') + '</button>';
    }).join(''));
    renderHistory();
  }

  function renderHistory() {
    const container = $('history-report-jobs');
    if (!container) return;
    const visible = [...jobs.values()].filter(job => job.status !== 'completed');
    const count = visible.filter(job => job.status === 'running').length;
    const action = (name, label, job, disabled = false, style = 'ghost', hint = '') =>
      '<button type="button" class="btn btn--' + style + '" data-job-action="' + name + '" data-job-id="'
        + esc(job.job_id) + '"' + (disabled || managing.has(job.job_id) ? ' disabled' : '')
        + (hint ? ' title="' + esc(hint) + '"' : '') + '>' + label + '</button>';
    setMarkup(container, visible.length ? '<section class="history-report-jobs"><h3>后台生成中（' + count
      + ' / ' + maxConcurrentJobs + '）</h3>' + visible.map(job => {
        const running = job.status === 'running';
        const status = running ? '后台生成中' : failures[job.status];
        return '<article class="report-job-card" data-status="' + job.status + '"><div class="report-job-card__top">'
          + '<span class="report-job-card__status">' + esc(status) + '</span><span>' + esc(kindLabel(job))
          + '</span><span>已耗时 ' + clockMarkup(job) + '</span></div>'
          + '<strong>' + esc(job.title) + '</strong><p>' + esc(running ? job.phase_meta || job.phase_title : job.error || status) + '</p>'
          + (running ? '' : '<p>' + esc(checkpointHint(job)) + '</p>')
          + (running ? '<progress max="100" value="' + job.progress + '" aria-label="生成进度"></progress>' : '')
          + '<div class="report-job-card__actions">' + (running
            ? action('watch', '查看实时进度', job) + action('cancel', job.cancel_requested ? '正在停止…' : '停止生成', job, job.cancel_requested)
            : action('retry', '继续生成', job, !job.can_continue, 'primary')
              + action('restart', '重新开始', job, !job.can_restart, 'ghost',
                job.can_restart ? '' : '当前任务没有可编辑的原问卷')
              + action('remove', '放弃生成', job, false, 'danger')) + '</div></article>';
      }).join('') + '</section>' : '');
  }

  function removeNotification(jobId) {
    [...$('report-jobs-notifications').children].find(card => card.dataset.jobId === jobId)?.remove();
  }

  async function openResult(job, when) {
    const version = job.result_version;
    // 只有本次分析的整份报告可从会话读取。局部重做的新版本只写入归档。
    if (job.type === 'report' && job.session_id && job.session_id === state.sessionId
        && Number.isInteger(version) && version > 0) {
      if (reportInteractionBusy()) {
        if (!when) showToast('当前报告操作尚未完成，请稍候再切换', 'info');
        return false;
      }
      const opened = await loadSessionReportVersion(version, {job, when});
      if (opened !== null) return opened;
    }
    // 会话过期或尚未同步时，仍可查看任务实际归档的版本。
    return openHistoryEntry(job.result_history_id, job.result_version, {when, quiet: true});
  }

  async function openCompleted(job, when = null) {
    const id = job.job_id;
    if (visited.has(id) || opening.has(id)) return false;
    opening.add(id);
    try {
      if (!await openResult(job, when)) return false;
      rememberJob(visitedKey, visited, id);
      removeNotification(id);
      renderGlobal();
      return true;
    } finally {
      opening.delete(id);
    }
  }

  function notify(job) {
    const card = document.createElement('section');
    card.className = 'report-job-notification';
    card.dataset.jobId = job.job_id;
    card.innerHTML = '<strong>报告已完成</strong><p>'
      + esc([job.result_report_no, job.title, duration(job)].filter(Boolean).join(' · '))
      + '</p><div class="report-job-card__actions"><button type="button" class="btn btn--primary">立即查看报告</button>'
      + '<button type="button" class="btn btn--ghost">稍后在历史看</button></div>';
    const [open, dismiss] = card.querySelectorAll('button');
    open.addEventListener('click', async () => {
      open.disabled = true;
      if (!await openCompleted(job)) open.disabled = false;
    });
    dismiss.addEventListener('click', () => card.remove());
    $('report-jobs-notifications').prepend(card);
  }

  async function complete(job) {
    const id = job.job_id;
    if (!trackedRunning.has(id) || visited.has(id) || notified.has(id) || opening.has(id)) return;
    if (job.result_history_id) refreshHistoryEntryAfterGeneration(job.result_history_id).catch(() => {});
    const request = watchingRequest;
    const stillWatching = () => request === watchingRequest && watched?.job_id === id
      && currentMode === 'survey' && state.viewStep === 4 && !state.historyLoading
      && !document.querySelector('.drawer--open, dialog[open], .modal-shell:not([hidden])');
    if (stillWatching() && await openCompleted(job, stillWatching)) return;
    if (!enabled || visited.has(id) || notified.has(id) || readJobIds(notifiedKey).includes(id)) return;
    rememberJob(notifiedKey, notified, id);
    notify(job);
  }

  function backgroundTrack(job) {
    let keys;
    let phase;
    if (job.type === 'partial_rerun') {
      keys = ['partialValidate', 'themes', 'synthesis', 'partialWriter', 'partialSave'];
      phase = keys[job.phase_index - 1];
    } else if (job.report_mode === 'quick') {
      keys = ['stats', 'quickWriter', 'comparison'];
      phase = !job.phase || job.phase === 'stats' ? 'stats'
        : ['comparison', 'finalize'].includes(job.phase) ? 'comparison' : 'quickWriter';
    } else if (job.checkpoint_phases?.includes('themes')
      || ['themes', 'synthesis'].some(key => job.phase_details?.[key]
        ? job.phase_details[key].status !== 'skipped' : job.phase === key)) {
      keys = ['stats', ...REPORT_PHASE_ORDER];
      phase = job.phase;
    } else {
      keys = ['stats', 'shortWriter'];
      phase = !job.phase || job.phase === 'stats' ? 'stats' : 'shortWriter';
    }
    let index = Math.max(0, keys.indexOf(phase));
    if (failures[job.status]) {
      const saved = keys.indexOf(job.checkpoint_phase);
      if (saved >= index && keys[saved + 1]) index = saved + 1;
    }
    return {keys, index};
  }

  function renderWatched() {
    if (!watched || state.viewStep !== 4 || currentMode !== 'survey') return;
    const job = watched;
    const progress = _createReportTaskProgress({mode: job.report_mode, sampleCount: 0, statsPending: false});
    Object.values(job.phase_details || {}).forEach(event => _applyAnalysisProgress(progress, event));
    Object.assign(progress, {
      backgroundJob: job, backgroundTrack: backgroundTrack(job),
      startedAt: job.started_at * 1000, endedAt: job.finished_at ? job.finished_at * 1000 : null,
      completed: job.status === 'completed', stopRequested: job.cancel_requested,
      hasPreview: Boolean(job.preview_md?.trim()), canRetry: job.can_continue,
      canRestart: job.can_restart, actionBusy: managing.has(job.job_id),
      checkpointPhases: job.checkpoint_phases || [], checkpointLabel: job.checkpoint_label,
      checkpointHint: checkpointHint(job),
    });
    const report = {
      generationProgress: progress, stream: watched.preview_md || '',
      running: job.status === 'running', reportLlmUsage: normalizeReportLlmUsage(job.llm_usage),
      error: failures[job.status] ? job.error || failures[job.status] : '',
    };
    progressView = report;
    $('report-generation-title').textContent = job.title + ' · ' + kindLabel(job);
    $('report-generation-description').textContent = job.status === 'running'
      ? '后台持续运行中：可切换去做质量标注、查看历史记录、新建其他问卷，或刷新/关闭页面，完成后将自动归档。'
      : job.status === 'completed' ? '报告已归档，可在历史记录中查看。' : '已生成的预览保留在下方。';
    renderReportGeneration(progress, report);
    if (cachedPreview?.stream !== report.stream || cachedPreview?.error !== report.error
        || cachedPreview?.running !== report.running) {
      _renderReportGenerationPreview(report);
      cachedPreview = report;
    }
  }

  function closeStream() {
    stream?.close();
    stream = null;
  }

  function detach() {
    watchingRequest++;
    closeStream();
    if (!watched) return;
    watched = null;
    progressView = null;
    cachedPreview = null;
    writeSession(watchKey, null);
    $('btn-report-job-new-analysis').hidden = true;
    renderGlobal();
  }

  function showCurrent() {
    if (!watched) return;
    clearTransientSelection();
    state.viewStep = 4;
    panels.forEach((panel, index) => {
      panel.classList.toggle('panel--hidden', index !== 3);
      panel.classList.remove('panel--readonly');
    });
    renderStepBars();
    $('step-bar-4')?.querySelector('[data-survey-step="4"]')?.removeAttribute('disabled');
    document.querySelector('.main').scrollTo({top: 0, behavior: 'auto'});
    renderWatched();
  }

  function acceptSummary(job) {
    const prior = jobs.get(job.job_id);
    if (prior && job.revision < prior.revision) return;
    jobs.set(job.job_id, job);
    if (job.status === 'running' && !trackedRunning.has(job.job_id)) {
      rememberJob(trackedRunningKey, trackedRunning, job.job_id);
    }
  }

  function acceptDetail({preview_md, llm_usage, phase_details, ...summary}) {
    acceptSummary(summary);
  }

  function consume(id) {
    closeStream();
    const connection = new EventSource(endpoint + '/' + encodeURIComponent(id) + '/events');
    stream = connection;
    connection.onmessage = event => {
      if (stream !== connection || watched?.job_id !== id) return;
      let data;
      try { data = JSON.parse(event.data); } catch { return; }
      if (!data.job || data.job.revision < watched.revision) return;
      if (data.type === 'job_snapshot') {
        watched = data.job;
      } else if (data.type === 'job_update' && data.job.revision > watched.revision) {
        const {preview_delta, phase_detail, ...update} = data.job;
        watched = {...watched, ...update};
        if (phase_detail) watched.phase_details = {...watched.phase_details, ...phase_detail};
        if (preview_delta) watched.preview_md = (watched.preview_md || '') + preview_delta;
      }
      acceptDetail(watched);
      renderWatched();
      renderGlobal();
      if (watched.status !== 'running') {
        closeStream();
        if (!hasRunningJob()) schedulePoll();
        if (watched.status === 'completed') complete(watched);
      }
    };
  }

  async function watch(id, { resumeSession = false } = {}) {
    if (reportInteractionBusy()) {
      showToast('当前报告操作尚未完成，请稍候再切换', 'info');
      return;
    }
    const lookup = ++watchingRequest;
    const priorMode = currentMode;
    const priorStep = state.viewStep;
    try {
      const detail = await api('/' + encodeURIComponent(id));
      if (lookup !== watchingRequest || priorMode !== currentMode || priorStep !== state.viewStep) return;
      if (currentMode !== 'survey') {
        await switchMode('survey');
        if (currentMode !== 'survey') return;
      }
      closeDrawer('history-drawer');
      if (resumeSession) {
        state.viewMode = 'session';
        state.historyId = null;
      }
      watched = detail;
      acceptDetail(detail);
      cachedPreview = null;
      $('report-generation-details').open = false;
      writeSession(watchKey, id);
      showCurrent();
      renderGlobal();
      if (detail.status === 'running') consume(id);
      else if (detail.status === 'completed') complete(detail);
    } catch (error) {
      showToast(error.message, 'error');
    }
  }

  function currentSessionJob() {
    if (!state.sessionId) return null;
    let latest = null;
    for (const job of jobs.values()) {
      if (job.type === 'report' && job.session_id === state.sessionId
          && ['running', 'completed'].includes(job.status)
          && (!latest || job.started_at > latest.started_at)) latest = job;
    }
    return latest;
  }

  function hasRunningJob() {
    return [...jobs.values()].some(job => job.status === 'running');
  }

  function clearPollTimer() {
    window.clearTimeout(pollTimer);
    pollTimer = null;
  }

  function schedulePoll() {
    clearPollTimer();
    if (!enabled || document.hidden || listRequest) return;
    pollTimer = window.setTimeout(refresh, hasRunningJob() ? runningPollMs : idlePollMs);
  }

  async function refresh() {
    if (!enabled) return;
    clearPollTimer();
    if (listRequest) {
      if (listRequestChanges === changes) return listRequest;
      // A task operation made the in-flight list stale. Fetch again once it settles.
      await listRequest;
      return refresh();
    }
    const started = changes;
    listRequestChanges = started;
    listRequest = (async () => {
      try {
        const list = await api();
        if (!enabled || started !== changes) return;
        const ids = new Set(list.map(job => job.job_id));
        for (const id of jobs.keys()) if (!ids.has(id)) jobs.delete(id);
        list.forEach(acceptSummary);
        renderGlobal();
        if (!restored) {
          restored = true;
          const resumeId = readSession(watchKey);
          if (jobs.has(resumeId) && currentMode === 'survey' && state.viewStep === 1
              && jobs.get(resumeId).status !== 'completed') {
            await watch(resumeId);
          } else if (!watched) writeSession(watchKey, null);
        }
        for (const job of jobs.values()) {
          if (watched?.job_id === job.job_id && watched.status === 'running' && job.status !== 'running') {
            // Recover a terminal state after a network drop even if the SSE never reconnects.
            const detail = await api('/' + encodeURIComponent(job.job_id)).catch(() => null);
            if (detail && watched?.job_id === job.job_id) {
              watched = detail;
              closeStream();
              renderWatched();
            }
          }
          if (job.status === 'completed') complete(job);
        }
      } catch { /* The next poll retries transient failures. */ }
    })().finally(() => {
      listRequest = null;
      schedulePoll();
    });
    return listRequest;
  }

  async function start(path, body) {
    try {
      const job = await api(path, 'POST', body);
      changes++;
      acceptSummary(job);
      renderGlobal();
      return job;
    } finally {
      void refresh();
    }
  }

  async function startReport(options) {
    if (startingReport) return false;
    const sessionId = options.regenerate && options.historyId ? options.historyId : state.sessionId;
    if (!sessionId) {
      showToast('当前分析任务已失效，请重新上传文件', 'error');
      return false;
    }
    const origin = [currentMode, state.viewStep, state.sessionId, state.viewMode, state.historyId];
    const request = {
      session_id: sessionId,
      generation_kind: options.regenerate ? 'regenerate' : 'initial',
      base_version: toFiniteVersion(options.baseVersion) || null,
      instruction: String(options.instruction ?? ''),
      resume: options.resume === true,
      ...(options.regenerate && options.historyId ? {history_id: options.historyId} : {}),
    };
    startingReport = true;
    try {
      const job = await start('/start', request);
      if ([currentMode, state.viewStep, state.sessionId, state.viewMode, state.historyId]
          .every((value, index) => value === origin[index])) await watch(job.job_id);
      return true;
    } catch (error) {
      showToast(error.message, 'error', 7000);
      return false;
    } finally {
      startingReport = false;
    }
  }

  async function manage(action, id) {
    if (!id || managing.has(id)) return;
    const changesAttempt = ['retry', 'restart', 'remove'].includes(action);
    const location = () => [currentMode, state.viewStep, state.sessionId, state.historyId, watched?.job_id];
    let origin = location();
    const stillHere = () => location().every((value, index) => value === origin[index]);
    if (changesAttempt) {
      if (reportInteractionBusy() || surveyEntryBusy()) {
        showToast('当前操作尚未完成，请稍候', 'info');
        return;
      }
      managing.add(id);
      renderGlobal();
      renderWatched();
    }
    try {
      if (action === 'restart' && currentMode !== 'survey') {
        await switchMode('survey');
        if (currentMode !== 'survey') return;
        origin = location();
      }
      if (action === 'watch') {
        await watch(id);
      } else if (action === 'open') {
        const job = jobs.get(id);
        if (job?.status === 'completed') await openCompleted(job);
      } else if (action === 'cancel') {
        const job = await api('/' + encodeURIComponent(id) + '/cancel', 'POST');
        changes++;
        acceptSummary(job);
        if (watched?.job_id === id) {
          // Keep the SSE revision so preceding preview deltas can still be applied.
          watched.cancel_requested = job.cancel_requested || job.status !== 'running';
          renderWatched();
        }
        renderGlobal();
      } else if (action === 'retry') {
        const job = await start('/' + encodeURIComponent(id) + '/retry', {resume: true});
        if (stillHere()) await watch(job.job_id);
      } else if (action === 'restart' || action === 'remove') {
        const path = '/' + encodeURIComponent(id);
        const context = action === 'restart' ? await api(path + '/restart', 'POST') : await api(path, 'DELETE');
        changes++;
        jobs.delete(id);
        const shouldNavigate = stillHere();
        const wasWatching = watched?.job_id === id;
        if (wasWatching) detach();
        if (!shouldNavigate) return;
        if (context) {
          closeDrawer('history-drawer');
          restoreSurveyDataConfirmation(context);
        } else if (wasWatching) {
          closeDrawer('history-drawer');
          resetSurveyAnalysis();
        }
      }
    } catch (error) {
      showToast(error.message, 'error');
    } finally {
      if (changesAttempt) {
        managing.delete(id);
        renderGlobal();
        renderWatched();
      }
      if (action !== 'retry') void refresh();
    }
  }

  function syncAccess() {
    const allowed = PlatformPermissions.allowed('survey');
    if (!allowed) {
      enabled = false;
      clearPollTimer();
      changes++;
      detach();
      jobs.clear();
      $('report-jobs-notifications').replaceChildren();
      renderGlobal();
      restored = false;
      return;
    }
    enabled = true;
    refresh();
  }

  $('btn-report-jobs-history').addEventListener('click', openHistoryDrawer);
  $('btn-report-job-new-analysis').addEventListener('click', () => {
    if (surveyEntryBusy()) {
      showToast('当前上传或分析设置正在处理，请稍候', 'info');
      return;
    }
    resetSurveyAnalysis();
  });
  for (const container of [$('report-jobs-tabs'), $('history-body')]) {
    container.addEventListener('click', event => {
      const button = event.target.closest('[data-job-action]');
      if (button) manage(button.dataset.jobAction, button.dataset.jobId);
    });
  }
  document.addEventListener('survey-step-rendered', () => {
    if (state.viewStep !== 4) detach();
  });
  window.addEventListener('storage', event => {
    if (event.key === notifiedKey) {
      readJobIds(notifiedKey).forEach(id => notified.add(id));
    } else if (event.key === visitedKey) {
      readJobIds(visitedKey).forEach(id => {
        if (!visited.has(id)) removeNotification(id);
        visited.add(id);
      });
      renderGlobal();
    } else if (event.key === trackedRunningKey) {
      readJobIds(trackedRunningKey).forEach(id => trackedRunning.add(id));
    }
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) clearPollTimer();
    else void refresh();
  });
  window.setInterval(() => {
    document.querySelectorAll('[data-report-job-clock]').forEach(node => {
      const job = jobs.get(node.dataset.reportJobClock);
      if (job) node.textContent = duration(job);
    });
    if (progressView && watched?.status === 'running') {
      _renderReportGenerationClock(progressView.generationProgress, progressView.error);
    }
  }, 1000);

  return {
    startReport, startPartial: body => start('/partial-rerun', body),
    watch: async (id, options) => {
      try { await watch(id, options); } finally { void refresh(); }
    },
    currentSessionJob, watching: () => Boolean(watched), detach, showCurrent,
    renderHistory, refresh, syncAccess,
    actOnWatched: action => manage(action, watched?.job_id),
    cancelWatched: () => manage('cancel', watched?.job_id),
  };
})();
