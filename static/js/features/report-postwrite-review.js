/* Presentation of existing audit results only. No model requests or new verdicts. */
(function (host) {
  'use strict';
  const labels = {high: '高风险', medium: '中风险', low: '低风险', uncertain: '待确认'};
  const rank = {high: 0, medium: 1, uncertain: 2, low: 3, not_evaluated: 4};
  const inlineText = value => String(value || '').replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/[*_\x60~]/g, '').trim();
  const normalized = value => inlineText(value).replace(/\s+/g, ' ').trim();
  function plain(value) {
    return String(value || '')
      .replace(/\breported_count:/g, '报告人数：').replace(/\breported_denominator:/g, '统计分母：')
      .replace(/\bscope_unresolved\b/g, '统计范围尚未明确')
      .replace(/\bsource_index\b/g, '原始回答对应表').replace(/\breview_refs\b/g, '引用依据')
      .replace(/\bB\d{4}\b/g, '对应段落').replace(/\bC\d{3}\b/g, '对应观点')
      .replace(/\bT\d{3}\b/g, '对应人数表述').replace(/\bq\d+\/r\d+\b/g, '对应回答')
      .replace(/\b(?:RuntimeError|TimeoutError|ReadError|RemoteProtocolError)\b/g, '模型通信异常');
  }
  function blockIndex(markdown) {
    const report = String(markdown || ''), blocks = [];
    let offset = 0;
    report.split('\n\n').forEach((text, index) => {
      if (text.trim()) blocks.push({id: 'B' + String(index + 1).padStart(4, '0'), text, start: offset, end: offset + text.length});
      offset += text.length + 2;
    });
    const headings = [];
    let fence = '', previous = null;
    offset = 0;
    for (const line of report.split('\n')) {
      const trimmed = line.trim(), fenceMatch = /^\s{0,3}(\x60{3,}|~{3,})/.exec(line);
      if (fenceMatch) {
        if (!fence) fence = fenceMatch[1];
        else if (fenceMatch[1][0] === fence[0] && fenceMatch[1].length >= fence.length) fence = '';
      } else if (!fence) {
        const atx = /^\s{0,3}(#{1,6})\s+(.+?)(?:\s+#+)?\s*$/.exec(line);
        if (atx) headings.push({level: atx[1].length, title: inlineText(atx[2]), start: offset});
        else if (/^(?:={3,}|-{3,})\s*$/.test(trimmed) && previous?.text.trim() && !/[|>#]/.test(previous.text)) {
          headings.push({level: trimmed[0] === '=' ? 1 : 2, title: inlineText(previous.text), start: previous.start});
        }
      }
      previous = {text: line, start: offset};
      offset += line.length + 1;
    }
    function pathAt(position) {
      const stack = [];
      for (const heading of headings) {
        if (heading.start > position) break;
        while (stack.length && stack[stack.length - 1].level >= heading.level) stack.pop();
        stack.push(heading);
      }
      const path = stack.filter(item => item.level > 1).map(item => item.title);
      return path.length ? path : stack.map(item => item.title);
    }
    return {report, blocks, pathAt};
  }
  function locations(index, original, blockIds = []) {
    if (!original) return [];
    const allowed = new Set(blockIds);
    const found = [];
    let position = index.report.indexOf(original);
    while (position >= 0) {
      const end = position + original.length;
      const overlaps = index.blocks.filter(block => block.start < end && block.end > position);
      if (!allowed.size || (overlaps.length && overlaps.every(block => allowed.has(block.id)))) {
        found.push({start: position, end, path: index.pathAt(position)});
      }
      position = index.report.indexOf(original, position + Math.max(1, original.length));
    }
    return found;
  }
  function degreeOnly(original, repair) {
    if (!original || !repair || normalized(original) === normalized(repair)) return false;
    // Only a bounded modifier replacement with an otherwise identical sentence
    // can be labeled low risk. Counts, negation and subjects cannot disappear.
    const modifier = /较长时间|较多时间|一些时间|一点时间|多一点时间|一定时间/g;
    const left = normalized(original), right = normalized(repair);
    return modifier.test(left) && (modifier.lastIndex = 0, modifier.test(right))
      && left.replace(modifier, '〈时间程度〉') === right.replace(modifier, '〈时间程度〉');
  }
  function meaningRisk(check) {
    if ((check.citation_issues || []).length) return 'high';
    if (check.verdict === 'uncertain' || check.complete === false) return 'uncertain';
    if (check.verdict === 'issue' && (check.sources || []).some(source => source.relation === 'unrelated')) return 'high';
    if (check.verdict === 'issue' && (check.sources || []).length
      && (check.sources || []).every(source => ['direct', 'inference'].includes(source.relation))
      && degreeOnly(check.original, check.repair)) return 'low';
    return 'uncertain';
  }
  function sourceLabel(source) {
    const unit = source.source || {};
    const player = String(unit.player || source.player || '');
    const label = unit.kind === 'statistics_metadata' ? '冻结统计说明'
      : unit.kind === 'question_definition' ? '冻结题目定义' : /^P0*\d+$/.test(player)
      ? (Number.isInteger(unit.source_row) ? '原始数据第 ' + unit.source_row + ' 行玩家' : '相关玩家')
      : (/^R\d+$/.test(player) ? '玩家 ' + player : (player || '相关玩家'));
    const question = typeof unit.question === 'object'
      ? unit.question?.translation || unit.question?.original : unit.question;
    return {player: label, question: String(question || ''), original: String(unit.original || ''), meaning: plain(source.meaning)};
  }
  function build(ctx) {
    const audit = ctx?.reportAudit || ctx?.report_audit || {};
    if (['postwrite-target-v1.2', 'postwrite-target-v1.3'].includes(audit.protocol)) return buildTarget(ctx, audit);
    const report = String(ctx?.reportMd ?? ctx?.report_md ?? '');
    const registry = audit.checkpoint?.registry || {};
    const index = blockIndex(report), claims = new Map((registry.claims || []).map(claim => [claim.id, claim]));
    const grouped = new Map();
    function add(claim, risk, reason, sources, repair, kind, fallbackKey) {
      const original = String(claim?.original || '');
      const spans = locations(index, original, claim?.block_ids || []);
      const key = spans.length === 1 ? spans[0].start + ':' + spans[0].end
        : JSON.stringify([original, claim?.block_ids || [], original ? '' : fallbackKey]);
      let issue = grouped.get(key);
      if (!issue) {
        issue = {key, original, locations: spans, risk, reasons: [], sources: [], repairs: [], kinds: []};
        grouped.set(key, issue);
      }
      if (rank[risk] < rank[issue.risk]) issue.risk = risk;
      if (reason && !issue.reasons.includes(plain(reason))) issue.reasons.push(plain(reason));
      for (const source of sources || []) {
        const item = sourceLabel(source);
        if (item.original && !issue.sources.some(existing => existing.player === item.player
          && existing.question === item.question && existing.original === item.original)) issue.sources.push(item);
      }
      if (repair && !issue.repairs.includes(repair)) issue.repairs.push(repair);
      if (!issue.kinds.includes(kind)) issue.kinds.push(kind);
    }
    for (const check of audit.checks || []) {
      // A passed interpretation is not re-judged. An independent citation issue
      // still needs to be shown even when the sentence's meaning was supported.
      if (!['issue', 'uncertain'].includes(check.verdict) && !(check.citation_issues || []).length) continue;
      const claim = claims.get(check.id) || {original: check.original};
      const reasons = [check.reason, ...(check.citation_issues || []).map(issue => issue.reason)].filter(Boolean);
      add(claim, meaningRisk(check), reasons.join('；') || '现有核验结果提示需要人工确认。',
        check.sources, check.repair, '原意或引用', check.id);
    }
    for (const count of audit.counts || []) {
      const reviewed = count.reviewed ?? count.complete;
      if (!reviewed) continue; // Unchecked work is progress, never a content error.
      const ambiguous = count.review_status === 'ambiguous';
      if (!(count.issues || []).length && !ambiguous) continue;
      const related = [...claims.values()].filter(claim => (claim.count_task_ids || []).includes(count.id));
      const countReason = [...(count.issues || [])];
      if (ambiguous) countReason.push('已核验但部分回答是否计入存在歧义：明确 ' + count.count_min
        + ' 人，可能 ' + count.count_min + '—' + count.count_max + '/' + count.denominator + ' 人。');
      const members = (count.members || []).filter(member => member.count !== false)
        .slice().sort((a, b) => Number(b.count === null) - Number(a.count === null));
      const sources = members.flatMap(member => (member.sources || []).map(source =>
        ({...source, player: source.source?.player || member.player})));
      for (const claim of related.length ? related : [{original: count.task?.original || ''}]) {
        add(claim, (count.issues || []).length ? 'high' : 'uncertain', countReason.join('；'), sources, '', '人数范围', count.id);
      }
    }
    const issues = [...grouped.values()].sort((a, b) => rank[a.risk] - rank[b.risk]
      || (a.locations[0]?.start ?? Infinity) - (b.locations[0]?.start ?? Infinity));
    for (const issue of issues) {
      issue.path = issue.locations.length === 1 && issue.locations[0].path.length
        ? issue.locations[0].path.join(' › ') : (issue.locations.length > 1 ? '原句出现多处，暂不自动定位' : '暂未定位到具体段落');
      issue.canLocate = issue.locations.length === 1;
      issue.title = issue.kinds.includes('人数范围') ? '人数或群体范围需要复核'
        : issue.risk === 'high' ? '原意或引用可能存在实质差异'
        : issue.risk === 'low' ? '措辞程度略有差异，可选调整' : '现有依据尚不能确认，需要人工判断';
    }
    const registrationComplete = audit.registration_status === 'complete' || registry.complete === true
      || (audit.registration_status == null && audit.status === 'complete');
    return {issues, audit, registrationComplete, complete: audit.status === 'complete',
      counts: Object.fromEntries(['high', 'low', 'uncertain'].map(risk => [risk, issues.filter(issue => issue.risk === risk).length]))};
  }
  function render(panel, model, actions = {}) {
    panel.replaceChildren();
    const doc = panel.ownerDocument || document;
    function node(tag, cls, text, parent = panel) {
      const item = doc.createElement(tag);
      if (cls) item.className = cls;
      if (text != null) item.textContent = text;
      parent.appendChild(item);
      return item;
    }
    const riskLabels = model.rangeVersion ? {...labels, uncertain: '需复核', not_evaluated: '范围未评估'} : labels;
    const status = node('div', 'postwrite-review-status');
    status.setAttribute('aria-live', 'polite');
    node('h3', '', model.target ? targetStatus(model.audit) : model.complete ? '本版核验已完成' : '报告已保留，核验尚未完成', status);
    if (model.target) {
      node('p', '', model.registrationComplete ? '登记范围已全部处置；完成情况与问题风险分别统计。'
        : '登记尚未完成，已登记 ' + (model.audit.items || []).length + ' 条；正文可正常阅读。', status);
      for (const [tier, title] of [['core', '核心'], ['undetermined', '待定必查'], ['supplementary', '补充']]) {
        const counts = model.audit.tiers?.[tier];
        if (counts?.registered) node('p', '', title + '：执行已完成 ' + counts.completed + '（其中待确认 ' + (counts.uncertain || 0) + '），无法核对 ' + counts.unverifiable + '，未完成 ' + counts.unfinished, status);
      }
      if (model.rangeVersion) {
        for (const notice of model.rangeNotices) node('p', 'postwrite-review-range-notice', notice.text, status);
        if (!model.audit.audit_features?.range_enabled) node('p', '', '范围夸大尚未验证，不能据此认定全部核验通过。', status);
      }
      if (model.audit.reason) node('p', '', model.audit.reason, status);
      if (model.precisionNotices?.length) {
        const info = node('details', 'postwrite-review-run-info', null, status);
        node('summary', '', '核验精度说明（' + model.precisionNotices.length + '条）', info);
        node('p', '', '以下条目只核对了大致范围，不能当作精确人数已验证；这不是新增风险判断。', info);
        for (const notice of model.precisionNotices) node('p', '', '“' + inlineText(notice.original) + '”：' + notice.text, info);
      }
    } else if (!model.registrationComplete) {
      node('p', '', '核对清单尚未整理完成，原文与人数核验还没开始。', status);
    } else {
      const audit = model.audit;
      const progress = [];
      if (Number(audit.registered_claims) > 0) progress.push('原文已核对 ' + Number(audit.checked_claims || 0) + '/' + Number(audit.registered_claims) + ' 条');
      if ((audit.counts || []).length) progress.push('人数已检查 ' + Number(audit.counts_reviewed || 0) + '/' + audit.counts.length + ' 项');
      if (progress.length) node('p', '', progress.join(' · '), status);
      if (!model.complete) node('p', '', '尚未完成的内容不代表已通过；已完成结果会保留。', status);
    }
    if (!model.complete && model.audit.stop_reason) {
      node('p', '', model.audit.stop_reason === 'cancelled' ? '本次核验已停止，已完成结果已保留。'
        : '上次核验中断：' + plain(model.audit.stop_reason), status);
    }
    if ((model.audit.registration_errors || []).length) node('p', '', '仍有报告内容尚未整理到核对清单，不能视为已完成核验。', status);
    if (actions.canEdit) {
      const row = node('div', 'postwrite-review-actions');
      if (!model.complete && (!model.target || model.audit.job_id)
          && (!model.target || !['running', 'queued', 'waiting_retry', 'registration_pending'].includes(model.audit.status))) {
        const resume = node('button', 'btn btn--primary', '继续核验', row);
        resume.type = 'button'; resume.dataset.postwriteAction = 'resume'; resume.disabled = !!actions.busy;
        resume.onclick = actions.onResume;
        node('span', '', '只更新当前版本的核验结果，不新增报告版本。', row);
      }
      if (model.target && model.audit.job_id && ['running', 'queued', 'waiting_retry', 'registration_pending'].includes(model.audit.status)) {
        const stop = node('button', 'btn btn--ghost', '停止后续核验', row);
        stop.type = 'button'; stop.disabled = !!actions.busy; stop.onclick = actions.onStop;
      }
      const regenerate = node('button', 'btn btn--ghost', '重新生成整份报告', row);
      regenerate.type = 'button'; regenerate.dataset.postwriteAction = 'regenerate';
      regenerate.disabled = !!actions.busy || !!actions.atVersionLimit;
      regenerate.onclick = actions.onRegenerate;
    }
    if (!model.issues.length) {
      const empty = node('div', 'postwrite-review-empty');
      node('strong', '', model.complete ? '未发现需要人工关注的问题' : '暂未发现需关注的问题，核验尚未完成', empty);
      node('p', '', model.complete ? (model.target ? '已完成已登记的检查，不逐条展示通过内容；如有核验精度说明，请一并查看。'
        : '已完成既定三项核验，不逐条展示通过内容。') : '剩余内容还没有完成检查，不能据此判断全部通过。', empty);
    } else {
      const filters = node('div', 'postwrite-review-filters');
      filters.setAttribute('role', 'group'); filters.setAttribute('aria-label', '按风险筛选问题');
      const list = node('div', 'postwrite-review-list');
      const cards = [];
      for (const issue of model.issues) {
        const detail = node('details', 'postwrite-review-issue', null, list);
        detail.open = cards.length === 0;
        detail.dataset.risk = issue.risk;
        detail.dataset.issueKey = issue.key;
        const summary = node('summary', '', null, detail);
        const top = node('span', 'postwrite-review-issue-head', null, summary);
        node('span', 'postwrite-risk postwrite-risk--' + issue.risk, riskLabels[issue.risk], top);
        node('strong', '', issue.title, top);
        if (issue.importances?.length) node('span', 'postwrite-review-path', issue.importances.map(tier => ({core: '核心判断', undetermined: '待定必查', supplementary: '补充内容'})[tier]).join('、'), top);
        node('span', 'postwrite-review-path', issue.path, summary);
        node('span', 'postwrite-review-sentence', issue.original ? '“' + issue.original + '”' : '人数表述暂未对应到报告原句', summary);
        const body = node('div', 'postwrite-review-detail', null, detail);
        if (issue.target && issue.risk === 'high' && !issue.canLocate) {
          node('p', 'postwrite-review-location-notice', issue.locationState === 'pending'
            ? '正文位置待确认' : '正文位置未能标出，请按章节和原句查看。', body);
        }
        if (model.rangeVersion) {
          for (const notice of issue.provenanceNotices || []) node('p', '', notice.text, body);
        } else if (issue.provenances?.length) node('p', '', issue.provenances.join('；') + '。限定材料支持不证明A历史实际用据。', body);
        if (model.rangeVersion) {
          if (issue.citationNotices?.length) {
            node('h4', '', '引用与来源问题', body);
            for (const text of issue.citationNotices) node('p', '', text, body);
          }
          if (issue.meaningNotices?.length) {
            node('h4', '', '原意核验', body);
            for (const text of issue.meaningNotices) node('p', '', text, body);
          }
        }
        if (issue.sources.length) {
          node('h4', '', '相关原文', body);
          const more = issue.sources.length > 3 ? node('details', 'postwrite-review-more', null, body) : null;
          if (more) node('summary', '', '查看更多相关原文（' + (issue.sources.length - 3) + ' 条）', more);
          issue.sources.forEach((source, index) => {
            const parent = index >= 3 && more ? more : body;
            node('p', 'postwrite-review-source-label', [source.player, source.question].filter(Boolean).join(' · '), parent);
            node('blockquote', '', source.original, parent);
          });
        }
        node('h4', '', '为什么需要关注', body);
        for (const reason of issue.reasons) node('p', '', reason, body);
        if (issue.repairs.length) {
          node('h4', '', '修改参考', body);
          for (const repair of issue.repairs) node('p', '', repair, body);
        }
        if (issue.canLocate) {
          const locate = node('button', 'btn btn--ghost', '定位到报告原句', body);
          locate.type = 'button'; locate.disabled = !!actions.busy;
          locate.dataset.postwriteLocate = 'true';
          locate.onclick = () => actions.onLocate?.(issue);
        }
        cards.push({detail, risk: issue.risk});
      }
      for (const risk of (model.rangeVersion ? ['all', 'high', 'medium', 'low', 'uncertain', 'not_evaluated'] : model.target ? ['all', 'high', 'medium', 'low', 'uncertain'] : ['all', 'high', 'low', 'uncertain'])) {
        const button = node('button', 'btn btn--ghost', (risk === 'all' ? '全部问题' : riskLabels[risk])
          + ' ' + (risk === 'all' ? model.issues.length : model.counts[risk]), filters);
        button.type = 'button'; button.dataset.riskFilter = risk; button.setAttribute('aria-pressed', String(risk === 'all'));
        button.onclick = () => {
          for (const child of filters.children) child.setAttribute('aria-pressed', String(child === button));
          for (const card of cards) card.detail.hidden = risk !== 'all' && risk !== card.risk;
        };
      }
    }
    const footer = node('p', 'postwrite-review-footnote', '提示供人工判断，不自动改写正文；正文和导出均不包含核验信息。');
    footer.dataset.reviewOnly = 'true';
    if (model.audit.usage) {
      const info = node('details', 'postwrite-review-run-info');
      node('summary', '', '运行信息', info);
      const usage = model.audit.usage;
      if (model.target) {
        const names = {writer: 'A首次写作', registration: 'C登记', supplement: 'A独立来源补充', meaning: 'B原意及引用', scope: '主观提及范围'};
        for (const [phase, value] of Object.entries(usage.phases || {})) {
          node('p', '', (names[phase] || phase) + '：真实请求 ' + value.attempts + ' 次，已知输入 '
            + value.known_input_tokens + '、输出 ' + value.known_output_tokens + ' tokens，活动耗时 '
            + value.active_seconds + ' 秒' + (value.unknown_usage_requests ? '；' + value.unknown_usage_requests + ' 次用量未完整返回' : ''), info);
        }
        node('p', '', '并发活动耗时不能相加作为总经过时间；已知用量不是未知请求的最终总量。', info);
      } else node('p', '', '本报告累计 ' + Number(usage.requests || 0) + ' 次调用 · 已记录 '
          + Number(usage.tokens || 0).toLocaleString() + ' tokens'
          + (usage.usage_complete ? '' : '（用量记录不完整，不是最终总用量）'), info);
    }
  }
  const highlightTimers = new WeakMap();
  function clearHighlights(container) {
    if (highlightTimers.has(container)) host.clearTimeout(highlightTimers.get(container));
    highlightTimers.delete(container);
    for (const mark of container.querySelectorAll('mark.postwrite-report-highlight')) {
      const parent = mark.parentNode;
      mark.replaceWith(...mark.childNodes);
      parent?.normalize();
    }
  }
  function locate(container, issue) {
    if (issue.target) return locateTarget(container, issue);
    if (!container || !issue.canLocate || issue.locations.length !== 1) return false;
    clearHighlights(container);
    const wantedPath = issue.locations[0].path.map(normalized);
    let sentence = normalized(issue.original);
    if (/^\s*\|/.test(issue.original)) sentence = sentence.replace(/^\|\s*|\s*\|$/g, '').replace(/\s*\|\s*/g, ' ');
    if (!sentence) return false;
    const doc = container.ownerDocument, stack = [], positions = [];
    let text = '';
    const selector = 'h1,h2,h3,h4,h5,h6,p,li,blockquote,td,th';
    function append(char, node, offset) {
      if (/\s/.test(char)) {
        if (!text || text.endsWith(' ')) return;
        text += ' ';
      } else text += char;
      positions.push(node ? {node, offset} : null);
    }
    for (const element of container.querySelectorAll(selector)) {
      if (/^H[1-6]$/.test(element.tagName)) {
        const level = Number(element.tagName[1]);
        while (stack.length && stack[stack.length - 1].level >= level) stack.pop();
        stack.push({level, title: normalized(element.textContent)});
      }
      const local = stack.filter(item => item.level > 1);
      const path = (local.length ? local : stack).map(item => item.title);
      if (JSON.stringify(path) !== JSON.stringify(wantedPath) || element.querySelector(selector)) continue;
      append(' ', null, 0);
      const walker = doc.createTreeWalker(element, 4);
      let item;
      while ((item = walker.nextNode())) {
        if (item.parentElement?.closest('button,script,style')) continue;
        for (let i = 0; i < item.textContent.length; i++) append(item.textContent[i], item, i);
      }
    }
    const start = text.indexOf(sentence);
    if (start < 0 || text.indexOf(sentence, start + 1) >= 0) return false;
    const ranges = new Map();
    for (const point of positions.slice(start, start + sentence.length)) {
      if (!point) continue;
      if (!ranges.has(point.node)) ranges.set(point.node, {start: point.offset, end: point.offset + 1});
      else ranges.get(point.node).end = point.offset + 1;
    }
    if (!ranges.size) return false;
    let first = null;
    for (const [node, span] of ranges) {
      const range = doc.createRange(); range.setStart(node, span.start); range.setEnd(node, span.end);
      const mark = doc.createElement('mark'); mark.className = 'postwrite-report-highlight';
      mark.appendChild(range.extractContents()); range.insertNode(mark);
      if (!first) first = mark;
    }
    first.scrollIntoView({block: 'center', behavior: host.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'});
    highlightTimers.set(container, host.setTimeout(() => clearHighlights(container), 6000));
    return true;
  }

  function targetStatus(audit) {
    return {registration_pending: '正文已保存，等待登记', attachment_pending: '正文已保存，核验任务附着尚未完成，请刷新查看恢复状态', queued: '正文可读，核验正在排队', running: '正文可读，正在登记或核验',
      waiting_retry: '正文可读，正在等待自动恢复', partial: '核验部分完成，已有结果已保留', blocked: '核验暂时阻塞，正文可正常阅读',
      cancelled: '已停止后续核验，已有结果已保留', ended: '核验已结束，请同时查看无法核对项与问题'}[audit.status] || '正文已保存，核验状态待确认';
  }
  function buildTarget(ctx, audit) {
    const report = String(ctx?.reportMd ?? ctx?.report_md ?? ''), index = blockIndex(report), grouped = new Map();
    const literalClassification = audit.protocol === 'postwrite-target-v1.3'
      && ['target-rules-v1.3.3', 'target-rules-v1.3.4', 'target-rules-v1.3.5', 'target-rules-v1.3.6'].includes(audit.protocol_contract?.version);
    const pythonIdentity = audit.protocol === 'postwrite-target-v1.3'
      && ['target-rules-v1.3.4', 'target-rules-v1.3.5', 'target-rules-v1.3.6'].includes(audit.protocol_contract?.version);
    const rangeVersion = audit.protocol === 'postwrite-target-v1.3' && audit.protocol_contract?.version === 'target-rules-v1.3.6';
    const rangeNotices = [], categoryCounts = {feature_disabled: 0, rule_not_covered: 0, material_missing: 0, execution_incomplete: 0, uncertain: 0};
    const precisionNotices = [];
    const offsets = [0];
    for (const char of report) offsets.push(offsets.at(-1) + char.length);
    const provenance = {original_citation: '正文原引用', report_internal_link: 'C报告内部关联', a_posthoc_supplement: 'A事后补充'};
    const registrationRows = audit.protocol === 'postwrite-target-v1.3' ? (audit.registration_gaps || []).map(gap => ({
      id: 'registration-gap:' + gap.key, original: gap.text, importance: 'undetermined', state: 'registration_blocked',
      reason: gap.reason, gaps: [{detail: gap.reason}], results: [],
      locations: [{start: gap.start, end: gap.end, offset_unit: gap.offset_unit}],
      registrationAttempts: gap.total_attempts
    })) : [];
    for (const item of [...(audit.items || []), ...registrationRows]) {
      if (item.scope_result?.complete === true && item.scope_result.precision === 'rough') {
        const count = item.quantity?.reported_count;
        if (!rangeVersion || Number.isInteger(count)) precisionNotices.push({itemId: item.id, original: item.original,
          text: (Number.isInteger(count) && count >= 0 ? '具体' + count + '人未作精确核验' : '只核对大致范围，不代表精确人数已验证')
            + (item.scope_result.scope_material_basis?.original_count_questions_unconfirmed
              ? '；原计题未披露，仅按C指定完整材料核验，未确认作者历史用据' : '')});
      }
      const scopeIds = new Set((item.execution_details || []).filter(task => task.stage === 'scope').map(task => task.task_id));
      const attention = (item.results || []).flatMap(result => {
        if (result.stage === 'scope' || scopeIds.has(result.task_id)) {
          // A slice's risk cannot override the complete population aggregate.
          if (result.citation_issues?.length) return [{...result, verdict: 'issue', suggestion: '',
            reason: result.citation_issues.map(issue => issue.reason).filter(Boolean).join('；')}];
          return result.execution_status === 'unverifiable' ? [result] : [];
        }
        return result.verdict === 'issue' || result.verdict === 'uncertain'
          || result.execution_status === 'unverifiable' || result.citation_issues?.length ? [result] : [];
      });
      if (scopeIds.size && item.scope_result?.complete === false) attention.push({risk: 'none',
        reason: item.scope_result.reason || '范围检查仍有必要分片未完成，不能判通过或认定全体范围错误'});
      if (item.scope_result?.complete && ['issue', 'uncertain'].includes(item.scope_result.verdict)) attention.push({...item.scope_result, risk: item.scope_result.verdict === 'issue' && item.importance === 'core' ? 'high' : 'none'});
      for (const result of item.local_results || []) {
        if (result.kind === 'quantity' && result.result?.issues?.length) attention.push({reason: result.result.issues.join('；'), verdict: 'issue', risk: item.importance === 'core' ? 'high' : 'low'});
        if (result.kind === 'source' && result.source_defects?.length) attention.push({reason: '正文原引用未能定位：' + result.source_defects.join('、'), verdict: 'uncertain', risk: 'none'});
      }
      if (pythonIdentity) {
        const findings = item.source_identity_issues || (item.local_results || []).flatMap(r => r.kind === 'source_identity' ? r.issues || [] : []);
        for (const finding of findings) attention.push({sourceIdentity: finding, verdict: 'issue', risk: 'none',
          reason: '来源归属：' + finding.reason});
        const supported = (item.results || []).find(r => !scopeIds.has(r.task_id) && ['supported', 'inference'].includes(r.verdict));
        if (findings.length && supported) attention.push({verdict: supported.verdict, risk: 'none',
          reason: '原意核验：' + (supported.verdict === 'supported' ? '指定材料支持该表述' : '指定材料支持合理解释')
            + '；该结论不消除上述来源归属差异'});
        if (findings.length && item.gaps?.length) attention.push({risk: 'none',
          reason: '登记尚未完成：' + item.gaps.map(g => g.detail).filter(Boolean).join('；')});
      }
      if (literalClassification && !rangeVersion) {
        for (const mention of item.quantifier_mentions || []) {
          if (mention.range_rule_state === 'rule_not_covered') attention.push({risk: 'none', rangeRuleNotCovered: true,
            reason: '范围规则未覆盖：' + mention.text + '；已保留原文，不能据此宣称范围核验通过'});
        }
      }
      if (!attention.length && ['unverifiable', 'registration_blocked', 'capacity_blocked', 'execution_blocked', 'interrupted'].includes(item.state)) {
        attention.push({reason: item.reason || '该项尚未完成，请查看登记或执行原因', risk: 'none'});
      }
      if ((rangeVersion || !attention.length) && item.gaps?.length && !item.platform_bounded_scope_material) {
        attention.push({reason: '登记尚未完成：' + item.gaps.map(gap => gap.detail).filter(Boolean).join('；'), risk: 'none'});
      }
      if (rangeVersion) {
        const categories = new Set();
        if (item.range_check?.state === 'not_evaluated') {
          const reason = item.range_check.reason;
          const text = reason === 'feature_disabled' ? '范围核验未启用，仅核原意'
            : reason === 'rule_not_covered' ? '范围规则未覆盖：' + (item.quantity?.scope_text || '') : '范围尚未评估';
          categories.add(reason);
          rangeNotices.push({itemId: item.id, text});
          attention.push({reason: text, presentationRisk: 'not_evaluated', category: reason});
        }
        if (item.comparison_result?.state === 'not_evaluated') {
          const text = item.comparison_result.reason === 'feature_disabled' ? '比较范围核验未启用，尚未形成比较结论' : '比较尚未评估：' + (item.comparison_result.reason || '必要信息尚未齐备');
          attention.push({reason: text, presentationRisk: 'not_evaluated'});
          rangeNotices.push({itemId: item.id, text});
          if (item.comparison_result.reason === 'feature_disabled') categories.add('feature_disabled');
        }
        if (item.state === 'unverifiable' || (item.results || []).some(r => r.execution_status === 'unverifiable')) categories.add('material_missing');
        if (item.state !== 'completed' && item.state !== 'unverifiable'
            || (item.execution_details || []).some(t => t.state !== 'completed' && t.state !== 'unverifiable')) categories.add('execution_incomplete');
        if ((item.results || []).some(r => r.verdict === 'uncertain' && r.execution_status !== 'unverifiable')
            || item.scope_result?.verdict === 'uncertain') categories.add('uncertain');
        if (categories.has('execution_incomplete') && !attention.length) attention.push({reason: item.reason || '执行未完成', risk: 'none'});
        for (const category of categories) if (category in categoryCounts) categoryCounts[category]++;
        for (const result of attention) result.categories = [...categories];
      }
      if (!attention.length) continue;
      const valid = (item.locations || []).map(location => (location.offset_unit || audit.offset_unit) === 'unicode_codepoints'
        ? {...location, start: offsets[location.start], end: offsets[location.end]} : location)
        .filter(location => Number.isInteger(location.start) && Number.isInteger(location.end)
        && report.slice(location.start, location.end) === item.original);
      for (const location of valid.length ? valid : [null]) {
        const key = location ? location.start + ':' + location.end : 'unlocated:' + item.id;
        let issue = grouped.get(key);
        if (!issue) {
          const spans = location ? [{...location, path: index.pathAt(location.start)}] : [];
          issue = {key, original: item.original, locations: spans, target: true, itemIds: [], risk: null, reasons: [], sources: [], repairs: [], kinds: ['固定材料核验'], provenances: [], importances: [], unresolved: false, registrationPending: false};
          grouped.set(key, issue);
        }
        if (rangeVersion) {
          issue.categories ||= [];
          for (const category of attention.flatMap(r => r.categories || [])) if (!issue.categories.includes(category)) issue.categories.push(category);
          issue.citationNotices ||= [];
          issue.meaningNotices ||= [];
          for (const result of item.results || []) {
            for (const finding of result.citation_issues || []) if (finding.reason && !issue.citationNotices.includes(finding.reason)) issue.citationNotices.push(finding.reason);
            if (!scopeIds.has(result.task_id) && result.reason && !issue.meaningNotices.includes(result.reason)) issue.meaningNotices.push(result.reason);
          }
          for (const finding of item.source_identity_issues || []) if (finding.reason && !issue.citationNotices.includes(finding.reason)) issue.citationNotices.push(finding.reason);
          issue.provenanceNotices ||= [];
          const notices = {original_citation: '正文原引用', report_internal_link: 'C报告内部关联：限定材料支持，不证明作者历史实际用据',
            a_posthoc_supplement: 'A事后补充：事后披露材料，不证明作者历史实际用据'};
          for (const record of item.source_records || []) {
            const text = notices[record.provenance];
            if (text && !issue.provenanceNotices.some(r => r.kind === record.provenance)) issue.provenanceNotices.push({kind: record.provenance, text});
          }
          const basis = item.scope_result?.scope_material_basis || item.platform_bounded_scope_material;
          if (basis && !issue.provenanceNotices.some(r => r.kind === 'bounded_scope')) issue.provenanceNotices.push({kind: 'bounded_scope', text: '范围材料：限定材料支持；原计题未披露，未确认作者历史用据'});
        }
        issue.itemIds.push(item.id);
        const importance = ['core', 'undetermined', 'supplementary'].includes(item.importance) ? item.importance : 'undetermined';
        if (!issue.importances.includes(importance)) issue.importances.push(importance);
        issue.unresolved ||= attention.some(result => result.verdict === 'uncertain' || result.execution_status === 'unverifiable' || !result.verdict);
        issue.registrationPending ||= !(item.results || []).length && !!item.gaps?.length && !item.platform_bounded_scope_material;
        for (const result of attention) {
          if (result.sourceIdentity) (issue.sourceIdentityIssues ||= []).push(result.sourceIdentity);
          if (result.rangeRuleNotCovered) issue.rangeRuleNotCovered = true;
          const risk = (result.verdict === 'issue' || result.citation_issues?.length) && ['high', 'medium'].includes(result.risk)
            ? result.risk : result.risk === 'low' ? 'low' : rangeVersion && result.presentationRisk === 'not_evaluated' ? 'not_evaluated' : 'uncertain';
          if (issue.risk === null || rank[risk] < rank[issue.risk]) issue.risk = risk;
          for (const reason of [result.reason, result.missing_context, ...(result.citation_issues || []).map(c => c.reason)].filter(Boolean)) {
            if (!issue.reasons.includes(reason)) issue.reasons.push(reason);
          }
          if (result.suggestion && !issue.repairs.includes(result.suggestion)) issue.repairs.push(result.suggestion);
        }
        for (const record of item.source_records || []) {
          const label = provenance[record.provenance];
          if (label && !issue.provenances.includes(label)) issue.provenances.push(label);
        }
        for (const source of item.sources || []) {
          const labeled = sourceLabel({source});
          if (!issue.sources.some(s => s.player === labeled.player && s.question === labeled.question && s.original === labeled.original)) issue.sources.push(labeled);
        }
      }
    }
    const issues = [...grouped.values()].sort((a, b) => rank[a.risk] - rank[b.risk] || (a.locations[0]?.start ?? Infinity) - (b.locations[0]?.start ?? Infinity));
    for (const issue of issues) {
      issue.canLocate = false;
      issue.locationState = issue.locations.length === 1 ? 'pending' : 'unlocated';
      issue.path = issue.locations.length === 1 ? issue.locations[0].path.join(' › ') || '对应正文' : '原句定位未确认，请按原句查看';
      issue.title = issue.risk === 'high' ? '有依据的高风险问题' : issue.risk === 'medium' ? '明确的原意错误需要修正'
        : issue.risk === 'low' ? '低风险提示，供复核参考' : '歧义或未完成原因需要查看';
      if (issue.rangeRuleNotCovered && !['high', 'medium', 'low'].includes(issue.risk)) issue.title = '范围规则未覆盖';
      if (issue.sourceIdentityIssues?.length && !['high', 'medium', 'low'].includes(issue.risk)) issue.title = '来源归属编号不一致';
      if (issue.unresolved && !issue.rangeRuleNotCovered && !issue.sourceIdentityIssues?.length && !['high', 'medium', 'low'].includes(issue.risk)) {
        const tier = issue.importances.includes('core') ? '核心判断' : issue.importances.includes('undetermined') ? '待定必查内容' : '补充内容';
        issue.title = tier + (issue.registrationPending ? '登记尚未完成' : '尚未核实');
      }
    }
    if (rangeVersion) for (const issue of issues) {
      if (['high', 'medium', 'low'].includes(issue.risk)) continue;
      const titles = {feature_disabled: '范围核验未启用，仅核原意', rule_not_covered: '范围规则未覆盖',
        material_missing: '材料缺失无法核对', execution_incomplete: '执行未完成', uncertain: '核验有歧义'};
      issue.title = issue.categories.map(category => titles[category]).filter(Boolean).join('；') || issue.title;
    }
    return {target: true, audit, issues, precisionNotices, ...(rangeVersion ? {rangeVersion, rangeNotices, categoryCounts} : {}), registrationComplete: audit.registration_complete === true,
      complete: audit.status === 'ended', counts: Object.fromEntries((rangeVersion ? ['high', 'medium', 'low', 'uncertain', 'not_evaluated'] : ['high', 'medium', 'low', 'uncertain']).map(r => [r, issues.filter(i => i.risk === r).length]))};
  }
  function focusIssues(panel, keys) {
    const wanted = new Set(keys), details = [...panel.querySelectorAll('[data-issue-key]')];
    for (const button of panel.querySelectorAll('[data-risk-filter]')) button.setAttribute('aria-pressed', String(button.dataset.riskFilter === 'all'));
    let first = null;
    for (const detail of details) {
      detail.hidden = false;
      detail.open = false;
      if (wanted.has(detail.dataset.issueKey)) { detail.open = true; first ||= detail; }
    }
    first?.scrollIntoView({block: 'nearest'});
    first?.querySelector('summary')?.focus();
  }

  const sourceMaps = new WeakMap();
  function targetMap(element) {
    for (let node = element; node; node = node.parentNode) {
      const map = sourceMaps.get(node);
      if (map && !map.failed) return map;
    }
    return null;
  }
  function mappedAnchor(map, doc, text, points) {
    const anchor = doc.createElement('span'); anchor.className = 'postwrite-source-map';
    anchor.appendChild(doc.createTextNode(text));
    map.entries.push({anchor, text, points});
    return anchor;
  }
  // Formatting supplies exact visible-text boundaries. Never search for a
  // similar sentence or manufacture source offsets after a DOM rewrite.
  function sliceTargetText(element, start, end, destination = element) {
    const map = targetMap(element);
    if (!map) return false;
    const doc = element.ownerDocument, fragment = doc.createDocumentFragment();
    const walker = doc.createTreeWalker(element, 4);
    let node, offset = 0;
    while ((node = walker.nextNode())) {
      const lo = Math.max(0, start - offset), hi = Math.min(node.data.length, end - offset);
      if (hi > lo) {
        const entry = map.entries.find(row => row.anchor === node.parentNode
          && row.anchor.firstChild === node && row.anchor.childNodes.length === 1
          && row.text === node.data && row.points.length === node.data.length);
        fragment.appendChild(entry ? mappedAnchor(map, doc, node.data.slice(lo, hi), entry.points.slice(lo, hi))
          : doc.createTextNode(node.data.slice(lo, hi)));
      }
      offset += node.data.length;
    }
    destination.replaceChildren(fragment);
    map.entries = map.entries.filter(row => row.anchor.parentNode);
    return true;
  }
  function targetTextRange(element, start, end) {
    const map = targetMap(element), doc = element.ownerDocument;
    if (!map) return null;
    // Split anchors before Range.extractContents(), so the range moves whole
    // registered anchors instead of cloning one half and losing its identity.
    for (const boundary of [end, start]) {
      const walker = doc.createTreeWalker(element, 4);
      let node, offset = 0;
      while ((node = walker.nextNode())) {
        const inside = boundary - offset;
        if (inside > 0 && inside < node.data.length) {
          const entry = map.entries.find(row => row.anchor === node.parentNode
            && row.anchor.childNodes.length === 1 && row.text === node.data
            && row.points.length === node.data.length);
          if (entry) {
            const left = mappedAnchor(map, doc, entry.text.slice(0, inside), entry.points.slice(0, inside));
            const right = mappedAnchor(map, doc, entry.text.slice(inside), entry.points.slice(inside));
            entry.anchor.replaceWith(left, right);
            map.entries.splice(map.entries.indexOf(entry), 1);
          }
          break;
        }
        offset += node.data.length;
      }
    }
    const range = doc.createRange(), walker = doc.createTreeWalker(element, 4);
    let node, offset = 0, began = false;
    while ((node = walker.nextNode())) {
      const next = offset + node.data.length;
      const entry = map.entries.find(row => row.anchor === node.parentNode && row.text === node.data);
      if (!began && start < next) {
        if (entry && start === offset) range.setStartBefore(entry.anchor);
        else range.setStart(node, start - offset);
        began = true;
      }
      if (began && end <= next) {
        if (entry && end === next) range.setEndAfter(entry.anchor);
        else range.setEnd(node, end - offset);
        return range;
      }
      offset = next;
    }
    return null;
  }
  function sha256(value) {
    // SHA-256 over UTF-8; works on HTTP IP pages without Web Crypto.
    const bytes = new TextEncoder().encode(String(value));
    const data = new Uint8Array(Math.ceil((bytes.length + 9) / 64) * 64);
    data.set(bytes); data[bytes.length] = 0x80;
    const view = new DataView(data.buffer);
    view.setUint32(data.length - 8, Math.floor(bytes.length / 0x20000000));
    view.setUint32(data.length - 4, (bytes.length * 8) >>> 0);
    const constants = [0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
      0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
      0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
      0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
      0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
      0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
      0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
      0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2];
    const hash = [0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19];
    const words = new Uint32Array(64), rotate = (n, bits) => (n >>> bits) | (n << (32 - bits));
    for (let offset = 0; offset < data.length; offset += 64) {
      for (let n = 0; n < 16; n++) words[n] = view.getUint32(offset + n * 4);
      for (let n = 16; n < 64; n++) {
        const x = words[n - 15], y = words[n - 2];
        words[n] = words[n - 16] + (rotate(x, 7) ^ rotate(x, 18) ^ (x >>> 3))
          + words[n - 7] + (rotate(y, 17) ^ rotate(y, 19) ^ (y >>> 10));
      }
      let [a,b,c,d,e,f,g,h] = hash;
      for (let n = 0; n < 64; n++) {
        const first = (h + (rotate(e, 6) ^ rotate(e, 11) ^ rotate(e, 25))
          + ((e & f) ^ (~e & g)) + constants[n] + words[n]) >>> 0;
        const second = ((rotate(a, 2) ^ rotate(a, 13) ^ rotate(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) >>> 0;
        h = g; g = f; f = e; e = (d + first) >>> 0; d = c; c = b; b = a; a = (first + second) >>> 0;
      }
      [a,b,c,d,e,f,g,h].forEach((value, index) => {hash[index] = (hash[index] + value) >>> 0;});
    }
    return hash.map(value => value.toString(16).padStart(8, '0')).join('');
  }
  function overlappingIssueKeys(issues, ranges) {
    return [...new Set(issues.filter(issue => (issue.locations || []).some(location => ranges.some(range =>
      location.start < range.end && range.start < location.end))).map(issue => issue.key))];
  }
  function sanitize(fragment, boundaryPrefix = '') {
    const allowed = new Set(['P','BR','HR','H1','H2','H3','H4','H5','H6','STRONG','EM','DEL','S','BLOCKQUOTE','UL','OL','LI','PRE','CODE','TABLE','THEAD','TBODY','TR','TH','TD','A','SPAN','DIV','SUP','SUB','INPUT']);
    for (const element of [...fragment.querySelectorAll('*')]) {
      if (!allowed.has(element.tagName)) { element.remove(); continue; }
      for (const attr of [...element.attributes]) {
        const boundary = boundaryPrefix && attr.name === 'data-audit-boundary' && attr.value.startsWith(boundaryPrefix + ':');
        if (!boundary && !['href','title','colspan','rowspan','align','start','type','checked','disabled','class'].includes(attr.name)) element.removeAttribute(attr.name);
      }
      if (element.tagName === 'A') {
        const href = element.getAttribute('href') || '';
        if (!/^(?:https?:\/\/|#|\/[^/])/i.test(href)) element.removeAttribute('href');
        element.setAttribute('rel', 'noopener noreferrer');
      }
      if (element.tagName === 'INPUT') { element.disabled = true; element.type = 'checkbox'; }
    }
    return fragment;
  }
  function textLeaves(tokens, raw, base = 0, leaves = []) {
    let cursor = 0;
    for (const token of tokens || []) {
      if (!token.raw) continue;
      const at = raw.indexOf(token.raw, cursor);
      if (at < 0) continue;
      cursor = at + token.raw.length;
      const start = base + at;
      if (token.type === 'table') {
        let offset = 0, rowIndex = 0;
        for (const line of token.raw.split('\n')) {
          if (rowIndex !== 1) {
            const cells = rowIndex === 0 ? token.header : token.rows?.[rowIndex - 2];
            let cellCursor = 0;
            for (const cell of cells || []) {
              const cellAt = line.indexOf(cell.text, cellCursor);
              if (cellAt >= 0) { textLeaves(cell.tokens, cell.text, start + offset + cellAt, leaves); cellCursor = cellAt + cell.text.length; }
            }
          }
          offset += line.length + 1; rowIndex++;
        }
      } else if (token.tokens) textLeaves(token.tokens, token.raw, start, leaves);
      else if (token.items) textLeaves(token.items, token.raw, start, leaves);
      else if (['text', 'escape', 'codespan'].includes(token.type)) leaves.push({start, end: start + token.raw.length, raw: token.raw, type: token.type});
    }
    return leaves;
  }
  function literalPoints(leaf, doc) {
    let raw = leaf.raw, start = leaf.start;
    // core.renderMarkdown renders these bold delimiters even when marked's
    // lexer leaves the whole Chinese-adjacent phrase as a plain text token.
    // Omit only their display positions; retain original offsets for content.
    const hiddenBold = new Set();
    if (leaf.type === 'text') {
      for (const match of raw.matchAll(/\*\*(?!\s)(.+?)(?<!\s)\*\*/gs)) {
        for (const at of [match.index, match.index + 1, match.index + match[0].length - 2, match.index + match[0].length - 1]) hiddenBold.add(at);
      }
    }
    if (leaf.type === 'escape') { raw = raw.slice(1); start++; }
    if (leaf.type === 'codespan') {
      const ticks = /^`+/.exec(raw)?.[0]?.length || 0;
      raw = raw.slice(ticks, -ticks); start += ticks;
      if (/^ .* $/.test(raw) && /\S/.test(raw)) { raw = raw.slice(1, -1); start++; }
      raw = raw.replace(/\n/g, ' ');
    }
    let text = '', points = [];
    for (let offset = 0; offset < raw.length;) {
      if (hiddenBold.has(offset)) { offset++; continue; }
      const entity = /^&(?:#[0-9]+|#x[0-9a-f]+|[a-z][a-z0-9]+);/i.exec(raw.slice(offset));
      if (entity && leaf.type !== 'codespan') {
        const decoder = doc.createElement('textarea'); decoder.innerHTML = entity[0];
        text += decoder.value; points.push(...Array(decoder.value.length).fill(start + offset)); offset += entity[0].length;
      } else { text += raw[offset]; points.push(start + offset); offset++; }
    }
    return {text, points};
  }
  function renderTargetMarkdown(container, markdown, renderMarkdown) {
    const doc = container.ownerDocument, baseline = doc.createElement('template');
    baseline.innerHTML = renderMarkdown(markdown); sanitize(baseline.content);
    const map = {markdown, entries: [], failed: false};
    try {
      if (!host.marked?.lexer) throw new Error('Markdown source lexer unavailable');
      const leaves = textLeaves(host.marked.lexer(markdown, {gfm: true, breaks: true}), markdown);
      const prefix = 'audit-' + (host.crypto?.randomUUID?.() || String(Math.random()).slice(2));
      const edits = [];
      leaves.forEach((leaf, id) => { edits.push({at: leaf.start, text: '<span data-audit-boundary="' + prefix + ':' + id + ':s"></span>', order: 1}); edits.push({at: leaf.end, text: '<span data-audit-boundary="' + prefix + ':' + id + ':e"></span>', order: 0}); });
      edits.sort((a, b) => a.at - b.at || a.order - b.order);
      let instrumented = '', offset = 0;
      for (const edit of edits) { instrumented += markdown.slice(offset, edit.at) + edit.text; offset = edit.at; }
      instrumented += markdown.slice(offset);
      const annotated = doc.createElement('template'); annotated.innerHTML = renderMarkdown(instrumented); sanitize(annotated.content, prefix);
      const comparison = annotated.content.cloneNode(true);
      for (const marker of comparison.querySelectorAll('[data-audit-boundary]')) marker.remove();
      let node;
      const shell = doc.createElement('div'); shell.appendChild(comparison);
      const baseShell = doc.createElement('div'); baseShell.appendChild(baseline.content.cloneNode(true));
      if (shell.innerHTML !== baseShell.innerHTML) throw new Error('Source markers changed rendering');
      const walker = doc.createTreeWalker(annotated.content, 5), segments = new Map();
      let current = null;
      while ((node = walker.nextNode())) {
        if (node.nodeType === 1 && node.getAttribute('data-audit-boundary')?.startsWith(prefix + ':')) {
          const [id, edge] = node.getAttribute('data-audit-boundary').slice(prefix.length + 1).split(':');
          if (edge === 's') { current = Number(id); segments.set(current, []); }
          else current = null;
        } else if (node.nodeType === 3 && current != null) segments.get(current).push(node);
      }
      for (const [id, nodes] of segments) {
        const literal = literalPoints(leaves[id], doc), actual = nodes.map(n => n.data).join('');
        if (actual !== literal.text) continue; // Explicitly unlocatable, never guess.
        let at = 0;
        for (const text of nodes) {
          const anchor = doc.createElement('span'); anchor.className = 'postwrite-source-map';
          text.replaceWith(anchor); anchor.appendChild(text);
          map.entries.push({anchor, text: text.data, points: literal.points.slice(at, at + text.data.length)}); at += text.data.length;
        }
      }
      for (const marker of annotated.content.querySelectorAll('[data-audit-boundary]')) marker.remove();
      container.replaceChildren(annotated.content);
    } catch (error) { container.replaceChildren(baseline.content); map.failed = true; container.dataset.auditMappingError = error.message; }
    sourceMaps.set(container, map);
    return map;
  }
  function clearTargetMarks(container) {
    for (const mark of container.querySelectorAll('mark.postwrite-target-mark')) mark.replaceWith(...mark.childNodes);
    for (const anchor of container.querySelectorAll('.postwrite-source-map')) anchor.normalize();
    const map = sourceMaps.get(container);
    if (map) map.marks = [];
  }
  async function decorateTarget(container, model, onOpen) {
    const map = sourceMaps.get(container);
    for (const issue of model.issues) { issue.canLocate = false; issue.locationState = 'unlocated'; }
    if (!map || map.failed) return false;
    const decorationKey = `${model.audit.job_id || ''}:${model.audit.audit_revision_id || ''}`;
    if (map.decorationKey !== decorationKey) { map.decorationKey = decorationKey; map.decorationRevision = 0; }
    const revision = Number(model.audit.revision || 0);
    if (revision < (map.decorationRevision || 0)) return false;
    map.decorationRevision = revision;
    clearTargetMarks(container);
    map.bodyHash ||= sha256(JSON.stringify(map.markdown));
    if (map.bodyHash !== model.audit.body_hash) return false;
    const entries = map.entries.filter(entry => container.contains(entry.anchor)
      && entry.anchor.textContent === entry.text);
    for (const issue of model.issues) {
      if (issue.risk !== 'high' && issue.locations.length === 1 && entries.some(entry => entry.points.some(point =>
        issue.locations[0].start <= point && point < issue.locations[0].end))) {
        issue.canLocate = true; issue.locationState = 'located';
      }
    }
    const high = model.issues.filter(issue => issue.risk === 'high' && issue.locations.length === 1);
    for (const entry of entries) {
      const text = entry.anchor.firstChild;
      if (!text || text.nodeType !== 3 || text.data.length !== entry.points.length) continue;
      const groups = [];
      for (let i = 0; i < entry.points.length; i++) {
        const keys = high.filter(issue => issue.locations.some(loc => loc.start <= entry.points[i] && loc.end > entry.points[i])).map(issue => issue.key).sort();
        const signature = keys.join(',');
        if (signature && groups.at(-1)?.signature === signature && groups.at(-1).end === i) groups.at(-1).end = i + 1;
        else if (signature) groups.push({start: i, end: i + 1, signature, keys});
      }
      for (const group of groups.reverse()) {
        const range = container.ownerDocument.createRange(); range.setStart(text, group.start); range.setEnd(text, group.end);
        const mark = container.ownerDocument.createElement('mark'); mark.className = 'postwrite-target-mark';
        mark.tabIndex = 0; mark.setAttribute('role', 'button'); mark.setAttribute('aria-label', '查看这句话的全部关联核验问题'); mark.title = '点击查看全部关联核验问题';
        mark.appendChild(range.extractContents()); range.insertNode(mark);
        const ranges = high.filter(issue => group.keys.includes(issue.key)).flatMap(issue => issue.locations);
        const keys = overlappingIssueKeys(model.issues, ranges);
        mark.dataset.issueKeys = JSON.stringify(keys);
        map.marks.push({mark, keys: group.keys});
        mark.onclick = () => onOpen(keys);
        mark.onkeydown = event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onOpen(keys); } };
      }
    }
    for (const issue of high) {
      issue.canLocate = map.marks.some(row => row.keys.includes(issue.key) && container.contains(row.mark));
      issue.locationState = issue.canLocate ? 'marked' : 'unlocated';
    }
    return high.every(issue => issue.canLocate);
  }
  function locateTarget(container, issue) {
    const map = sourceMaps.get(container), location = issue.locations[0];
    if (!map || !issue.canLocate || !location || map.markdown.slice(location.start, location.end) !== issue.original) return false;
    const entry = map.entries.find(row => container.contains(row.anchor) && row.anchor.textContent === row.text
      && row.points.some(point => location.start <= point && point < location.end));
    if (!entry || !container.contains(entry.anchor)) return false;
    entry.anchor.scrollIntoView({block: 'center', behavior: 'auto'});
    entry.anchor.tabIndex = -1;
    entry.anchor.focus({preventScroll: true});
    entry.anchor.classList.add('postwrite-report-highlight');
    host.setTimeout(() => entry.anchor.classList.remove('postwrite-report-highlight'), 3000);
    return true;
  }

  const api = {build, render, locate, clearHighlights, blockIndex, locations, meaningRisk, plain, degreeOnly,
    buildTarget, targetStatus, focusIssues, textLeaves, renderTargetMarkdown, decorateTarget, clearTargetMarks,
    sha256, overlappingIssueKeys, sliceTargetText, targetTextRange};
  host.PostwriteReview = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
