/* Presentation of existing audit results only. No model requests or new verdicts. */
(function (host) {
  'use strict';
  const labels = {high: '高风险', low: '低风险', uncertain: '待确认'};
  const rank = {high: 0, uncertain: 1, low: 2};
  const verdictLabels = {supported: '原文直接支持', inference: '合理解释', advice: '合理建议'};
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
    function headingsAt(position) {
      const stack = [];
      for (const heading of headings) {
        if (heading.start > position) break;
        while (stack.length && stack[stack.length - 1].level >= heading.level) stack.pop();
        stack.push(heading);
      }
      return stack;
    }
    function pathAt(position) {
      const stack = headingsAt(position);
      const path = stack.filter(item => item.level > 1);
      return (path.length ? path : stack).map(item => item.title);
    }
    const sectionAt = position => headingsAt(position).findLast(item => item.level === 2 || item.level === 3)?.start;
    return {report, blocks, pathAt, sectionAt};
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
    const label = /^P0*\d+$/.test(player)
      ? (Number.isInteger(unit.source_row) ? '原始数据第 ' + unit.source_row + ' 行玩家' : '相关玩家')
      : (/^R\d+$/.test(player) ? '玩家 ' + player : (player || '相关玩家'));
    const question = typeof unit.question === 'object'
      ? unit.question?.translation || unit.question?.original : unit.question;
    return {player: label, question: String(question || ''), original: String(unit.original || ''), meaning: plain(source.meaning)};
  }
  function boundLocation(index, original, blockIds) {
    const spans = locations(index, original, blockIds);
    const path = spans.length === 1 && spans[0].path.length ? spans[0].path.join(' › ')
      : (spans.length > 1 ? '原句出现多处，暂不自动定位' : '暂未定位到具体段落');
    return {path, locations: spans, canLocate: spans.length === 1};
  }

  function addAuditSources(target, sources) {
    const key = item => JSON.stringify([item.player, item.question, item.original]);
    const seen = new Set(target.map(key));
    for (const source of sources || []) {
      const item = sourceLabel(source);
      if (!item.original) continue;
      const id = key(item);
      if (seen.has(id)) continue;
      seen.add(id);
      target.push(item);
    }
  }

  function savedAuditUsage(ctx, audit) {
    const phase = (ctx?.reportLlmUsage ?? ctx?.report_llm_usage)?.phases?.audit;
    const calls = (Array.isArray(audit.checkpoint?.calls) ? audit.checkpoint.calls : [])
      .filter(call => /^(registry$|meaning:|quantity:)/.test(call?.stage || ''));
    const recordedModels = [...(phase?.models_used || []), ...(phase?.fallback_models_used || [])]
      .filter(model => typeof model === 'string' && model.trim()).map(model => model.trim());
    const models = [...new Set(recordedModels.length ? recordedModels
      : calls.map(call => String(call.actual_model || '').trim()).filter(Boolean))];
    if (calls.length) {
      const tokens = calls.reduce((total, call) => {
        const usage = call.usage || {};
        return total + Number(usage.total_tokens ?? (Number(usage.input_tokens || 0) + Number(usage.output_tokens || 0)));
      }, 0);
      return {models, requests: calls.length, logical: true, tokens,
        incomplete: calls.some(call => !call.usage_complete || !call.usage)};
    }
    const requests = Number(phase?.call_count || 0);
    if (!requests) return null;
    return {models, requests, logical: false, tokens: Number(phase.total_tokens || 0),
      incomplete: Number(phase.usage_reported_call_count || 0) < requests || Number(phase.usage_missing_call_count || 0) > 0};
  }

  function savedQuantityProgress(audit) {
    if (audit.quantity_progress) return audit.quantity_progress;
    const taskIds = new Set((audit.counts || []).map(count => count.id));
    let reviewed_step_units = 0, reviewed_member_slots = 0;
    for (const [key, step] of Object.entries(audit.checkpoint?.steps || {})) {
      if (!key.startsWith('members:') || !taskIds.has(key.split(':')[1])) continue;
      if (!(step?.reviewed ?? step?.complete)) continue;
      reviewed_step_units += 1;
      reviewed_member_slots += Array.isArray(step.members) ? step.members.length : 0;
    }
    return {reviewed_step_units, reviewed_member_slots};
  }

  const countModePriority = {issue: 0, number_boundary: 1, scope_boundary: 2, qualitative_confirm: 3, legacy_ambiguous: 4};
  const scopeStemRules = [
    [['有', '也有', '存在'], 'objective', n => n >= 1],
    [['多名', '多位', '不止一名', '不止一位', '不止一个'], 'objective', n => n >= 2],
    [['不是个别', '并非个别', '不只是个别', '绝非个别'], 'objective', n => n >= 3],
    [['个别', '极个别'], 'objective', (n, d, p) => n >= 1 && n <= 2 && p < 50],
    [['少数', '小部分', '少部分'], 'objective', (n, d, p) => n > 2 && p < 50],
    [['过半', '半数以上', '超过半数', '超半数'], 'objective', (n, d, p) => p > 50 && p < 80],
    [['多数', '大多数', '大部分'], 'objective', (n, d, p) => p > 50],
    [['绝大多数'], 'objective', (n, d, p) => p >= 80 && p < 90],
    [['几乎所有', '几乎全部'], 'objective', (n, d, p) => p >= 90 && p < 100],
    [['所有', '全部'], 'objective', (n, d) => n === d],
    [['不少', '相当一部分', '相当部分'], 'qualitative', (n, d, p) => p >= 20],
    [['许多', '很多'], 'qualitative', (n, d, p) => p >= 30],
  ];
  function countScopeLabel(task) {
    const label = task?.scope_text;
    return typeof label === 'string' ? label.replace(/^[\s“”"'「」『』*_]+|[\s“”"'「」『』*_]+$/g, '') : '';
  }
  function countRange(count) {
    const {count_min: min, count_max: max, denominator: den} = count;
    return [min, max, den].every(Number.isSafeInteger) && den > 0 && min >= 0 && min <= max && max <= den
      ? {min, max, den} : null;
  }
  function classifyCountResult(count) {
    if (!(count.reviewed ?? count.complete) || count.review_status === 'unreviewed') return 'unreviewed';
    if ((count.issues || []).length) return 'issue';
    const saved = count.range_disposition;
    if (saved === 'range_supported') return countRange(count) ? saved : 'legacy_ambiguous';
    if (saved === 'exact_supported' || saved === 'unreviewed' || Object.hasOwn(countModePriority, saved)) return saved;
    if (count.review_status !== 'ambiguous') return count.exact === false ? 'unreviewed' : 'exact_supported';
    const range = countRange(count), task = count.task;
    if (!task || !range) return 'legacy_ambiguous';
    if (task.scope_unresolved === true) return 'qualitative_confirm';
    if (task.reported_count != null || task.reported_percent != null) return 'number_boundary';
    const label = countScopeLabel(task);
    const stem = label.replace(/(?:的)?(?:受访玩家|受访用户|参测玩家|调研玩家|有效样本|受访者|玩家们|玩家|用户|人群|样本|人员|人|份)$/, '').trim() || label;
    const rule = scopeStemRules.find(([stems]) => stems.includes(stem));
    if (!rule) return 'qualitative_confirm';
    const [, kind, matches] = rule;
    // As in aggregate_count, each rule's accepted interval is contiguous.
    const {min, max, den} = range;
    if ([min, max].every(n => matches(n, den, n * 100 / den))) return 'range_supported';
    return kind === 'objective' ? 'scope_boundary' : 'qualitative_confirm';
  }
  function percentRange({min, max, den}) {
    const format = n => Number((n * 100 / den).toFixed(1)) + '%';
    return format(min) + '—' + format(max);
  }
  function countIssueDetail(count, mode) {
    const range = countRange(count), task = count.task;
    const label = countScopeLabel(task);
    const quoted = label ? '“' + label + '”' : '';
    const interval = range ? range.min + '—' + range.max + '/' + range.den : '';
    const observed = interval ? '（实测 ' + interval + ' 人）' : '';
    const fallback = '人数或群体范围需要复核';
    const titles = {
      issue: '人数或比例与原始数据不符，建议修改',
      number_boundary: '报告具体数字处在模糊回答边界，需确认是否计入',
      scope_boundary: quoted && range ? '人数处于' + quoted + '临界边界' + observed + '，建议确认措辞'
        : '人数处于范围词临界边界，建议确认措辞',
      qualitative_confirm: task?.scope_unresolved === true ? '统计范围尚未明确' + observed + '，建议确认口径'
        : quoted && range ? '原句未写具体人数' + observed + '，确认符合' + quoted + '即可忽略' : '',
    };
    const title = titles[mode] || (range ? '部分边缘回答计入存在歧义' + observed + '，可按需复核' : fallback);
    if (count.review_status !== 'ambiguous') return {mode, title, explanation: ''};
    const prefix = '已核验但部分回答是否计入存在歧义：';
    if (!range) return {mode, title, explanation: prefix + '现有记录缺少完整人数区间，可结合原文复核。'};
    const {min, max} = range;
    const includePercent = mode === 'scope_boundary' || mode === 'qualitative_confirm';
    const evidence = '原始回答中明确提及的有 ' + min + ' 人，另有 ' + (max - min) + ' 人表述较模糊（合计 '
      + interval + ' 人' + (includePercent ? '，' + percentRange(range) : '') + '）。';
    let explanation = prefix + evidence;
    if (mode === 'number_boundary') {
      const reported = [
        task?.reported_count == null ? '' : task.reported_count + ' 人',
        task?.reported_percent == null ? '' : task.reported_percent + '%',
      ].filter(Boolean).join('、');
      explanation = prefix + (reported ? '报告写了具体数值（' + reported + '）。' : '') + evidence
        + '请结合下方原文确认这 ' + (max - min) + ' 条模糊回答是否计入。';
    } else if (mode === 'scope_boundary') {
      explanation = prefix + (quoted ? '原句表述为' + quoted + '。' : '') + evidence
        + '区间并非全部符合该范围词的判定条件，请确认是否调整措辞。';
    } else if (mode === 'qualitative_confirm') {
      explanation = task?.scope_unresolved === true
        ? prefix + '报告的统计范围尚未明确。' + evidence + '请先确认统计口径。'
        : prefix + (quoted ? '原句仅表述为' + quoted + '，未写具体人数。' : '') + evidence + '若认为该占比符合原句表述，无需修改。';
    }
    return {mode, title, explanation};
  }
  function supportedRangeNote(count) {
    const range = countRange(count);
    const {min, max, den} = range;
    const label = countScopeLabel(count.task);
    return '核对 ' + den + ' 份原始回答：明确提及的有 ' + min + ' 人，另有 ' + (max - min)
      + ' 人表述较模糊（合计 ' + min + '—' + max + ' / ' + den + ' 人，' + percentRange(range)
      + '），整个区间均支撑原句' + (label ? '“' + label + '”' : '') + '的表述，无需修改。';
  }

  function build(ctx) {
    const audit = ctx?.reportAudit || ctx?.report_audit || {};
    const report = String(ctx?.reportMd ?? ctx?.report_md ?? '');
    const registry = audit.checkpoint?.registry || {};
    const index = blockIndex(report), claims = new Map((registry.claims || []).map(claim => [claim.id, claim]));
    const grouped = new Map();
    function add(claim, risk, reason, sources, repair, kind, fallbackKey, countDetail) {
      const original = String(claim?.original || '');
      const location = boundLocation(index, original, claim?.block_ids || []);
      const [span] = location.locations;
      const key = location.canLocate ? span.start + ':' + span.end
        : JSON.stringify([original, claim?.block_ids || [], original ? '' : fallbackKey]);
      let issue = grouped.get(key);
      if (!issue) {
        issue = {key, original, ...location, risk, reasons: [], sources: [], repairs: [], kinds: [], claimIds: []};
        grouped.set(key, issue);
      }
      if (rank[risk] < rank[issue.risk]) issue.risk = risk;
      if (reason && !issue.reasons.includes(plain(reason))) issue.reasons.push(plain(reason));
      addAuditSources(issue.sources, sources);
      if (repair && !issue.repairs.includes(repair)) issue.repairs.push(repair);
      if (!issue.kinds.includes(kind)) issue.kinds.push(kind);
      if (claim?.id && !issue.claimIds.includes(claim.id)) issue.claimIds.push(claim.id);
      if (countDetail && (!issue.countDetail || countModePriority[countDetail.mode] < countModePriority[issue.countDetail.mode])) {
        issue.countDetail = countDetail;
      }
    }
    for (const check of audit.checks || []) {
      // A passed interpretation is not re-judged. An independent citation issue
      // still needs to be shown even when the sentence's meaning was supported.
      if (!['issue', 'uncertain'].includes(check.verdict) && !(check.citation_issues || []).length) continue;
      const claim = claims.get(check.id) || {id: check.id, original: check.original};
      const reasons = [check.reason, ...(check.citation_issues || []).map(issue => issue.reason)].filter(Boolean);
      add(claim, meaningRisk(check), reasons.join('；') || '现有核验结果提示需要人工确认。',
        check.sources, check.repair, '原意或引用', check.id);
    }
    const countsById = new Map((audit.counts || []).map(count => [count.id, {count, mode: classifyCountResult(count)}]));
    for (const {count, mode} of countsById.values()) {
      if (mode === 'unreviewed' || mode === 'exact_supported') continue;
      const related = [...claims.values()].filter(claim => (claim.count_task_ids || []).includes(count.id));
      if (mode === 'range_supported' && related.length) continue;
      const detail = countIssueDetail(count, mode === 'range_supported' ? 'legacy_ambiguous' : mode);
      const countReason = [...(count.issues || []), detail.explanation].filter(Boolean).join('；');
      const members = (count.members || []).filter(member => member.count !== false)
        .slice().sort((a, b) => Number(b.count === null) - Number(a.count === null));
      const sources = members.flatMap(member => (member.sources || []).map(source =>
        ({...source, player: source.source?.player || member.player})));
      for (const claim of related.length ? related : [{original: count.task?.original || ''}]) {
        add(claim, mode === 'issue' ? 'high' : 'uncertain', countReason, sources, '', '人数范围', count.id, detail);
      }
    }
    const issues = [...grouped.values()].sort((a, b) => rank[a.risk] - rank[b.risk]
      || (a.locations[0]?.start ?? Infinity) - (b.locations[0]?.start ?? Infinity));
    for (const issue of issues) {
      const detail = issue.countDetail;
      const hasMeaningIssue = issue.kinds.includes('原意或引用');
      if (detail?.mode === 'issue' && hasMeaningIssue) {
        issue.title = '原意或人数统计与原始数据不符，建议修改';
      } else if (detail && (!hasMeaningIssue || issue.risk !== 'high')) {
        issue.title = detail.title + (hasMeaningIssue ? '，原意或引用也请复核' : '');
      } else {
        issue.title = issue.risk === 'high' ? '原意或引用可能存在实质差异'
          : issue.risk === 'low' ? '措辞程度略有差异，可选调整' : '现有依据尚不能确认，需要人工判断';
      }
    }
    const registrationComplete = audit.registration_status === 'complete' || registry.complete === true
      || (audit.registration_status == null && audit.status === 'complete');
    const status = audit.audit_state || (audit.status === 'complete' ? 'complete' : 'partial');
    const quick = (ctx?.reportMode ?? ctx?.report_mode) === 'quick';
    const completed = Array.isArray(audit.completed_claim_ids) ? new Set(audit.completed_claim_ids) : null;
    const passed = [];
    for (const check of audit.checks || []) {
      if (!Object.hasOwn(verdictLabels, check.verdict) || (check.citation_issues || []).length || check.complete === false
          || (completed ? !completed.has(check.id) : check.complete !== true && status !== 'complete')) continue;
      const claim = claims.get(check.id);
      const original = String(claim?.original || check.original || '');
      if (!original) continue;
      const counts = (claim?.count_task_ids || []).map(id => countsById.get(id));
      if (counts.some(item => !item || !['exact_supported', 'range_supported'].includes(item.mode))) continue;
      const memberSources = counts.flatMap(({count}) => (count.members || []).filter(member => member.count === true)
        .flatMap(member => (member.sources || []).map(source => ({...source, player: member.player}))));
      const sources = [];
      addAuditSources(sources, [...(check.sources || []), ...memberSources].filter(source =>
        ['direct', 'inference'].includes(source.relation) && source.source?.kind !== 'python_statistic'));
      const countNotes = counts.map(({count, mode}) => {
        if (mode === 'range_supported') return supportedRangeNote(count);
        if (!Number.isFinite(count.count) || !Number.isFinite(count.denominator)) return '人数核对已通过，旧结果未保存具体数值。';
        return '核对结果为 ' + count.count + ' / ' + count.denominator + ' 人'
          + (Number.isFinite(count.percent) ? '（' + count.percent + '%）' : '') + '。';
      });
      passed.push({original, ...boundLocation(index, original, claim?.block_ids || []),
        claimIds: [check.id], verdictLabel: verdictLabels[check.verdict], reason: plain(check.reason),
        countNotes, sources});
    }
    passed.sort((a, b) => (a.locations[0]?.start ?? Infinity) - (b.locations[0]?.start ?? Infinity));
    const registered = new Set(audit.registered_candidate_ids || []);
    const candidates = quick ? (audit.selection_blocks || []).flatMap(block =>
      block.sentences.filter(item => !registered.has(item.id) || claims.has(item.id))
        .map(item => ({...item, blockId: block.id}))) : [];
    return {report, index, issues, passed, audit, candidates, status, quick, registrationComplete, complete: status === 'complete',
      usage: savedAuditUsage(ctx, audit),
      counts: Object.fromEntries(['high', 'low', 'uncertain'].map(risk => [risk, issues.filter(issue => issue.risk === risk).length]))};
  }
  const resultCards = new WeakMap();
  const reviewTabs = new WeakMap();
  function focusResults(panel, claimIds = []) {
    const cards = resultCards.get(panel) || [];
    const selected = new Set(claimIds);
    let first = null;
    for (const card of cards) {
      const match = card.claimIds.some(id => selected.has(id));
      card.detail.classList.toggle('postwrite-review-result--focused', match);
      if (!match) continue;
      if (card.detail.hidden) card.reveal?.();
      if (card.section) card.section.open = true;
      card.detail.open = true;
      first ||= card.summary;
    }
    if (!first) return false;
    reviewTabs.get(panel)?.show('results');
    first.focus({preventScroll: true});
    first.scrollIntoView({block: 'nearest', inline: 'nearest'});
    return true;
  }

  function render(panel, model, actions = {}) {
    panel.replaceChildren();
    const doc = panel.ownerDocument || document;
    const renderedCards = [];
    resultCards.set(panel, renderedCards);
    function node(tag, cls, text, parent = panel) {
      const item = doc.createElement(tag);
      if (cls) item.className = cls;
      if (text != null) item.textContent = text;
      item.dataset.reviewOnly = 'true';
      parent.appendChild(item);
      return item;
    }
    function showSources(body, sources, title) {
      node('h4', '', title, body);
      const more = sources.length > 3 ? node('details', 'postwrite-review-more', null, body) : null;
      if (more) node('summary', '', '查看更多相关原文（' + (sources.length - 3) + ' 条）', more);
      sources.forEach((source, index) => {
        const parent = index >= 3 && more ? more : body;
        node('p', 'postwrite-review-source-label', [source.player, source.question].filter(Boolean).join(' · '), parent);
        node('blockquote', '', source.original, parent);
      });
    }
    function showLocate(body, result) {
      if (!result.canLocate) return;
      const locate = node('button', 'btn btn--ghost', '定位到报告原句', body);
      locate.type = 'button'; locate.disabled = !!actions.busy;
      locate.dataset.postwriteLocate = 'true';
      locate.onclick = () => actions.onLocate?.(result);
    }
    const status = node('section', 'postwrite-review-status');
    const header = node('div', 'postwrite-review-status__head', null, status);
    const summary = node('div', 'postwrite-review-status__summary', null, header);
    summary.setAttribute('aria-live', 'polite');
    const groups = model.groups || checklistGroups(model);
    const heading = {
      not_started: 'AI 核验尚未启动',
      scoped_partial: '局部核验已完成，可继续核验其余结论',
      partial: '报告已保留，核验尚未完成',
      complete: '本版核验已完成',
    };
    const statusTitle = node('div', 'postwrite-review-status__title', null, summary);
    node('h3', '', actions.running ? '核验进行中' : heading[model.status], statusTitle);
    if (actions.running) {
      node('span', 'postwrite-review-run-pill postwrite-review-run-pill--running', '核验运行中', statusTitle);
    } else if (model.complete) {
      node('span', 'postwrite-review-run-pill postwrite-review-run-pill--done', '已全部完成', statusTitle);
    } else if (model.status !== 'not_started') {
      node('span', 'postwrite-review-run-pill postwrite-review-run-pill--idle', '未在运行 · 不消耗 Token', statusTitle);
    }
    if (actions.running) node('p', '', '可以查看已保存的核验结果。', summary);
    if (model.quick) {
      node('p', '', '共 ' + groups.length + ' 组观点/章节 · ' + model.candidates.length + ' 条可核验表述', summary);
    }
    const audit = model.audit;
    const countTotal = (audit.counts || []).length;
    const countReviewed = Number(audit.counts_reviewed || 0);
    const qp = countReviewed < countTotal ? savedQuantityProgress(audit) : null;
    if (!model.registrationComplete && !model.quick) {
      node('p', '', '核对清单尚未整理完成，原文与人数核验还没开始。', status);
    } else {
      const progress = [];
      if (!model.quick && Number(audit.registered_claims) > 0) progress.push('原文已核对 ' + Number(audit.checked_claims || 0) + '/' + Number(audit.registered_claims) + ' 条');
      if (countTotal) {
        let quantity = '人数已检查 ' + countReviewed + '/' + countTotal + ' 项';
        if (qp && (qp.reviewed_step_units > 0 || qp.reviewed_member_slots > 0)) {
          const plannedMembers = qp.planned_reviewed_member_slots ?? qp.reviewed_member_slots;
          if (qp.total_batches > 0 && qp.total_member_slots > 0 && plannedMembers > 0) {
            const scope = plannedMembers < qp.reviewed_member_slots ? '本轮范围内，' : '';
            quantity += '（' + scope + '分批已保存 ' + qp.completed_batches + '/' + qp.total_batches + ' 批 · 已核实 '
              + plannedMembers + '/' + qp.total_member_slots + ' 人次）';
          } else {
            quantity += '（已保存 ' + qp.reviewed_step_units + ' 个完成分批 · 已核实 ' + qp.reviewed_member_slots + ' 人次）';
          }
        }
        progress.push(quantity);
      }
      if (progress.length) node('p', '', progress.join(' · '), status);
      if (!model.complete && model.status !== 'not_started') {
        node('p', '', '尚未完成的内容不代表已通过；已完成结果会保留。', status);
      }
    }
    if (!actions.running && !model.complete && model.status !== 'not_started') {
      if (model.quick) {
        node('p', '', model.status === 'partial' ? '本次核验已停止，后台未在继续消耗 Token。'
          : '当前未在运行核验，后台未在继续消耗 Token。', status);
      }
      if (audit.stop_reason && (!model.quick || audit.stop_reason !== 'cancelled')) {
        node('p', '', audit.stop_reason === 'cancelled' ? '本次核验已停止，已完成结果已保留。'
          : '上次核验中断：' + plain(audit.stop_reason), status);
      }
      if (qp?.failed_reasons?.length) {
        const reason = qp.failed_reasons.slice(0, 2).join('、');
        node('p', '', '卡点原因：' + reason + (qp.failed_reasons.length > 2 ? '等' : '')
          + '。已完成的任务和分批已保留，继续核验只处理未完成部分。', status);
      }
    }
    if ((model.audit.registration_errors || []).length) node('p', '', '仍有报告内容尚未整理到核对清单，不能视为已完成核验。', status);
    if (actions.canEdit) {
      const row = node('div', 'postwrite-review-actions', null, header);
      if (!model.complete) {
        const label = model.status === 'not_started' ? '核验全部结论'
          : model.status === 'scoped_partial' ? '核验其余全部' : model.quick ? '继续核验其余' : '继续核验';
        const resume = node('button', 'btn btn--primary', label, row);
        resume.type = 'button'; resume.dataset.postwriteAction = 'resume'; resume.disabled = !!actions.busy;
        resume.onclick = () => actions.onResume?.(model.status === 'partial' ? model.audit.last_scope : null);
        if (model.status === 'partial' && model.audit.last_scope?.mode === 'selection') {
          const remaining = node('button', 'btn btn--ghost', '核验其余全部', row);
          remaining.type = 'button'; remaining.dataset.postwriteAction = 'remaining';
          remaining.disabled = !!actions.busy; remaining.onclick = () => actions.onResume?.(null);
        }
      }
      if (model.quick && model.status === 'not_started') {
        const back = node('button', 'btn btn--ghost', '回正文按观点/划选', row);
        back.type = 'button'; back.disabled = !!actions.busy;
        back.onclick = () => actions.onBackToBody?.();
      }
      if (!model.quick) {
        const regenerate = node('button', 'btn btn--ghost', '重新生成整份报告', row);
        regenerate.type = 'button'; regenerate.dataset.postwriteAction = 'regenerate';
        regenerate.disabled = !!actions.busy || !!actions.atVersionLimit;
        regenerate.onclick = actions.onRegenerate;
      }
    }
    const completed = new Set(model.audit.completed_claim_ids || []);
    const total = model.quick ? model.candidates.length : Number(model.audit.registered_claims || 0);
    const checked = model.quick && total && Array.isArray(model.audit.completed_claim_ids)
      ? model.candidates.filter(item => completed.has(item.id)).length
      : Number(model.audit.checked_claims || 0);
    if (model.status !== 'not_started') {
      const progress = node('div', 'postwrite-review-coverage', null, status);
      const label = model.quick ? '核验进度' : '已登记结论核验进度';
      node('p', '', total ? label + ' · ' + checked + ' / ' + total + ' 条' : label + ' · 暂无可统计条目', progress);
      if (total) {
        const bar = node('progress', '', null, progress);
        bar.max = total; bar.value = checked;
        bar.setAttribute('aria-label', label);
      }
    }
    if (model.status === 'not_started' && !actions.running) {
      const guide = node('div', 'postwrite-review-guide', null, status);
      for (const [title, description] of [
        ['核什么', '对照玩家原始回答，查原意偏差与人数/比例'],
        ['跳过什么', '自动排除调研背景、样本说明与典型玩家案例'],
        ['怎么用', actions.canEdit ? '全篇一键核，或回正文点观点/小节/划选局部核'
          : '展开清单或结果，查看本版的核验依据'],
      ]) {
        const item = node('div', '', null, guide);
        node('strong', '', title, item);
        node('p', '', description, item);
      }
    }

    const pendingGroups = model.complete ? [] : groups.filter(group => group.items.some(item => !completed.has(item.id)));
    let pendingPanel = null;
    let resultsPanel = panel;
    const previousTabs = reviewTabs.get(panel);
    reviewTabs.delete(panel);
    if (model.quick) {
      const tabs = node('div', 'postwrite-review-tabs');
      tabs.setAttribute('role', 'tablist'); tabs.setAttribute('aria-label', '结论与统计核验');
      const pendingTab = node('button', 'postwrite-review-tab', '待核验清单', tabs);
      const resultsTab = node('button', 'postwrite-review-tab', '核验结果', tabs);
      pendingPanel = node('section', 'postwrite-review-tabpanel');
      resultsPanel = node('section', 'postwrite-review-tabpanel');
      const pages = [
        {name: 'pending', tab: pendingTab, body: pendingPanel},
        {name: 'results', tab: resultsTab, body: resultsPanel},
      ];
      const view = {key: actions.reviewKey, active: null, show};
      function show(name, focus = false) {
        view.active = name;
        for (const page of pages) {
          const selected = page.name === name;
          page.tab.setAttribute('aria-selected', String(selected));
          page.tab.setAttribute('tabindex', selected ? '0' : '-1');
          page.body.hidden = !selected;
          if (selected && focus) page.tab.focus();
        }
      }
      pages.forEach((page, index) => {
        const id = (panel.id || 'report-postwrite-audit') + '-' + page.name;
        page.tab.id = id + '-tab'; page.body.id = id;
        page.tab.type = 'button';
        page.tab.setAttribute('role', 'tab');
        page.tab.setAttribute('aria-controls', id);
        page.body.setAttribute('role', 'tabpanel');
        page.body.setAttribute('aria-labelledby', page.tab.id);
        page.tab.onclick = () => show(page.name);
        page.tab.onkeydown = event => {
          const keys = {ArrowLeft: 1 - index, ArrowRight: 1 - index, Home: 0, End: 1};
          const next = keys[event.key];
          if (typeof next !== 'number') return;
          event.preventDefault();
          show(pages[next].name, true);
        };
      });
      reviewTabs.set(panel, view);
      show(previousTabs?.key === actions.reviewKey && previousTabs?.active
        ? previousTabs.active : model.complete ? 'results' : 'pending');
    }

    if (pendingPanel && !pendingGroups.length) {
      node('p', 'postwrite-review-empty', '本版暂无待核验分组。', pendingPanel);
    }
    if (pendingGroups.length) {
      const groupSection = node('section', 'postwrite-review-groups', null, pendingPanel || panel);
      node('h3', '', '仍有待核项的观点 / 章节（' + pendingGroups.length + ' 组）', groupSection);
      const list = node('div', 'postwrite-review-group-list', null, groupSection);
      const passedIds = new Set(model.passed.flatMap(item => item.claimIds));
      const issueIds = new Set(model.issues.flatMap(item => item.claimIds));
      const hasResult = id => passedIds.has(id) || issueIds.has(id);
      const canAudit = actions.canEdit && !model.complete;
      function button(parent, label, onClick, {selection = false} = {}) {
        const control = node('button', 'btn btn--ghost', label, parent);
        control.type = 'button'; control.onclick = onClick;
        if (selection) {
          control.dataset.postwriteAction = 'selection'; control.disabled = !!actions.busy;
        }
        return control;
      }
      for (const group of pendingGroups) {
        const itemIds = new Set(group.items.map(item => item.id));
        const pending = group.items.filter(item => !completed.has(item.id));
        const checked = group.items.length - pending.length;
        const issues = model.issues.filter(issue => issue.claimIds.some(id => itemIds.has(id))).length;
        const article = node('article', 'postwrite-review-group', null, list);
        const row = node('div', 'postwrite-review-group__head', null, article);
        const title = node('div', 'postwrite-review-group__title', null, row);
        const meta = node('div', 'postwrite-review-group__meta', null, title);
        node('span', '', group.label, meta);
        node('span', 'postwrite-review-group__badge' + (issues ? ' postwrite-risk--low' : ''),
          issues ? '发现 ' + issues + ' 项关注'
            : checked ? '已核 ' + checked + '/' + group.items.length : '未核验', meta);
        node('span', '', group.items.length + ' 条可核验表述'
          + (issues && pending.length ? ' · 已核 ' + checked + '/' + group.items.length : ''), meta);
        node('strong', '', group.title, title);
        const controls = node('div', 'postwrite-review-group__actions', null, row);
        const toggle = button(controls, '查看句子 ▾', () => {
          sentences.hidden = !sentences.hidden;
          toggle.textContent = sentences.hidden ? '查看句子 ▾' : '收起句子 ▴';
          toggle.setAttribute('aria-expanded', String(!sentences.hidden));
          if (sentences.hidden || sentences.childElementCount) return;
          for (const item of group.items) {
            const line = node('div', 'postwrite-review-group__sentence', null, sentences);
            const body = node('div', '', null, line);
            const itemChecked = completed.has(item.id);
            node('span', '', issueIds.has(item.id) ? '需关注' : passedIds.has(item.id) ? '已通过'
              : itemChecked ? '已核' : '未核', body);
            node('p', '', inlineText(item.original), body);
            const actionsCell = node('div', 'postwrite-review-group__actions', null, line);
            if (!itemChecked && canAudit) {
              const scope = scopeFor([item]);
              if (scopeFits(scope)) button(actionsCell, '仅核此句', () => actions.onResume?.(scope), {selection: true});
              else node('span', '', '可划选较短范围', actionsCell);
            }
            if (hasResult(item.id)) button(actionsCell, '看详情', () => focusResults(panel, [item.id]));
          }
        });
        toggle.setAttribute('aria-expanded', 'false');
        if ([...itemIds].some(hasResult)) button(controls, '查看结果', () => focusResults(panel, [...itemIds]));
        if (pending.length && canAudit) {
          const scope = scopeFor(pending);
          if (scopeFits(scope)) button(controls, checked ? '核验其余' : '核验本组',
            () => actions.onResume?.(scope), {selection: true});
          else node('span', '', '范围较大，可单句或全篇核验', controls);
        }
        const sentences = node('div', 'postwrite-review-group__sentences', null, article);
        sentences.hidden = true;
      }
    }
    const stats = node('div', 'postwrite-review-result-stats', null, resultsPanel);
    function stat(label, value) {
      const metric = node('div', 'postwrite-review-result-stat', null, stats);
      node('span', '', label, metric);
      node('strong', '', value, metric);
    }
    stat('已核条数', checked.toLocaleString() + ' 条');
    if (model.usage) {
      const {models, requests, logical, tokens, incomplete} = model.usage;
      stat('实际使用模型', models.length ? models.join('、') : '未记录');
      stat('Token 用量', incomplete
        ? (tokens ? tokens.toLocaleString() + ' tokens（用量不完整）' : '用量未完整返回')
        : tokens.toLocaleString() + ' tokens');
      stat('逻辑调用次数', logical ? requests.toLocaleString() + ' 次' : '未记录（' + requests.toLocaleString() + ' 次请求）');
    } else {
      node('p', 'postwrite-review-result-note', '暂无核验调用记录。', stats);
    }
    if (!model.issues.length) {
      if (actions.running) {
        const clean = node('div', 'postwrite-review-clean postwrite-review-clean--running', null, resultsPanel);
        node('strong', '', '正在核验中，已完成条目暂未发现需关注的问题', clean);
        node('p', '', '新完成的核验结果会实时更新在此处。', clean);
      } else if (model.status === 'not_started' && !model.passed.length) {
        node('p', 'postwrite-review-empty', '本版暂无已保存的核验结果。', resultsPanel);
      } else if (model.complete) {
        const clean = node('div', 'postwrite-review-clean', null, resultsPanel);
        node('strong', '', '✓ 本版可核验结论已全部检查，未发现需人工关注的问题', clean);
        node('p', '', model.passed.length ? '下方可展开查看已通过核验的结论与支撑依据。' : '已完成本版可核验结论与统计的检查。', clean);
      } else if (model.passed.length || checked) {
        const clean = node('div', 'postwrite-review-clean', null, resultsPanel);
        const verifiedCount = checked || model.passed.length;
        node('strong', '', '✓ 已核验的 ' + verifiedCount.toLocaleString() + ' 条结论均未发现需关注的问题', clean);
        node('p', '', '当前没有正在运行的核验任务；其余未核结论仅在你手动点击核验后才会检查。', clean);
      } else {
        const empty = node('div', 'postwrite-review-empty', null, resultsPanel);
        node('strong', '', '当前没有正在运行的核验任务，暂无已完成的单句结果', empty);
        node('p', '', '如需检查结论，请点击上方核验按钮或回正文按需选择。', empty);
      }
    } else {
      const filters = node('div', 'postwrite-review-filters', null, resultsPanel);
      filters.setAttribute('role', 'group'); filters.setAttribute('aria-label', '按风险筛选问题');
      const list = node('div', 'postwrite-review-list', null, resultsPanel);
      const cards = [];
      let resetFilter;
      for (const issue of model.issues) {
        const detail = node('details', 'postwrite-review-issue', null, list);
        detail.open = cards.length === 0;
        detail.dataset.risk = issue.risk;
        const summary = node('summary', '', null, detail);
        const top = node('span', 'postwrite-review-issue-head', null, summary);
        node('span', 'postwrite-risk postwrite-risk--' + issue.risk, labels[issue.risk], top);
        node('span', 'postwrite-review-path', issue.path, top);
        node('strong', 'postwrite-review-sentence', issue.original ? '“' + issue.original + '”' : '人数表述暂未对应到报告原句', summary);
        node('span', 'postwrite-review-reason', issue.title, summary);
        const body = node('div', 'postwrite-review-detail', null, detail);
        if (issue.sources.length) showSources(body, issue.sources, '相关原文');
        node('h4', '', '为什么需要关注', body);
        for (const reason of issue.reasons) node('p', '', reason, body);
        if (issue.repairs.length) {
          node('h4', '', '修改参考', body);
          for (const repair of issue.repairs) node('p', '', repair, body);
        }
        showLocate(body, issue);
        cards.push({detail, risk: issue.risk});
        renderedCards.push({detail, summary, claimIds: issue.claimIds, reveal: () => resetFilter()});
      }
      for (const risk of ['all', 'high', 'low', 'uncertain']) {
        const button = node('button', 'btn btn--ghost', (risk === 'all' ? '全部问题' : labels[risk])
          + ' ' + (risk === 'all' ? model.issues.length : model.counts[risk]), filters);
        button.type = 'button'; button.dataset.riskFilter = risk; button.setAttribute('aria-pressed', String(risk === 'all'));
        button.onclick = () => {
          for (const child of filters.children) child.setAttribute('aria-pressed', String(child === button));
          for (const card of cards) card.detail.hidden = risk !== 'all' && risk !== card.risk;
        };
        if (risk === 'all') resetFilter = button.onclick;
      }
    }
    if (model.passed.length) {
      const section = node('details', 'postwrite-review-passed', null, resultsPanel);
      section.open = model.issues.length === 0;
      node('summary', '', '已通过核验（' + model.passed.length + ' 条）', section);
      const list = node('div', 'postwrite-review-list', null, section);
      for (const item of model.passed) {
        const detail = node('details', 'postwrite-review-issue postwrite-review-passed-card', null, list);
        detail.open = section.open && item === model.passed[0];
        const summary = node('summary', '', null, detail);
        const top = node('span', 'postwrite-review-issue-head', null, summary);
        node('span', 'postwrite-risk postwrite-risk--passed', item.verdictLabel, top);
        node('span', 'postwrite-review-path', item.path, top);
        node('strong', 'postwrite-review-sentence', '“' + item.original + '”', summary);
        const body = node('div', 'postwrite-review-detail', null, detail);
        node('h4', '', '通过依据', body);
        if (item.reason) node('p', '', item.reason, body);
        for (const note of item.countNotes) node('p', '', note, body);
        if (!item.reason && !item.countNotes.length) node('p', '', '本次结果未保存详细判定依据。', body);
        if (item.sources.length) showSources(body, item.sources, '支撑的玩家原文');
        else node('p', '', '本次结果未保存可展示的支撑原文。', body);
        showLocate(body, item);
        renderedCards.push({detail, summary, section, claimIds: item.claimIds});
      }
    }
    const footer = node('footer', 'postwrite-review-footer');
    node('span', '', '提示仅供人工复核，不自动改写正文；正文与导出均不含核验内容。', footer);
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
      if (JSON.stringify(path) !== JSON.stringify(wantedPath)) continue;
      append(' ', null, 0);
      const walker = doc.createTreeWalker(element, 4);
      let item;
      while ((item = walker.nextNode())) {
        if (item.parentElement?.closest('[data-review-only],button,script,style')
            || item.parentElement?.closest(selector) !== element) continue;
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

  const scopeFor = items => ({
    mode: 'selection',
    block_ids: [...new Set(items.map(item => item.blockId))],
    candidate_ids: items.map(item => item.id),
    selected_text: items.map(item => item.original).join('\n\n'),
  });

  const scopeFits = scope => scope.block_ids.length <= 300
    && (!scope.candidate_ids || scope.candidate_ids.length <= 1000)
    && (scope.selected_text.length <= 30000 || [...scope.selected_text].length <= 30000);

  const auditEntities = {amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' '};
  // Match against rendered text while retaining the original Markdown for submission.
  const auditText = value => String(value || '')
    .replace(/<!--.*?-->/gs, '')
    .replace(/(?<!\\)<\/?(?:a|abbr|b|br|cite|code|del|em|i|ins|kbd|mark|s|small|span|strong|sub|sup|u)(?=\s|\/?>)(?:[^<>"']|"[^"]*"|'[^']*')*>/gi, '')
    .replace(/!?\[([^\]]+)\]\([^)]+\)/g, '$1')
    .replace(/^\s*(?:#{1,6}\s+|>\s*|[-+*]\s+|\d+[.)]\s+)/gm, '')
    .replace(/&(amp|lt|gt|quot|apos|nbsp);/g, (_, name) => auditEntities[name])
    .replace(/\\([\\\x60*_{}\[\]()#+\-.!~|<>])/g, '$1')
    .replace(/[\s*_\x60]/g, '');

  function bodyRanges(content, model) {
    const doc = content.ownerDocument;
    const segments = [];
    const walker = doc.createTreeWalker(content, 4);
    let text = '', node;
    const eligible = new Set();
    const excluded = [];
    for (const heading of content.querySelectorAll('h1,h2,h3,h4,h5,h6,p,li,blockquote,table,pre')) {
      if (/^H[1-6]$/.test(heading.tagName)) {
        const level = Number(heading.tagName[1]);
        while (excluded.length && excluded.at(-1) >= level) excluded.pop();
        const label = auditText(heading.textContent).replace(/^[一二三四五六七八九十\d]+[、.．)）]/, '');
        if (/^(?:(?:调研|研究)背景|(?:调研)?样本(?:说明|概况|描述|构成|画像)|调研目的|典型玩家案例)/.test(label)) {
          excluded.push(level);
        }
      } else if (!excluded.length && !heading.closest('.report-player-case,.report-player-case-quote,blockquote,table,pre')) {
        eligible.add(heading);
      }
    }
    let lastElement;
    while ((node = walker.nextNode())) {
      const element = node.parentElement?.closest('p,li');
      if (!element || !eligible.has(element) || node.parentElement.closest('[data-review-only],script,style,button')) continue;
      if (element !== lastElement) text += '\u0000';
      lastElement = element;
      const start = text.length;
      const offsets = [];
      for (let i = 0; i < node.length; i++) {
        if (/[\s*_\x60]/.test(node.data[i])) continue;
        offsets.push(i);
        text += node.data[i];
      }
      if (offsets.length) segments.push({node, element, start, end: text.length, offsets});
    }
    const ranges = [];
    let from = 0, segmentIndex = 0;
    for (const block of model.audit.selection_blocks || []) {
      for (const item of block.sentences) {
        let wanted = auditText(item.original);
        let start = wanted ? text.indexOf(wanted, from) : -1;
        if (start < 0 && /~~.+~~/.test(wanted)) {
          // GFM omits the struck-through delimiters in DOM text. Submit the
          // untouched Markdown original even when locating its rendered form.
          wanted = wanted.replace(/~~(.+?)~~/g, '$1');
          start = text.indexOf(wanted, from);
        }
        if (start < 0) continue;
        const end = start + wanted.length;
        from = end;
        while (segments[segmentIndex]?.end <= start) segmentIndex++;
        const first = segments[segmentIndex];
        let lastIndex = segmentIndex;
        while (segments[lastIndex]?.end < end) lastIndex++;
        const last = segments[lastIndex];
        if (!first || !last || first.element !== last.element) continue;
        const range = doc.createRange();
        range.setStart(first.node, first.offsets[start - first.start]);
        range.setEnd(last.node, last.offsets[end - last.start - 1] + 1);
        ranges.push({...item, blockId: block.id, element: first.element, range});
      }
    }
    return ranges;
  }

  function overlaps(a, b) {
    const start = a.cloneRange(), end = a.cloneRange();
    const targetStart = b.cloneRange(), targetEnd = b.cloneRange();
    start.collapse(true); end.collapse(false);
    targetStart.collapse(true); targetEnd.collapse(false);
    return start.compareBoundaryPoints(0, targetEnd) < 0 && end.compareBoundaryPoints(0, targetStart) > 0;
  }

  function covers(selectionRange, targetRange) {
    const START_TO_START = 0, END_TO_END = 2;
    return selectionRange.compareBoundaryPoints(START_TO_START, targetRange) <= 0
      && selectionRange.compareBoundaryPoints(END_TO_END, targetRange) >= 0;
  }

  function coreViewpoints(box) {
    const roots = new Map();
    const ordinal = /^\s*(?:(\d+)(?:[.．](?!\d)|[、)）])|[（(](\d+)[）)])\s*/;
    let paragraphGroup = null;
    for (const element of box.children) {
      if (/^H[1-6]$/.test(element.tagName)) { paragraphGroup = null; continue; }
      if (element.matches('.core-sample-note,.report-player-case,.report-detail-divider')) continue;
      const numbered = element.tagName === 'P' && ordinal.exec(element.textContent);
      if (numbered) {
        paragraphGroup = {anchor: element.textContent.slice(numbered[0].length).trim() ? element : null,
          label: '本观点', number: Number(numbered[1] || numbered[2])};
        roots.set(element, paragraphGroup);
        continue;
      }
      const isList = ['UL', 'OL'].includes(element.tagName);
      const listItems = isList ? [...element.children].filter(item => item.tagName === 'LI') : [];
      const isStandaloneOrdinal = element.tagName === 'OL' && listItems.length === 1 && !listItems[0].textContent.trim();
      if (isStandaloneOrdinal) {
        paragraphGroup = {anchor: null, label: '本观点', number: element.start};
        roots.set(element, paragraphGroup);
        continue;
      }
      const numberedItems = element.tagName === 'UL' && listItems.length
        && listItems.every(item => ordinal.test(item.textContent));
      const continuesNumbering = element.tagName === 'OL' && element.hasAttribute('start')
        && element.start === paragraphGroup?.number + 1;
      if (paragraphGroup && !numberedItems && !continuesNumbering && (isList || element.tagName === 'P')) {
        roots.set(element, paragraphGroup);
        continue;
      }
      if (element.tagName !== 'OL' && !numberedItems) continue;
      listItems.forEach((item, index) => {
        const first = item.firstElementChild;
        const anchor = !item.textContent.trim() ? null : first?.tagName === 'P' ? first : item;
        const before = anchor === item && [...item.children].find(child => ['UL', 'OL'].includes(child.tagName));
        const explicit = numberedItems && ordinal.exec(item.textContent);
        const number = explicit ? Number(explicit[1] || explicit[2]) : element.start + index;
        paragraphGroup = {anchor, before: before || null, label: '本观点', number};
        roots.set(item, paragraphGroup);
      });
    }
    return roots;
  }

  function candidatePositions(model) {
    const blocks = new Map(model.index.blocks.map(block => [block.id, block]));
    const cursors = new Map();
    const positions = new Map();
    for (const item of model.candidates) {
      const block = blocks.get(item.blockId);
      if (!block) continue;
      const offset = block.text.indexOf(item.original, cursors.get(block.id) || 0);
      if (offset < 0) continue;
      positions.set(item.id, block.start + offset);
      cursors.set(block.id, offset + item.original.length);
    }
    return positions;
  }

  function selectionGroups(content, items, model) {
    const destinations = new Map();
    const candidates = new Set(items.map(item => item.element));
    let chapter = null, section = null;
    for (const element of content.querySelectorAll('h1,h2,h3,p,li')) {
      if (element.closest('.core-summary-box')) {
        if (element.tagName === 'H2') chapter = section = null;
        continue;
      }
      if (element.closest('.report-player-case,.report-player-case-quote,blockquote,table,pre')) continue;
      if (element.tagName === 'H1' || element.tagName === 'H2') {
        chapter = element.tagName === 'H2' ? {anchor: element, label: '本节', heading: true} : null;
        section = null;
      } else if (element.tagName === 'H3') {
        if (chapter) chapter.hasSections = true;
        section = {anchor: element, label: '本节', heading: true};
      } else if (candidates.has(element)) {
        destinations.set(element, section || chapter);
      }
    }

    const cores = new Map(), groups = new Map();
    for (const item of items) {
      const box = item.element.closest('.core-summary-box');
      let destination = destinations.get(item.element);
      if (box) {
        if (!cores.has(box)) cores.set(box, {
          viewpoints: coreViewpoints(box),
          fallback: {anchor: box.querySelector('h2'), label: '本节', heading: true},
        });
        const {viewpoints, fallback} = cores.get(box);
        if (!viewpoints.size) destination = fallback;
        else {
          for (let node = item.element; node && node !== box; node = node.parentElement) {
            if (!viewpoints.has(node)) continue;
            destination = viewpoints.get(node);
            destination.anchor ||= item.element;
            break;
          }
        }
      }
      if (!destination?.anchor || destination.hasSections) continue;
      if (!groups.has(destination)) groups.set(destination, []);
      groups.get(destination).push(item);
    }
    // A Markdown candidate can lack a DOM range (for example, inline HTML).
    // Keep it in the same group when its original heading identifies one destination.
    const positions = candidatePositions(model);
    const sectionFor = item => positions.has(item.id) ? model.index.sectionAt(positions.get(item.id)) : undefined;
    const sectionGroups = new Map(), seen = new Set();
    for (const [destination, group] of groups) {
      for (const item of group) {
        seen.add(item.id);
        const section = sectionFor(item);
        if (section == null) continue;
        if (!sectionGroups.has(section)) sectionGroups.set(section, new Set());
        sectionGroups.get(section).add(destination);
      }
    }
    const order = new Map(model.candidates.map((item, index) => [item.id, index]));
    for (const item of model.candidates) {
      const matches = sectionGroups.get(sectionFor(item));
      if (seen.has(item.id) || matches?.size !== 1) continue;
      const [destination] = matches;
      if (destination.heading) groups.get(destination).push(item);
    }
    for (const group of groups.values()) group.sort((a, b) => order.get(a.id) - order.get(b.id));
    return groups;
  }

  function checklistGroups(model, destinations = new Map()) {
    if (!model?.quick || !model.candidates.length) return [];
    const byClaim = new Map(), other = new Map(), ordered = new Set();
    for (const [destination, items] of destinations) {
      const viewpoint = destination.label === '本观点';
      const lead = items.find(item => item.element === destination.anchor) || items[0];
      const group = {label: viewpoint ? '核心观点 ' + destination.number : '报告章节',
        title: viewpoint ? inlineText(lead.original) : destination.anchor.textContent.trim(), items: []};
      items.forEach(item => byClaim.set(item.id, group));
    }
    const blocks = new Map(model.index.blocks.map(block => [block.id, block.start]));
    const positions = candidatePositions(model);
    for (const item of model.candidates) {
      let group = byClaim.get(item.id);
      if (!group) {
        const start = positions.get(item.id) ?? blocks.get(item.blockId);
        const path = start == null ? '' : model.index.pathAt(start).join(' › ');
        const key = start == null ? path : model.index.sectionAt(start) ?? path;
        if (!other.has(key)) other.set(key, {label: '正文其他表述', title: path || '报告正文', items: []});
        group = other.get(key);
      }
      group.items.push(item);
      ordered.add(group);
    }
    return [...ordered];
  }

  const boundaries = new WeakMap();
  function decorate(content, model, actions) {
    if (!content) return;
    content.querySelectorAll('[data-review-only]').forEach(node => node.remove());
    const highlight = host.CSS?.highlights;
    highlight?.delete('report-audit-passed');
    highlight?.delete('report-audit-issue');
    const prompt = content.ownerDocument.getElementById('report-audit-selection');
    if (!prompt) return;
    prompt.hidden = true;
    prompt.replaceChildren();
    const items = model?.quick ? bodyRanges(content, model) : [];
    const completed = new Set(model?.audit.completed_claim_ids || []);
    const eligible = new Set((model?.candidates || []).map(item => item.id));
    const selectable = items.filter(item => eligible.has(item.id));
    const issueIds = new Set((model?.issues || []).flatMap(issue => issue.claimIds));
    const hasIssue = item => issueIds.has(item.id);
    const passedRanges = [], riskRanges = [];
    for (const item of selectable) {
      if (completed.has(item.id)) (hasIssue(item) ? riskRanges : passedRanges).push(item.range);
    }
    if (highlight && typeof host.Highlight === 'function') {
      highlight.set('report-audit-passed', new host.Highlight(...passedRanges));
      highlight.set('report-audit-issue', new host.Highlight(...riskRanges));
    }
    const groups = model?.quick ? selectionGroups(content, selectable, model) : new Map();
    const checklist = checklistGroups(model, groups);
    for (const [destination, group] of groups) {
      const {anchor, before, heading, label} = destination;
      const tools = content.ownerDocument.createElement('span');
      tools.className = 'report-audit-group-tools' + (heading ? ' report-audit-group-tools--heading' : '');
      tools.dataset.reviewOnly = 'true';
      const pending = group.filter(item => !completed.has(item.id));
      const status = content.ownerDocument.createElement('span');
      const checked = group.length - pending.length;
      status.textContent = checked ? '已核 ' + checked + '/' + group.length + ' 条' + (group.some(hasIssue) ? ' · 有关注项' : '') : '未核验';
      tools.append(status);
      if (pending.length && actions.canEdit && model.status !== 'complete') {
        const button = content.ownerDocument.createElement('button');
        button.type = 'button';
        button.dataset.postwriteAction = 'selection';
        const scope = scopeFor(pending);
        if (!scopeFits(scope)) {
          status.textContent += ' · 请划选较小范围或使用全篇核验';
        } else {
          button.textContent = checked ? '核验其余' : '核验' + label;
          button.disabled = !!actions.busy;
          button.onclick = () => actions.onResume(scope);
          tools.append(button);
        }
      }
      if (checked) {
        const details = content.ownerDocument.createElement('button');
        details.type = 'button';
        details.textContent = '详情';
        details.onclick = () => actions.onDetails(group.map(item => item.id));
        tools.append(details);
      }
      if (heading) anchor.after(tools);
      else anchor.insertBefore(tools, before || null);
    }
    boundaries.set(content, {items: selectable, completed, enabled: !!model?.quick, actions});
    return checklist;
  }

  function updateSelection(content) {
    const doc = content?.ownerDocument;
    const prompt = doc?.getElementById('report-audit-selection');
    if (!prompt) return;
    prompt.hidden = true;
    const context = boundaries.get(content);
    const selection = doc.getSelection();
    if (!context?.enabled || context.actions.isBusy?.() || !selection?.rangeCount || selection.isCollapsed
        || !content.contains(selection.anchorNode) || !content.contains(selection.focusNode)) return;
    const selected = selection.getRangeAt(0);
    const overlapped = context.items.filter(item => overlaps(selected, item.range));
    const items = overlapped.filter(item => covers(selected, item.range));
    const hasPartial = overlapped.length > items.length;
    const pending = items.filter(item => !context.completed.has(item.id));
    const showDetails = !hasPartial && items.length > 0 && pending.length === 0;
    const scope = !hasPartial && pending.length > 0 && context.actions.canEdit ? scopeFor(pending) : null;
    const tooLarge = scope && !scopeFits(scope);
    const canResume = scope && !tooLarge;
    const caseSelected = selection.anchorNode.parentElement?.closest('.report-player-case,.report-player-case-quote')
      || /典型玩家案例/.test(selection.toString());
    const label = doc.createElement('span');
    if (hasPartial) label.textContent = '请完整选中句子后再核验（勿只选半句或截断相邻句）';
    else if (tooLarge) label.textContent = '所选范围较大，请缩小划选或使用全篇核验';
    else if (showDetails) label.textContent = '所选结论已核验';
    else if (pending.length) label.textContent = pending.length < items.length
      ? '仅核所选未核结论/统计' : '已命中对应结论 · 仅核所选结论/统计';
    else label.textContent = caseSelected ? '典型玩家案例无需发起 AI 核验' : '所选内容无需发起 AI 核验';
    prompt.replaceChildren(label);
    prompt.classList.toggle('report-audit-selection--quiet', !canResume && !showDetails);
    if (canResume || showDetails) {
      const button = doc.createElement('button');
      button.type = 'button';
      if (canResume) button.dataset.postwriteAction = 'selection';
      button.textContent = showDetails ? '查看详情' : '核验所选';
      button.onpointerdown = event => event.preventDefault();
      button.onclick = () => {
        selection.removeAllRanges();
        prompt.hidden = true;
        if (showDetails) context.actions.onDetails(items.map(item => item.id));
        else context.actions.onResume(scope);
      };
      prompt.append(button);
    }
    const rect = selected.getBoundingClientRect();
    prompt.hidden = false;
    prompt.style.left = Math.max(8, Math.min(rect.left, host.innerWidth - prompt.offsetWidth - 8)) + 'px';
    prompt.style.top = Math.max(8, Math.min(rect.bottom + 8, host.innerHeight - prompt.offsetHeight - 8)) + 'px';
  }

  const api = {build, render, focusResults, locate, clearHighlights, blockIndex, locations, meaningRisk, plain, degreeOnly, scopeFor, decorate, updateSelection};
  host.PostwriteReview = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
