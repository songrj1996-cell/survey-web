/* Shared usage amount formatting and the administrator cost overview. */
'use strict';

window.UsageCost = (() => {
  const hasAmount = value => typeof value === 'number' && Number.isFinite(value) && value >= 0;
  const money = value => {
    if (!hasAmount(value)) return '—';
    if (value > 0 && value < 0.0001) return '< $0.0001';
    return '$' + value.toLocaleString('en-US', {
      minimumFractionDigits: value < 0.1 ? 4 : 2,
      maximumFractionDigits: value < 0.1 ? 4 : 2,
    });
  };
  const amount = (value, incomplete = false) => {
    if (!hasAmount(value)) return incomplete ? '费用待补全' : '—';
    if (!incomplete) return money(value);
    if (value > 0 && value < 0.0001) return '≥ $' + value.toFixed(6);
    const scale = value < 0.1 ? 10_000 : 100;
    const lowerBound = Math.floor(Math.round(value * 1_000_000) / (1_000_000 / scale)) / scale;
    return '≥ ' + money(lowerBound);
  };
  const task = (cost, { noCalls = false } = {}) => {
    if (!cost?.cost_status) return '历史未分拆';
    if (noCalls && cost.cost_status === 'price_missing' && !cost.cost_incomplete) return '无模型调用';
    if (cost.cost_status === 'legacy_multi') return '历史未分拆模型';
    if (cost.cost_status === 'price_missing') return '缺单价待同步';
    const text = amount(cost.estimated_cost_usd, cost.cost_incomplete);
    return cost.cost_status === 'legacy_single' ? '历史反算 · ' + text : text;
  };
  return {hasAmount, money, amount, task};
})();

window.AdminCostPanel = (() => {
  const businessNames = {survey: '问卷', comment: '评论', interview: '访谈', annotate: '标注', other: '其他'};
  const endpoint = '/api/admin/llm-cost-overview';
  const state = {period: '30d', category: '', basis: 'avg_usd', taskCounts: new Map(), request: null};
  const number = value => Number(value || 0).toLocaleString('zh-CN');
  const panel = () => $('stab-content-usage_cost');

  function setup() {
    if ($('admin-cost-results')) return;
    const node = panel();
    node.innerHTML = `
      <div class="admin-cost">
        <section id="admin-cost-catalog-sync" class="cost-catalog-sync" aria-label="模型价格同步状态" hidden></section>
        <div class="admin-cost-controls">
          <div class="profile-periods" role="group" aria-label="费用统计周期">
            <button type="button" data-cost-period="7d" aria-pressed="false">近 7 天</button>
            <button type="button" data-cost-period="30d" class="is-active" aria-pressed="true">近 30 天</button>
            <button type="button" data-cost-period="all" aria-pressed="false">全部</button>
          </div>
          <label>业务 <select id="admin-cost-category">
            <option value="">全部业务</option>
            ${Object.entries(businessNames).map(([key, label]) => `<option value="${key}">${label}</option>`).join('')}
          </select></label>
          <a class="btn btn--ghost" id="admin-cost-export" download>导出汇总 CSV</a>
        </div>
        <p class="admin-cost-status" id="admin-cost-status" role="status" hidden></p>
        <button type="button" class="btn btn--ghost" id="admin-cost-retry" hidden>重试</button>
        <div id="admin-cost-results"></div>
      </div>`;
    node.querySelectorAll('[data-cost-period]').forEach(button => {
      button.addEventListener('click', () => {
        state.period = button.dataset.costPeriod;
        void load();
      });
    });
    $('admin-cost-category').addEventListener('change', event => {
      state.category = event.target.value;
      void load();
    });
    $('admin-cost-retry').addEventListener('click', () => void load());
    $('admin-cost-catalog-sync').addEventListener('click', event => {
      const target = event.target.closest('[data-cost-sync-tab]')?.dataset.costSyncTab;
      if (target) void window.switchSettingsTab(target, target === 'models' ? {showCatalog: true} : undefined);
    });
  }

  function renderBudget(rows) {
    return `<section class="admin-cost-section admin-cost-budget">
      <h3>未来预算速算</h3>
      <label>单次费用口径 <select id="admin-cost-basis" ${rows.length ? '' : 'disabled'}>
        <option value="avg_usd">按历史均值</option><option value="p90_usd">按 P90</option>
      </select></label>
      ${rows.length ? `<div class="admin-cost-budget-rows">${rows.map(row => {
        const label = `${businessNames[row.category] || '其他'} · ${row.action}`;
        return `<div class="admin-cost-budget-row">
          <div><strong>${esc(label)}</strong><small>${number(row.complete_count)} 个样本</small></div>
          <div><small>单次估算</small><strong data-budget-price></strong></div>
          <label>预计任务数 <input type="number" inputmode="numeric" min="0" step="1" placeholder="0"
            aria-label="${esc(label)} 预计任务数" value="${esc(state.taskCounts.get(row.id) || '')}"></label>
          <div><small>小计</small><strong data-budget-subtotal>—</strong></div>
        </div>`;
      }).join('')}</div>` : '<p class="admin-cost-note">该范围暂无完整计费样本。</p>'}
      <p class="admin-cost-note" id="admin-cost-budget-invalid" hidden>预计任务数须为非负整数。</p>
      <output id="admin-cost-budget-total" aria-live="polite">预计总预算 USD · —</output>
    </section>`;
  }

  function bindBudget(rows, container) {
    const {money, hasAmount} = window.UsageCost;
    const basis = $('admin-cost-basis');
    const inputs = [...container.querySelectorAll('.admin-cost-budget-row input')];
    const unitPrice = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD', maximumFractionDigits: 6});
    basis.value = state.basis;

    function updateBudget() {
      state.basis = basis.value;
      let total = 0;
      let hasEstimate = false;
      let invalid = false;
      inputs.forEach((input, index) => {
        const row = rows[index];
        const element = input.closest('.admin-cost-budget-row');
        const price = row[state.basis];
        const quantity = input.valueAsNumber;
        const invalidCount = !input.validity.valid || (input.value !== '' && !Number.isSafeInteger(quantity));
        const subtotal = !invalidCount && hasAmount(price) && Number.isSafeInteger(quantity)
          ? quantity * price : null;
        invalid ||= invalidCount;
        input.setAttribute('aria-invalid', String(invalidCount));
        element.querySelector('[data-budget-price]').textContent = hasAmount(price) ? unitPrice.format(price) : '—';
        element.querySelector('[data-budget-subtotal]').textContent = money(subtotal);
        if (hasAmount(subtotal)) {
          total += subtotal;
          hasEstimate = true;
        }
      });
      $('admin-cost-budget-invalid').hidden = !invalid;
      $('admin-cost-budget-total').textContent = `预计总预算 USD · ${money(hasEstimate && !invalid ? total : null)}`;
    }
    inputs.forEach((input, index) => input.addEventListener('input', () => {
      state.taskCounts.set(rows[index].id, input.value);
      updateBudget();
    }));
    basis.addEventListener('change', updateBudget);
    updateBudget();
  }

  function renderCatalogSync(sync) {
    const bar = $('admin-cost-catalog-sync');
    bar.hidden = !sync;
    if (!sync) return;
    const {timeLabel, syncScheduleLabel} = window.ModelSettings;
    const failed = sync.last_status === 'failed';
    const warning = failed || !sync.last_attempt_at || !!sync.last_error;
    bar.classList.toggle('catalog-sync-warning', warning);
    bar.innerHTML = `<div class="catalog-sync-row">
      <div class="cost-catalog-sync-status">
        <strong>模型价格最近刷新：<span class="cost-catalog-sync-time">${esc(timeLabel(sync.last_attempt_at || sync.last_success_at, '尚未同步'))}</span></strong>
        <span>${esc(syncScheduleLabel(sync))}</span>
      </div>
      <div class="catalog-sync-actions">
        ${window.PlatformPermissions.canOpenTab('system') ? '<button type="button" class="btn btn--ghost" data-cost-sync-tab="system">调整同步频率</button>' : ''}
        ${window.PlatformPermissions.canOpenTab('models') ? '<button type="button" class="btn btn--ghost" data-cost-sync-tab="models">立即同步</button>' : ''}
      </div>
    </div>
    ${warning ? `<p class="catalog-sync-note catalog-sync-warning-text">${failed ? '最近一次同步失败 · ' : ''}
      上次同步成功：${esc(timeLabel(sync.last_success_at, '尚无记录'))}</p>` : ''}`;
  }

  function render(data) {
    renderCatalogSync(data.catalog_sync);
    const {money, amount, hasAmount} = window.UsageCost;
    const {summary, by_action: actions, by_model: models} = data;
    const results = $('admin-cost-results');
    const budgetRows = actions.filter(row => row.complete_count > 0)
      .map(row => ({...row, id: row.category + ':' + row.action}));
    const kpis = [
      ['全平台估算总费用', amount(summary.total_cost_usd, summary.cost_incomplete), summary.has_legacy_estimates ? '含历史反算参考费用' : 'USD · 按模型均价'],
      ['总任务次数', number(summary.total_tasks), `${number(summary.complete_priced_tasks)} 个完整计费样本`],
      ['单任务平均费用', money(summary.avg_cost_per_task_usd), '仅含已完成且计费完整的任务'],
      ['活跃人数', number(summary.active_user_count), '所选范围内有任务记录的账号'],
    ];
    results.innerHTML = `
      <div class="admin-cost-kpis">
        ${kpis.map(([label, value, note], index) => `<div class="profile-usage-card ${index === 0 ? 'usage-cost-card' : ''}"><span>${label}</span><strong>${esc(value)}</strong><span>${esc(note)}</span></div>`).join('')}
      </div>
      <section class="admin-cost-section">
        <h3>各业务任务单次成本分布</h3>
        ${actions.length ? `
          <div class="usage-cost-table-wrap" tabindex="0" role="region" aria-label="各业务任务单次成本分布">
          <table class="usage-cost-table">
            <thead><tr><th>业务 / 任务</th><th>次数</th><th>累计费用</th><th>单次平均</th><th>P50</th><th>P90</th><th>最高</th></tr></thead>
            <tbody>${actions.map(row => `<tr>
              <th scope="row">${esc(businessNames[row.category] || '其他')} · ${esc(row.action)}${row.complete_count < row.count ? ' *' : ''}</th>
              <td>${number(row.count)}</td><td>${esc(amount(row.total_cost_usd, row.cost_incomplete))}</td>
              ${['avg_usd', 'p50_usd', 'p90_usd', 'max_usd'].map(key => `<td>${esc(money(row[key]))}</td>`).join('')}
            </tr>`).join('')}</tbody>
          </table></div>
          ${actions.some(row => row.complete_count < row.count) ? '<p class="admin-cost-note">* 有任务未纳入预算样本，例如缺少用量、缺价、历史记录或任务未完成。</p>' : ''}
        ` : '<p class="admin-cost-note">该范围暂无任务记录。</p>'}
      </section>
      <div class="admin-cost-columns">
        <section class="admin-cost-section">
          <h3>各模型花费占比</h3>
          <p class="admin-cost-note">按已拆分到模型的费用计算占比。</p>
          ${models.length ? `<ul class="admin-cost-models">${models.map(row => {
            const share = hasAmount(row.share_pct) ? Math.min(100, row.share_pct) : null;
            const price = hasAmount(row.current_unit_price_usd)
              ? `当前 ${money(row.current_unit_price_usd)} / ${number(row.price_unit_tokens)} Token` : '当前缺单价';
            return `<li><div><strong>${esc(row.model)}</strong><span>${esc(money(row.total_cost_usd))}${share === null ? '' : ` · ${share}%`}</span></div>
              ${share === null ? '' : `<progress max="100" value="${share}" aria-label="${esc(row.model)} 花费占比"></progress>`}
              <small>${number(row.total_tokens)} Token · ${esc(price)}</small></li>`;
          }).join('')}</ul>` : '<p class="admin-cost-note">暂无按模型拆分的记录。</p>'}
        </section>
        ${renderBudget(budgetRows)}
      </div>`;
    bindBudget(budgetRows, results);
  }

  async function load() {
    if (!panel() || !window.PlatformPermissions?.canOpenTab('usage_cost')) return;
    setup();
    state.request?.abort();
    const controller = new AbortController();
    state.request = controller;
    const params = new URLSearchParams({period: state.period, category: state.category});
    const status = $('admin-cost-status');
    const retry = $('admin-cost-retry');
    panel().querySelectorAll('[data-cost-period]').forEach(button => {
      const selected = button.dataset.costPeriod === state.period;
      button.classList.toggle('is-active', selected);
      button.setAttribute('aria-pressed', String(selected));
    });
    $('admin-cost-export').href = `${endpoint}/export.csv?${params}`;
    $('admin-cost-results').replaceChildren();
    $('admin-cost-catalog-sync').hidden = true;
    status.hidden = false;
    status.textContent = '正在读取费用统计…';
    retry.hidden = true;
    try {
      const response = await fetch(`${endpoint}?${params}`, {cache: 'no-store', signal: controller.signal});
      if (!response.ok) throw new Error('暂时无法读取费用统计，请重试。');
      const data = await response.json();
      if (state.request !== controller) return;
      render(data);
      status.hidden = true;
    } catch (error) {
      if (state.request !== controller || error.name === 'AbortError') return;
      status.textContent = '暂时无法读取费用统计，请重试。';
      retry.hidden = false;
    }
  }

  return {load};
})();
