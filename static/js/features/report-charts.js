
'use strict';

(() => {
  const SVG = 'http://www.w3.org/2000/svg';
  const INK = 'var(--report-chart-ink)';
  const MUTED = 'var(--report-chart-muted)';
  const GRID = 'var(--report-chart-line)';
  const SURFACE = 'var(--report-chart-surface)';
  const ACCENT = 'var(--report-chart-accent)';
  const MEAN = 'var(--report-chart-mean)';
  const OUTLIER = 'var(--report-chart-outlier)';
  const LOW_FILL = 'var(--report-chart-low-fill)';
  const LOW_STRIPE = 'var(--report-chart-low-stripe)';
  const LOW_BORDER = 'var(--report-chart-low-border)';
  const LOW_WARNING = '样本量 < 5，均值不稳定，谨慎解读';
  const LOW_LEGEND = '灰色斜纹虚线柱表示该分组样本量 < 5（均值不稳定，谨慎解读）';
  const ROLLUP_NOTICE = '所有占比低于 0.5% 的选项已汇入“其他”';
  const ROLLUP_SUFFIX = '；完整明细可以通过追问功能获取。';
  const rollupNotePattern = /^所有占比低于 0\.5% 的选项已汇入“其他”(?:（共 \d+ 项，合计 \d+(?:\.\d+)?%）)?；完整明细可以通过追问功能获取。$/;
  const categoryViews = [['horizontal_bar', '横向条形图'], ['vertical_bar', '纵向柱状图'], ['lollipop', '棒棒糖图']];
  const PALETTE = Array.from({ length: 6 }, (_, index) => `var(--report-chart-color-${index + 1})`);
  const cleanups = new WeakMap();
  const actionHeaders = ['建议内容', '优先级', '产品动作', '验证方式', '依据', '不确定性/前提'];
  const totalLabel = /^(?:总计|合计|总体|总样本|total|overall)$/i;
  const sampleLabel = /^(?:样本量|有效(?:样本(?:量|数)?|数字回答|回答(?:人数|数)?|人数)|回答人数|总样本|该画像总计|n\b)/i;
  const meanLabel = /均值|平均分|平均值/;
  const supportsLowSample = type => type === 'horizontal_bar' || type === 'vertical_bar';
  let nextPatternId = 0;

  function element(tag, className, value) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (value != null) node.textContent = value;
    return node;
  }

  function shape(parent, tag, attrs, value) {
    const node = document.createElementNS(SVG, tag);
    for (const [key, val] of Object.entries(attrs)) node.setAttribute(key, val);
    if (value != null) node.textContent = value;
    parent.append(node);
    return node;
  }

  function text(parent, x, y, value, attrs = {}) {
    return shape(parent, 'text', { x, y, fill: INK, 'font-size': 12, ...attrs }, value);
  }

  function line(parent, x1, y1, x2, y2, attrs = {}) {
    return shape(parent, 'line', { x1, y1, x2, y2, stroke: GRID, ...attrs });
  }

  function rect(parent, x, y, width, height, fill, attrs = {}) {
    return shape(parent, 'rect', { x, y, width: Math.max(0, width), height, rx: 4, fill, ...attrs });
  }

  function canvas(width, height, label) {
    const svg = document.createElementNS(SVG, 'svg');
    svg.setAttribute('width', width);
    svg.setAttribute('height', height);
    svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
    svg.setAttribute('style', 'max-width:100%;height:auto;display:block;margin:0 auto');
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', label);
    return svg;
  }

  const fit = (str, size) => {
    const chars = Array.from(String(str));
    return chars.length > size ? chars.slice(0, Math.max(1, size - 1)).join('') + '…' : chars.join('');
  };
  const format = value => String(Number(value.toFixed(2)));
  const percent = value => `${format(value)}%`;
  const categoryPercent = (row, value) => row.rolled_up ? `${value.toFixed(1)}%` : percent(value);
  const color = index => PALETTE[index % PALETTE.length];

  function mark(svg, description, reveal) {
    const group = shape(svg, 'g', { 'aria-label': description.replaceAll('\n', '，') });
    if (reveal) {
      group.setAttribute('tabindex', '0');
      group.setAttribute('class', 'report-chart-mark');
      group.addEventListener('pointerenter', () => reveal(description));
      group.addEventListener('pointerleave', () => reveal(''));
      group.addEventListener('focus', () => reveal(description));
      group.addEventListener('blur', () => reveal(''));
    } else {
      shape(group, 'title', {}, description);
    }
    return group;
  }

  function legend(svg, width, labels, palette = color) {
    const perRow = Math.max(1, Math.floor((width - 36) / 108));
    const cellWidth = (width - 36) / perRow;
    labels.forEach((label, i) => {
      const x = 18 + (i % perRow) * cellWidth;
      const y = 8 + Math.floor(i / perRow) * 21;
      rect(svg, x, y, 10, 10, palette(i), { rx: 2 });
      const entry = text(svg, x + 15, y + 9, fit(label, Math.floor((cellWidth - 16) / 12)), { fill: MUTED });
      shape(entry, 'title', {}, label);
    });
    return Math.ceil(labels.length / perRow) * 21 + 8;
  }

  function boxplot(width, data, label, reveal) {
    const rows = data.boxplot_series;
    const perBand = width < 620 ? 3 : 4;
    const bandHeight = 276;
    const svg = canvas(width, bandHeight * Math.ceil(rows.length / perBand), label);
    const lo = data.scale_min;
    const hi = data.scale_max;
    const meanPillWidth = 41;
    const meanPillGap = 11;
    const labelGap = 8;
    const tickCount = Number.isInteger(hi - lo) && hi - lo <= 8 ? hi - lo : 5;
    for (let offset = 0; offset < rows.length; offset += perBand) {
      const batch = rows.slice(offset, offset + perBand);
      const top = 22 + offset / perBand * bandHeight;
      const bottom = top + bandHeight - 22 - 68;
      const yOf = value => bottom - (value - lo) / (hi - lo) * (bottom - top);
      const bandEnd = bottom + 68;
      const gap = (width - 82) / batch.length;
      for (let t = 0; t <= tickCount; t += 1) {
        const value = lo + (hi - lo) * t / tickCount;
        const y = yOf(value);
        line(svg, 50, y, width - 20, y, { 'stroke-dasharray': '3 4' });
        text(svg, 42, y + 4, `${format(value)} 分`, { fill: MUTED, 'text-anchor': 'end' });
      }
      batch.forEach((row, index) => {
        const fill = color(offset + index);
        const x = 50 + (index + 0.5) * gap;
        const half = Math.min(29, gap * 0.19);
        const q1 = yOf(row.q1);
        const q3 = yOf(row.q3);
        const mean = yOf(row.mean);
        const outliers = Object.entries(row.outliers || {});
        const tip = [
          row.label, `有效样本 ${row.n} 人`, `均值 ${format(row.mean)} 分 · 中位数 ${format(row.median)} 分`,
          `Q1–Q3 ${format(row.q1)}–${format(row.q3)} 分 · 须线 ${format(row.whisker_low)}–${format(row.whisker_high)} 分`,
          row.top2_pct == null ? '' : `最高两档 ${percent(row.top2_pct)}`,
          row.top1_pct == null ? '' : `满分 ${percent(row.top1_pct)}`,
          outliers.length ? `离群值 ${outliers.map(([score, count]) => `${score} 分（${count} 人）`).join('、')}` : '无离群值',
        ].filter(Boolean).join('\n');
        const group = mark(svg, tip, reveal);
        const whisker = { stroke: fill, 'stroke-width': 1.8 };
        line(group, x, yOf(row.whisker_high), x, q3, whisker);
        line(group, x, q1, x, yOf(row.whisker_low), whisker);
        for (const value of [row.whisker_high, row.whisker_low]) {
          const y = yOf(value);
          line(group, x - 12, y, x + 12, y, whisker);
        }
        rect(group, x - half, q3, 2 * half, Math.max(3, q1 - q3), fill, {
          'fill-opacity': 0.22, stroke: fill, 'stroke-width': 1.8,
        });
        const median = yOf(row.median);
        line(group, x - half, median, x + half, median, { stroke: INK, 'stroke-width': 2.6 });
        outliers.forEach(([score, count]) => {
          const y = yOf(Number(score));
          shape(group, 'circle', { cx: x, cy: y, r: 4.6, fill: SURFACE, stroke: OUTLIER, 'stroke-width': 1.8 });
          text(group, x + 9, y + 4, `${count}人`, { fill: OUTLIER });
        });
        shape(group, 'polygon', {
          points: `${x},${mean - 6} ${x + 6},${mean} ${x},${mean + 6} ${x - 6},${mean}`,
          fill: MEAN, stroke: SURFACE,
        });
        const pill = x - half - meanPillGap - meanPillWidth;
        line(group, pill + meanPillWidth, mean, x - 7, mean, { stroke: MEAN, 'stroke-dasharray': '2 2' });
        rect(group, pill, mean - 10, meanPillWidth, 20, SURFACE, { stroke: GRID });
        text(group, pill + meanPillWidth / 2, mean + 4, row.mean.toFixed(2), { 'text-anchor': 'middle', 'font-weight': 600 });
        const quartileLabel = `${format(row.q1)}–${format(row.q3)}分`;
        const labelX = x + half + labelGap;
        const rightLimit = index + 1 < batch.length ? pill + gap - labelGap : width - 12;
        const intervalBelow = quartileLabel.length * 7 > rightLimit - labelX;
        text(group, intervalBelow ? x : labelX, intervalBelow ? bottom + 21 : (q1 + q3) / 2 + 4,
          quartileLabel, { fill: MUTED, 'text-anchor': intervalBelow ? 'middle' : 'start' });
        text(group, x, bandEnd - 25, fit(row.label, Math.floor(gap / 12)), {
          'text-anchor': 'middle', 'font-weight': 600,
        });
        const n = row.top1_pct == null ? `n=${row.n}` : `n=${row.n} · 满分 ${percent(row.top1_pct)}`;
        text(group, x, bandEnd - 8, n, { 'text-anchor': 'middle', fill: MUTED });
      });
    }
    return svg;
  }

  function stack(width, data, label, rating) {
    const series = data.stacked_rows || [];
    const keys = rating ? [...new Set(series.flatMap(row => Object.keys(row.pct)))].sort((a, b) => Number(a) - Number(b)) : [];
    const labels = rating ? keys.map(key => `${key} 分`) : data.matrix.cols;
    const rows = rating ? series.map(row => row.label) : data.matrix.rows;
    const values = rating ? series.map(row => keys.map(key => row.pct[key] ?? 0)) : data.matrix.values;
    const perLegendRow = Math.max(1, Math.floor((width - 36) / 108));
    const legendHeight = Math.ceil(labels.length / perLegendRow) * 21 + 8;
    const svg = canvas(width, legendHeight + rows.length * 39 + 14, label);
    legend(svg, width, labels);
    const left = 126;
    const plotWidth = width - left - 22;
    rows.forEach((name, rowIndex) => {
      const y = legendHeight + rowIndex * 39 + 5;
      const group = mark(svg, `${name}\n${values[rowIndex].map((value, ci) => `${labels[ci]} ${percent(value)}`).join('、')}`);
      text(group, left - 10, y + 16, fit(name, 9), { 'text-anchor': 'end', 'font-weight': 600 });
      const total = values[rowIndex].reduce((sum, value) => sum + value, 0);
      let x = left;
      values[rowIndex].forEach((value, i) => {
        const span = plotWidth * value / total;
        if (span > 0) {
          rect(group, x, y, Math.max(Math.min(span, 1), span - 1.5), 25, color(i), { 'fill-opacity': 0.73 });
          if (span >= 52) text(group, x + span / 2, y + 17, percent(value), {
            'text-anchor': 'middle', 'font-weight': 600, fill: 'var(--report-chart-on-color)',
          });
        }
        x += span;
      });
    });
    return svg;
  }

  function kpi(width, data, label) {
    const rows = data.kpi_rows;
    const svg = canvas(width, 49 + rows.length * 40, label);
    const left = 120;
    const half = (width - left - 24) / 2;
    const min = Math.min(0, ...rows.map(row => row.mean));
    const max = Math.max(data.scale_max ?? 0, ...rows.map(row => row.mean), 0.01);
    const meanX = value => left + (value - min) / (max - min) * (half - 52);
    const rateX = left + half + 10;
    const scaleNote = data.scale_max == null ? '' : `（最高 ${data.scale_max} 分）`;
    text(svg, left, 20, `平均分${scaleNote}`, { fill: MUTED, 'font-weight': 600 });
    text(svg, rateX, 20, fit(data.top2_label, Math.floor(half / 12)), { fill: MUTED, 'font-weight': 600 });
    rows.forEach((row, index) => {
      const y = 34 + index * 40;
      const fill = color(index);
      const start = meanX(Math.min(0, row.mean));
      const end = meanX(Math.max(0, row.mean));
      const span = (half - 62) * row.top2_pct / 100;
      const tip = [row.label, `平均分 ${format(row.mean)}`, `${data.top2_label} ${percent(row.top2_pct)}`];
      if (row.top1_pct != null) tip.push(`${data.top1_label} ${percent(row.top1_pct)}`);
      const group = mark(svg, tip.join('\n'));
      text(group, left - 10, y + 16, fit(row.label, 9), { 'text-anchor': 'end', 'font-weight': 600 });
      rect(group, left, y, half - 52, 23, GRID, { 'fill-opacity': 0.45 });
      rect(group, start, y, end - start, 23, fill, { 'fill-opacity': 0.86 });
      text(group, end + 6, y + 16, format(row.mean), { 'font-weight': 600 });
      rect(group, rateX, y, half - 62, 23, GRID, { 'fill-opacity': 0.45 });
      rect(group, rateX, y, span, 23, fill, { 'fill-opacity': 0.42 });
      if (row.top1_pct != null) {
        const strong = (half - 62) * row.top1_pct / 100;
        rect(group, rateX, y, strong, 23, fill);
        if (strong >= 45) text(group, rateX + strong / 2, y + 16, percent(row.top1_pct), {
          'text-anchor': 'middle', fill: 'var(--report-chart-on-color)',
        });
      }
      text(group, rateX + span + 6, y + 16, percent(row.top2_pct), { 'font-weight': 600 });
    });
    return svg;
  }

  function matrixScoreRange(values) {
    let min = 0;
    let max = 1;
    for (const row of values) {
      for (const value of row) {
        if (value == null) continue;
        min = Math.min(min, Math.floor(value));
        max = Math.max(max, Math.ceil(value));
      }
    }
    return [min, max];
  }

  function grouped(width, data, label) {
    const matrix = data.matrix || {
      rows: data.kpi_rows.map(row => row.label),
      cols: [data.top2_label, data.top1_label].filter(Boolean),
      values: data.kpi_rows.map(row => [row.top2_pct, row.top1_pct]),
    };
    const isScore = data.matrix && data.unit === '分';
    const [min, max] = isScore ? matrixScoreRange(matrix.values) : [0, 100];
    const tickSteps = isScore ? 5 : 4;
    const displayValue = value => isScore ? `${value.toFixed(2)} 分` : percent(value);
    const perBand = Math.max(1, Math.floor((width - 72) / Math.max(95, matrix.cols.length * 23)));
    const perLegendRow = Math.max(1, Math.floor((width - 36) / 108));
    const legendHeight = Math.ceil(matrix.cols.length / perLegendRow) * 21 + 8;
    const bandHeight = 184;
    const svg = canvas(width, legendHeight + Math.ceil(matrix.rows.length / perBand) * bandHeight, label);
    legend(svg, width, matrix.cols);
    for (let offset = 0; offset < matrix.rows.length; offset += perBand) {
      const batch = matrix.rows.slice(offset, offset + perBand);
      const left = 47;
      const top = 12 + legendHeight + offset / perBand * bandHeight;
      const bottom = top + 133;
      const band = (width - left - 14) / batch.length;
      const step = Math.min(47, (band - 14) / matrix.cols.length);
      const barWidth = Math.max(2, step * 0.78);
      const yOf = value => bottom - (bottom - top) * (value - min) / (max - min);
      const zero = yOf(0);
      for (let index = 0; index <= tickSteps; index += 1) {
        const tick = min + (max - min) * index / tickSteps;
        line(svg, left, yOf(tick), width - 10, yOf(tick), { 'stroke-dasharray': '3 4' });
        text(svg, left - 7, yOf(tick) + 4, isScore ? `${format(tick)} 分` : percent(tick), {
          fill: MUTED, 'text-anchor': 'end',
        });
      }
      batch.forEach((name, i) => {
        const center = left + (i + 0.5) * band;
        matrix.cols.forEach((col, ci) => {
          const value = matrix.values[offset + i][ci];
          if (value == null) return;
          const x = center + (ci - (matrix.cols.length - 1) / 2) * step;
          const y = yOf(value);
          const shown = displayValue(value);
          const n = isScore ? matrix.counts?.[offset + i]?.[ci] : null;
          const sample = n == null ? '' : `（${format(n)} 人${n < 5 ? `，${LOW_WARNING}` : ''}）`;
          const group = mark(svg, `${name} · ${col} · ${shown}${sample}`);
          rect(group, x - barWidth / 2, Math.min(y, zero), barWidth, Math.max(1, Math.abs(zero - y)), color(ci));
          if (step >= 32) text(group, x, y - 4, shown, { 'text-anchor': 'middle' });
        });
        const nameNode = text(svg, center, bottom + 19, fit(name, Math.floor(band / 12)), { 'text-anchor': 'middle' });
        shape(nameNode, 'title', {}, name);
      });
    }
    return svg;
  }

  function heatmap(width, data, label) {
    const { rows, cols, values, counts } = data.matrix;
    const isScore = data.unit === '分';
    const [min, max] = isScore ? matrixScoreRange(values) : [0, 100];
    const left = 127;
    const colsPerBand = Math.max(2, Math.floor((width - left - 12) / 112));
    const bandHeight = rows.length * 35 + 32;
    const svg = canvas(width, Math.ceil(cols.length / colsPerBand) * bandHeight, label);
    for (let offset = 0; offset < cols.length; offset += colsPerBand) {
      const bandY = offset / colsPerBand * bandHeight;
      const columns = cols.slice(offset, offset + colsPerBand);
      const cell = (width - left - 12) / columns.length;
      columns.forEach((name, i) => {
        const node = text(svg, left + (i + 0.5) * cell, bandY + 15, fit(name, Math.floor(cell / 12)), {
          fill: MUTED, 'text-anchor': 'middle',
        });
        shape(node, 'title', {}, name);
      });
      rows.forEach((name, ri) => {
        const y = bandY + 24 + ri * 35;
        const node = text(svg, left - 9, y + 18, fit(name, 9), { 'text-anchor': 'end', 'font-weight': 600 });
        shape(node, 'title', {}, name);
        columns.forEach((col, i) => {
          const value = values[ri][offset + i];
          const count = counts?.[ri]?.[offset + i];
          const shown = value == null ? '—' : isScore ? `${value.toFixed(2)} 分` : percent(value);
          const display = value == null || count == null ? shown : `${shown}（${format(count)}人）`;
          const intensity = value == null ? 0 : (value - min) / (max - min);
          const group = mark(svg, `${name} · ${col} · ${display}`);
          const x = left + i * cell;
          rect(group, x + 3, y, cell - 6, 29, ACCENT, { 'fill-opacity': 0.09 + 0.8 * intensity, rx: 6 });
          text(group, x + cell / 2, y + 19, display.length * 7 <= cell ? display : shown, {
            'text-anchor': 'middle', fill: intensity >= 0.65 ? 'var(--report-chart-on-color)' : INK,
          });
        });
      });
    }
    return svg;
  }

  function lowSamplePattern(svg) {
    const id = `report-chart-low-sample-${++nextPatternId}`;
    const defs = shape(svg, 'defs', {});
    const pattern = shape(defs, 'pattern', {
      id, width: 8, height: 8, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)',
    });
    rect(pattern, 0, 0, 8, 8, LOW_FILL, { rx: 0 });
    line(pattern, 1.5, 0, 1.5, 8, { stroke: LOW_STRIPE, 'stroke-width': 3 });
    return id;
  }

  function simpleBars(width, data, label, kind, reveal) {
    const rows = data.categories;
    const low = row => supportsLowSample(kind) && row.low_sample === true;
    const hasLow = rows.some(low);
    const value = row => row.value ?? row.pct ?? row.count;
    const show = (number, row) => data.unit === '%' ? categoryPercent(row || {}, number) : `${format(number)}${data.unit === '分' ? ' 分' : ''}`;
    const sampleSize = row => Number.isFinite(row.n) ? `n=${format(row.n)}` : '';
    const annotation = row => [sampleSize(row), '样本<5'].filter(Boolean).join('，');
    const categoryLabel = (row, limit) => low(row)
      ? `${fit(row.label.replace(/\s*\*+$/, ''), limit - 1)}*` : fit(row.label, limit);
    const barMark = (svg, row, n) => {
      const description = `${row.label} · ${show(n, row)}`;
      return low(row) ? mark(svg, `${description}\n${annotation(row)}\n${LOW_WARNING}`, reveal) : mark(svg, description);
    };
    const bar = (group, row, pattern, x, y, barWidth, barHeight) => {
      if (low(row)) {
        rect(group, x, y, barWidth, barHeight, `url(#${pattern})`, {
          stroke: LOW_BORDER, 'stroke-dasharray': '4 3', 'stroke-width': 1.2,
        });
      } else {
        rect(group, x, y, barWidth, barHeight, ACCENT);
      }
    };
    const min = Math.min(0, ...rows.map(value));
    const max = Math.max(data.unit === '%' ? 100 : 0, ...rows.map(value), 0.01);
    if (kind === 'vertical_bar') {
      const perBand = Math.max(2, Math.floor((width - 60) / 72));
      const bandHeight = hasLow ? 202 : 175;
      const svg = canvas(width, bandHeight * Math.ceil(rows.length / perBand), label);
      const pattern = hasLow ? lowSamplePattern(svg) : null;
      for (let offset = 0; offset < rows.length; offset += perBand) {
        const batch = rows.slice(offset, offset + perBand);
        const top = offset / perBand * bandHeight + 18;
        const bottom = top + 121;
        const yOf = n => bottom - (n - min) / (max - min) * (bottom - top);
        const gap = (width - 58) / batch.length;
        line(svg, 42, yOf(0), width - 12, yOf(0));
        for (const tick of [min, max]) {
          text(svg, 38, yOf(tick) + 4, show(tick), { fill: MUTED, 'text-anchor': 'end' });
        }
        batch.forEach((row, i) => {
          const n = value(row);
          const x = 44 + (i + 0.5) * gap;
          const y = yOf(n);
          const barWidth = Math.min(45, gap / 2);
          const group = barMark(svg, row, n);
          const labelStyle = { 'text-anchor': 'middle', fill: low(row) ? MUTED : INK };
          bar(group, row, pattern, x - barWidth / 2, Math.min(y, yOf(0)), barWidth, Math.max(1, Math.abs(y - yOf(0))));
          text(group, x, Math.min(y, yOf(0)) - 5, show(n, row), labelStyle);
          text(group, x, bottom + 23, categoryLabel(row, Math.floor(gap / 12)), labelStyle);
          if (low(row)) {
            const noteStyle = { ...labelStyle, 'font-size': 10 };
            const nLabel = sampleSize(row);
            if (nLabel) text(group, x, bottom + 37, nLabel, noteStyle);
            text(group, x, bottom + (nLabel ? 50 : 37), '样本<5', noteStyle);
          }
        });
      }
      return svg;
    }
    const wrapNote = hasLow && width < 500;
    const rowHeight = wrapNote ? 47 : 34;
    const svg = canvas(width, rows.length * rowHeight + 20, label);
    const pattern = hasLow ? lowSamplePattern(svg) : null;
    const left = 148;
    const right = hasLow && !wrapNote ? 174 : 80;
    const xOf = n => left + (n - min) / (max - min) * (width - left - right);
    rows.forEach((row, i) => {
      const n = value(row);
      const y = 19 + rowHeight * i;
      const group = barMark(svg, row, n);
      const fill = low(row) ? MUTED : INK;
      text(group, left - 10, y + 4, categoryLabel(row, 11), { 'text-anchor': 'end', fill });
      line(group, left, y, width - right + 8, y, { 'stroke-dasharray': '3 4' });
      if (kind === 'lollipop') {
        line(group, xOf(0), y, xOf(n), y, { stroke: ACCENT, 'stroke-width': 2 });
        shape(group, 'circle', { cx: xOf(n), cy: y, r: 5, fill: ACCENT });
      } else {
        bar(group, row, pattern, Math.min(xOf(0), xOf(n)), y - 9, Math.max(1, Math.abs(xOf(n) - xOf(0))), 18);
      }
      const valueLabel = low(row) && !wrapNote ? `${show(n, row)}（${annotation(row)}）` : show(n, row);
      text(group, xOf(Math.max(0, n)) + 9, y + 4, valueLabel, { fill, 'font-weight': 600 });
      if (low(row) && wrapNote) text(group, left, y + 24, annotation(row), { fill });
    });
    return svg;
  }

  function donut(width, data, label) {
    const rows = data.categories;
    const height = Math.max(195, rows.length * 27 + 34);
    const svg = canvas(width, height, label);
    const total = rows.reduce((sum, row) => sum + row.pct, 0);
    const radius = 58;
    const circumference = 2 * Math.PI * radius;
    let offset = 0;
    rows.forEach((row, i) => {
      const span = circumference * row.pct / total;
      const value = categoryPercent(row, row.pct);
      const group = mark(svg, `${row.label} · ${value}`);
      if (span > 0) shape(group, 'circle', {
        cx: width * 0.27, cy: height / 2, r: radius, fill: 'none', stroke: color(i), 'stroke-width': 22,
        'stroke-dasharray': `${Math.max(0, span - 1.8)} ${circumference}`, 'stroke-dashoffset': -offset,
        transform: `rotate(-90 ${width * 0.27} ${height / 2})`,
      });
      offset += span;
      const y = 20 + 27 * i;
      const x = width * 0.51;
      rect(group, x, y, 11, 11, color(i));
      text(group, x + 18, y + 10, fit(row.label, Math.floor((width - x - 82) / 12)));
      text(group, width - 18, y + 10, value, { 'text-anchor': 'end', 'font-weight': 600 });
    });
    return svg;
  }

  const renders = {
    boxplot,
    rating_stacked: (w, data, label) => stack(w, data, label, true),
    stacked_bar_100: (w, data, label) => stack(w, data, label, false),
    mean_top2_bar: kpi,
    grouped_bar: grouped,
    heatmap,
    horizontal_bar: (w, data, label, reveal) => simpleBars(w, data, label, 'horizontal_bar', reveal),
    vertical_bar: (w, data, label, reveal) => simpleBars(w, data, label, 'vertical_bar', reveal),
    lollipop: (w, data, label) => simpleBars(w, data, label, 'lollipop'),
    donut,
  };

  const clean = node => (node?.textContent || '').trim().replace(/\s+/g, ' ');
  const same = (left, right) => left?.length === right.length && right.every((item, i) => item === left[i]);
  function originalCellText(node) {
    if (!node.querySelector('.report-low-sample-note')) return clean(node);
    const original = node.cloneNode(true);
    original.querySelectorAll('.report-low-sample-note').forEach(note => note.remove());
    return clean(original);
  }

  function rowSignature(rows) {
    let checksum = 2166136261;
    for (const char of rows.map(row => row.join('\x1f')).join('\x1e')) {
      checksum = Math.imul(checksum ^ char.codePointAt(0), 16777619);
    }
    return (checksum >>> 0).toString(16).padStart(8, '0');
  }
  const chartNumber = String.raw`[+-]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)`;
  const pctValue = String.raw`(${chartNumber})\s*[%％]`;
  const countValue = String.raw`(${chartNumber})\s*(?:人次|人|份|条)?`;
  const pctFirst = new RegExp(String.raw`^${pctValue}(?:\s*[(（]\s*${countValue}\s*[)）])?$`);
  const countFirst = new RegExp(String.raw`^${countValue}\s*[(（]\s*${pctValue}\s*[)）]$`);
  const scoreCell = new RegExp(String.raw`^(${chartNumber})\s*分?\s*\*?$`);
  const sampleCell = new RegExp(String.raw`^${countValue}\s*(?:\\?\*|＊)?$`);
  const chartNumericValue = number => Number(number?.replaceAll(',', ''));
  const categoryHeader = /^(?:选项(?:名称)?|类别(?:名称)?|分类|答案|取值|(?:玩家|用户)?画像(?:取值|类别)?)$/;
  const shareHeader = /^(?:(?:选择|回答|样本|人数|总体)?(?:占比|比例|百分比)(?:\s*[(（][%％][)）])?|[%％])$/;
  const countHeader = /^(?:频数|选择人数|人数|计数|次数|回答人数|回答数|数量|样本量)$/;
  const overallHeader = /^(?:总体|全部|整体|总计|total|overall)$/i;
  const comparisonContext = /^(?:\d+(?:\.\d+)*[.、 \t]+)?(?:[^\n]*[：:｜][ \t]*)?(?:矩阵题|交叉(?:表|分析|对比)|(?:量表|评分)(?:横向)?(?:比较|对比))/m;

  function originalTableContainer(table) {
    return table.parentElement?.classList.contains('report-table-scroll') ? table.parentElement : table;
  }

  // Historical attachments and raw Markdown use the same table shape as the server rollup.
  function categoryRollup(table) {
    const { headers, rows, heading, caption } = table;
    if (headers.length < 2 || headers.length > 3 || !categoryHeader.test(headers[0])) return null;
    const context = `${heading}\n${caption}`;
    if (comparisonContext.test(context)) return null;
    const shares = headers.slice(1).filter(label => shareHeader.test(label));
    const countIndex = headers.findIndex((label, i) => i > 0 && countHeader.test(label));
    const overall = headers.length === 2 && overallHeader.test(headers[1]);
    if ((!overall && shares.length !== 1) || (countIndex > 0) !== (headers.length === 3)) return null;
    if (rows.some(row => row.length !== headers.length)) return null;
    const options = rows.map((row, index) => ({ row, index })).filter(({ row }) => !totalLabel.test(row[0]));
    if (!options.length || options.some(({ row }) => !row[0])) return null;
    if (options.every(({ row }) => scoreCell.test(row[0])) && (headers[0] === '取值'
      || options.every(({ row }) => row[0].endsWith('分')) || /评分|打分|量表|均分/.test(context))) return null;
    const pctIndex = overall ? 1 : headers.indexOf(shares[0]);
    const values = options.map(({ row }) => pctCell(row[pctIndex]));
    if (values.some(([pct]) => pct == null)) return null;
    const absorbed = options.flatMap(({ index }, i) => values[i][0] < 0.5 ? [index] : []);
    if (absorbed.length < 2) return null;
    const omitted = new Set(absorbed);
    const label = options.some(({ row, index }) => row[0] === '其他' && !omitted.has(index))
      ? '其他（占比 < 0.5% 项）' : '其他';
    const sum = values.reduce((total, [pct], i) => omitted.has(options[i].index) ? total + pct : total, 0);
    const pct = Math.round((sum + Number.EPSILON * sum * absorbed.length) * 10) / 10;
    const counts = options.flatMap(({ row, index }, i) => {
      if (!omitted.has(index)) return [];
      const count = countIndex > 0 ? chartNumericValue(row[countIndex].match(sampleCell)?.[1]) : values[i][1];
      return [Number.isInteger(count) && count >= 0 ? count : null];
    });
    const count = counts.includes(null) ? null : counts.reduce((total, value) => total + value, 0);
    const row = Array(headers.length).fill('');
    row[0] = label;
    row[pctIndex] = `${pct.toFixed(1)}%`;
    if (countIndex > 0) row[countIndex] = count == null ? '—' : String(count);
    else if (count != null) row[pctIndex] += ` (${count})`;
    const note = `${ROLLUP_NOTICE}（共 ${absorbed.length} 项，合计 ${pct.toFixed(1)}%）${ROLLUP_SUFFIX}`;
    return { omitted, row, note, category: { label, pct, count, rolled_up: true } };
  }

  function applyTableRollup(table, savedNote) {
    if (table.noteNode) return table.noteNode;
    if (table.rollup) {
      const { omitted, row } = table.rollup;
      const elements = [...table.node.querySelectorAll('tbody tr')];
      const summary = elements[[...omitted][0]].cloneNode(true);
      row.forEach((value, i) => { summary.cells[i].textContent = value; });
      for (const index of omitted) elements[index].remove();
      table.node.tBodies[table.node.tBodies.length - 1].append(summary);
    }
    const note = table.rollup?.note || savedNote;
    return note ? element('div', 'report-chart-rollup-note', note) : null;
  }

  function withTableSamples(table, data) {
    if (!data.categories?.length) return data;
    const headers = Array.from(table.tHead?.rows[0]?.cells || [], clean);
    const rows = Array.from(table.tBodies).flatMap(body => Array.from(body.rows));
    const sampleAt = headers.findIndex((label, index) => index > 0 && sampleLabel.test(label));
    const sampleRow = sampleAt < 0 ? rows.find(row => sampleLabel.test(clean(row.cells[0]))) : null;
    const cells = sampleAt >= 0
      ? rows.map(row => [clean(row.cells[0]), row.cells[sampleAt]])
      : headers.slice(1).map((label, i) => [label, sampleRow?.cells[i + 1]]);
    const byLabel = new Map();
    for (const [label, cell] of cells) {
      if (!label || !cell || totalLabel.test(label)) continue;
      // A duplicate row label cannot reliably identify a saved category.
      byLabel.set(label, byLabel.has(label) ? null : cell);
    }
    if (!byLabel.size) return data;
    const categories = data.categories.map(category => {
      if (category.rolled_up) return category;
      const cell = byLabel.get(category.label);
      if (!cell) return category;
      const raw = originalCellText(cell);
      const countText = raw.split(/\s*[(（,，]?\s*样本不足/, 1)[0].trimEnd();
      const parsed = chartNumericValue(countText.match(sampleCell)?.[1]);
      const sample = { ...category };
      if (!Number.isFinite(sample.n) && Number.isFinite(parsed) && parsed >= 0) sample.n = parsed;
      if (/[*＊]|样本不足|^[<＜]\s*5$/.test(clean(cell)) || (parsed >= 0 && parsed < 5)
        || (Number.isFinite(sample.n) && sample.n >= 0 && sample.n < 5)) {
        sample.low_sample = true;
      }
      return sample;
    });
    return { ...data, categories };
  }

  function pctCell(value) {
    let [, pctText, countText] = value.match(pctFirst) || [];
    if (pctText == null) [, countText, pctText] = value.match(countFirst) || [];
    const pct = chartNumericValue(pctText);
    const count = chartNumericValue(countText);
    return pct >= 0 && pct <= 100 ? [pct, Number.isFinite(count) ? count : null] : [null, null];
  }

  function legacyItem(table, index) {
    const { heading, headers } = table;
    const rows = table.rows.filter(row => row[0] && !totalLabel.test(row[0]));
    if (same(headers, actionHeaders)) return null;
    const pctIndex = headers.length === 2 && overallHeader.test(headers[1]) ? 1
      : headers.findIndex((label, i) => i > 0 && /占比|比例|百分比|^[%％]$/.test(label));
    const countIndex = headers.findIndex((label, i) => i > 0 && countHeader.test(label));
    const data = { title: heading };
    // Metric rows also identify older comparisons whose first header uses another label.
    const meanRow = rows.find(row => meanLabel.test(row[0]));
    const meanIndex = headers.findIndex((label, index) => index > 0 && meanLabel.test(label));
    const entries = meanRow ? headers.slice(1).map((label, i) => {
      const col = i + 1;
      return { label, col, mean: chartNumericValue(meanRow[col]?.match(scoreCell)?.[1]) };
    }).filter(({ label, mean }) => label && Number.isFinite(mean)) : [];
    let choices = [];
    if (entries.length >= 2) {
      data.categories = entries.map(({ label, mean }) => ({ label, value: mean }));
      data.unit = '分';
      const top2Row = rows.find(row => /好评|高分|top[\s-]*2\b|\d+\s*[-–—~至]\s*\d+\s*分/i.test(row[0]));
      if (top2Row) {
        const band = top2Row[0].match(/\d+\s*[-–—~至]\s*(\d+)\s*分/);
        let top1Row = rows.find(row => /^(?:满分|最高分|top[\s-]*1\b)/i.test(row[0]));
        if (!top1Row && band) {
          const topScore = new RegExp(String.raw`^${band[1]}\s*分(?:占比|比例|$)`);
          top1Row = rows.find(row => topScore.test(row[0]));
        }
        if (top1Row === top2Row) top1Row = undefined;
        const kpiRows = entries.map(({ label, col, mean }) => {
          const [top2_pct] = pctCell(top2Row[col] || '');
          const [top1] = pctCell(top1Row?.[col] || '');
          return { label, mean, top2_pct, top1_pct: top1 != null && top1 <= top2_pct ? top1 : null };
        });
        if (kpiRows.every(row => row.top2_pct != null)) {
          data.kpi_rows = kpiRows;
          data.top2_label = top2Row[0];
          data.top1_label = top1Row?.[0] || '';
          choices.push(['mean_top2_bar', '均值与好评对比'], ['grouped_bar', '分组柱状图']);
        }
      }
      choices.push(['horizontal_bar', '横向条形图'], ['vertical_bar', '纵向柱状图']);
    } else if (meanIndex > 0 && headers.slice(1).some(label => sampleLabel.test(label))) {
      data.categories = rows.map(row => ({ label: row[0], value: chartNumericValue(row[meanIndex]?.match(scoreCell)?.[1]) }))
        .filter(row => Number.isFinite(row.value));
      if (data.categories.length < (headers[0] === '量表题目' ? 1 : 2)) return null;
      data.unit = '分';
      choices = [['horizontal_bar', '横向条形图'], ['vertical_bar', '纵向柱状图']];
    } else if (rows.length < (table.noteNode ? 1 : 2)) {
      return null;
    } else if ((categoryHeader.test(headers[0]) || /^(?:选项|取值|分值|分数|画像|答案|类别)/.test(headers[0]))
      && (pctIndex > 0 || countIndex > 0)) {
      const categories = rows.map(row => {
        const [pct, embeddedCount] = pctIndex > 0 ? pctCell(row[pctIndex] || '') : [null, null];
        const raw = row[countIndex] || '';
        const parsed = chartNumericValue(raw.match(sampleCell)?.[1]);
        const count = countIndex > 0 ? (Number.isInteger(parsed) && parsed >= 0 ? parsed : null) : embeddedCount;
        return { label: row[0], pct, count };
      });
      if (!categories.every(row => (pctIndex > 0 ? row.pct != null : row.count != null))) return null;
      data.categories = categories;
      data.unit = pctIndex > 0 ? '%' : headers[countIndex];
      choices = [['horizontal_bar', '横向条形图'], ['vertical_bar', '纵向柱状图']];
    } else {
      const cols = headers.map((label, i) => i > 0 && !sampleLabel.test(label) ? i : -1).filter(i => i > 0);
      const metrics = rows.map(row => cols.map(i => pctCell(row[i] || '')));
      if (cols.length < 2 || metrics.some(row => row.some(([pct]) => pct == null))) return null;
      const values = metrics.map(row => row.map(([pct]) => pct));
      data.matrix = { rows: rows.map(row => row[0]), cols: cols.map(i => headers[i]), values,
        counts: metrics.map(row => row.map(([, count]) => count)) };
      choices = [['grouped_bar', '分组柱状图'], ['heatmap', '热力图']];
      const into = table.node.previousElementSibling;
      if (headers[0] !== '选项' && !headers.some((header, i) => i > 0 && totalLabel.test(header))
        && !/多选|可复选|选择人数/.test(heading + (into?.tagName === 'P' ? clean(into) : ''))
        && values.every(row => Math.abs(row.reduce((sum, pct) => sum + pct, 0) - 100) <= Math.min(5, Math.max(0.5, 0.5 * row.length)))) {
        choices.unshift(['stacked_bar_100', '百分比堆叠图']);
      }
    }
    return { block_id: `legacy-${index}-${heading}`, data, recommended: choices.map(([type, label]) => ({ type, label })) };
  }

  function wrapPngText(ctx, value, maxWidth) {
    const lines = [];
    let line = '';
    for (const character of value) {
      if (line && ctx.measureText(line + character).width > maxWidth) {
        lines.push(line.trimEnd());
        line = '';
      }
      line = line ? line + character : character.trimStart();
    }
    if (line) lines.push(line.trimEnd());
    return lines;
  }

  function roundedRect(ctx, x, y, width, height, radius) {
    const right = x + width;
    const bottom = y + height;
    ctx.beginPath();
    ctx.moveTo(x + radius, y);
    ctx.arcTo(right, y, right, bottom, radius);
    ctx.arcTo(right, bottom, x, bottom, radius);
    ctx.arcTo(x, bottom, x, y, radius);
    ctx.arcTo(x, y, right, y, radius);
    ctx.closePath();
  }

  function drawPngBoxKey(ctx, key, resolveColors, x, y, width) {
    ctx.fillStyle = resolveColors(GRID);
    ctx.fillRect(x, y, width, 1);
    const center = y + 17;
    for (const entry of key.children) {
      switch (entry.className) {
        case 'report-chart-key-box':
          ctx.strokeStyle = resolveColors(ACCENT);
          ctx.fillStyle = resolveColors('var(--accent-soft)');
          roundedRect(ctx, x + 0.5, center - 3.5, 8, 7, 2);
          ctx.fill();
          ctx.stroke();
          break;
        case 'report-chart-key-median':
          ctx.fillStyle = resolveColors(INK);
          ctx.fillRect(x, center - 1, 9, 2);
          break;
        case 'report-chart-key-mean':
          ctx.fillStyle = resolveColors(MEAN);
          ctx.beginPath();
          ctx.moveTo(x + 4.5, center - 4);
          ctx.lineTo(x + 8.5, center);
          ctx.lineTo(x + 4.5, center + 4);
          ctx.lineTo(x + 0.5, center);
          ctx.fill();
          break;
        case 'report-chart-key-outlier':
          ctx.strokeStyle = resolveColors(OUTLIER);
          ctx.beginPath();
          ctx.arc(x + 4.5, center, 3.5, 0, Math.PI * 2);
          ctx.stroke();
          break;
      }
      const label = clean(entry);
      ctx.fillStyle = resolveColors(MUTED);
      ctx.fillText(label, x + 14, center);
      x += ctx.measureText(label).width + 27;
    }
  }

  async function renderCardPng(card, svg) {
    const svgWidth = Number(svg.getAttribute('width'));
    const svgHeight = Number(svg.getAttribute('height'));
    const png = document.createElement('canvas');
    const ctx = png.getContext('2d');
    if (!ctx) throw new Error('Canvas unavailable');
    const theme = getComputedStyle(svg);
    const resolveColors = value => value.replace(/var\((--[\w-]+)\)/g, (_, name) => theme.getPropertyValue(name).trim());
    const fontFamily = theme.fontFamily || 'sans-serif';
    const titleFont = `600 12px ${fontFamily}`;
    const detailFont = `400 12px ${fontFamily}`;
    const title = clean(card.querySelector('.report-chart-title'));
    const subtitle = clean(card.querySelector('.report-chart-subtitle'));
    const key = card.querySelector('.report-chart-key');
    const showKey = !key.hidden && key.getClientRects().length > 0 && getComputedStyle(key).visibility === 'visible';
    const lowKey = card.querySelector('.report-chart-low-key');
    const rollupKey = card.querySelector('.report-chart-rollup-note');
    const insetX = 15, insetY = 13; // Card padding plus the 1px border.
    const lineHeight = 18;
    const keyTextInset = 21;

    ctx.font = detailFont;
    const lowKeyLines = lowKey.hidden ? [] : wrapPngText(ctx, clean(lowKey), svgWidth - keyTextInset);
    const lowKeyHeight = lowKeyLines.length ? 8 + lineHeight * lowKeyLines.length : 0;
    const rollupLines = rollupKey.hidden ? [] : wrapPngText(ctx, clean(rollupKey), svgWidth);
    const rollupHeight = rollupLines.length ? 8 + lineHeight * rollupLines.length : 0;
    const subtitleWidth = ctx.measureText(subtitle).width;
    const subtitleLines = wrapPngText(ctx, subtitle, svgWidth);
    ctx.font = titleFont;
    const titleLines = wrapPngText(ctx, title, svgWidth);
    const titleHeight = titleLines.length * lineHeight;
    const sharedRow = titleLines.length === 1 && subtitleLines.length === 1 &&
      ctx.measureText(titleLines[0]).width + 10 + subtitleWidth <= svgWidth;
    const subtitleOffset = subtitleLines.length && !sharedRow && titleHeight ? titleHeight + 6 : 0;
    const chartY = insetY + Math.max(titleHeight, subtitleOffset + subtitleLines.length * lineHeight) + 8;
    const width = svgWidth + insetX * 2;
    const footerY = chartY + svgHeight + (showKey ? 26 : 0);
    const height = footerY + lowKeyHeight + rollupHeight + insetY;
    // Keep the complete card within the browser canvas size and area limits.
    const scale = Math.min(2, 16384 / Math.max(width, height), Math.sqrt(32e6 / (width * height)));
    png.width = Math.floor(width * scale);
    png.height = Math.floor(height * scale);
    ctx.scale(png.width / width, png.height / height);
    ctx.fillStyle = resolveColors(SURFACE);
    ctx.strokeStyle = resolveColors(GRID);
    roundedRect(ctx, 0.5, 0.5, width - 1, height - 1, 12);
    ctx.fill();
    ctx.stroke();

    const firstLineY = insetY + lineHeight / 2;
    ctx.textBaseline = 'middle';
    ctx.font = titleFont;
    ctx.fillStyle = resolveColors(INK);
    titleLines.forEach((line, index) => ctx.fillText(line, insetX, firstLineY + index * lineHeight));
    ctx.font = detailFont;
    ctx.fillStyle = resolveColors(MUTED);
    const subtitleX = sharedRow ? insetX + svgWidth - subtitleWidth : insetX;
    subtitleLines.forEach((line, index) => ctx.fillText(line, subtitleX, firstLineY + subtitleOffset + index * lineHeight));
    if (showKey) drawPngBoxKey(ctx, key, resolveColors, insetX, chartY + svgHeight, svgWidth);
    if (lowKeyHeight) {
      const keyY = footerY;
      ctx.fillStyle = resolveColors(GRID);
      ctx.fillRect(insetX, keyY, svgWidth, 1);
      ctx.save();
      roundedRect(ctx, insetX + 0.5, keyY + 12, 13, 10, 2);
      ctx.fillStyle = resolveColors(LOW_FILL);
      ctx.fill();
      ctx.strokeStyle = resolveColors(LOW_BORDER);
      ctx.setLineDash([4, 3]);
      ctx.stroke();
      ctx.clip();
      ctx.strokeStyle = resolveColors(LOW_STRIPE);
      ctx.setLineDash([]);
      ctx.beginPath();
      for (let dx = -10; dx < 14; dx += 4) {
        ctx.moveTo(insetX + dx, keyY + 12);
        ctx.lineTo(insetX + dx + 10, keyY + 22);
      }
      ctx.stroke();
      ctx.restore();
      ctx.fillStyle = resolveColors(MUTED);
      lowKeyLines.forEach((line, i) => ctx.fillText(line, insetX + keyTextInset, keyY + 17 + i * lineHeight));
    }
    if (rollupHeight) {
      const y = footerY + lowKeyHeight;
      ctx.fillStyle = resolveColors(GRID);
      ctx.fillRect(insetX, y, svgWidth, 1);
      ctx.fillStyle = resolveColors(MUTED);
      rollupLines.forEach((line, i) => ctx.fillText(line, insetX, y + 17 + i * lineHeight));
    }

    const clone = svg.cloneNode(true);
    clone.style.cssText = 'display:block';
    clone.setAttribute('font-family', fontFamily);
    const raw = resolveColors(new XMLSerializer().serializeToString(clone));
    const url = URL.createObjectURL(new Blob([raw], { type: 'image/svg+xml;charset=utf-8' }));
    try {
      const image = new Image();
      image.src = url;
      await image.decode();
      ctx.drawImage(image, insetX, chartY, svgWidth, svgHeight);
      const blob = await new Promise(resolve => png.toBlob(resolve, 'image/png'));
      if (!blob) throw new Error('PNG unavailable');
      return blob;
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  async function copyOrDownload(png, filename) {
    const clipboard = navigator.clipboard;
    if (typeof clipboard?.write === 'function' && typeof ClipboardItem !== 'undefined') {
      // Start the write during the click, while the browser still grants user activation.
      await clipboard.write([new ClipboardItem({ 'image/png': png })]);
      return true;
    }
    const pngUrl = URL.createObjectURL(await png);
    const link = element('a');
    link.href = pngUrl;
    link.download = filename.replace(/[<>:"/\\|?*\u0000-\u001f]/g, '-').slice(0, 110) + '.png';
    document.body.append(link);
    try {
      link.click();
    } finally {
      link.remove();
      setTimeout(() => URL.revokeObjectURL(pngUrl), 1000);
    }
    return false;
  }

  function mount(table, item, key, compact) {
    const rollup = table.rollup;
    const savedNote = compact ? '' : rollupNotePattern.test(item.data?.category_rollup_note) ? item.data.category_rollup_note
      : item.data?.categories?.some(row => row.rolled_up) ? ROLLUP_NOTICE + ROLLUP_SUFFIX : '';
    const note = clean(table.noteNode) || rollup?.note || savedNote;
    const choices = item.recommended.filter(choice => Object.hasOwn(renders, choice.type)).slice(0, note ? 4 : 3);
    if (!choices.length || !item.data) return null;
    const original = originalTableContainer(table.node);
    let data = withTableSamples(table.node, item.data);
    if (note && data.unit === '%' && data.categories?.length) {
      let categories = data.categories;
      if (rollup && !savedNote) {
        const options = table.rows.flatMap((row, i) => totalLabel.test(row[0]) ? [] : [i]);
        categories = categories.filter((row, i) => !rollup.omitted.has(options[i])).concat(rollup.category);
      } else if (!categories.some(row => row.rolled_up)) {
        categories = categories.map((row, i) => i === categories.length - 1 ? { ...row, rolled_up: true } : row);
      }
      data = { ...data, categories };
      const views = [...categoryViews];
      const total = categories.reduce((sum, row) => sum + row.pct, 0);
      if (!savedNote && categories.length >= 2 && categories.length <= 6 && total >= 95 && total <= 105
        && !overallHeader.test(table.headers[1]) && !/多选|可复选|选择人数|多值画像/.test(`${table.heading} ${table.caption} ${table.headers.join(' ')}`)) {
        views.push(['donut', '环形图']);
      }
      for (const [type, label] of views) {
        if (!choices.some(choice => choice.type === type)) choices.push({ type, label });
      }
    }
    const hasLow = data.categories?.some(row => row.low_sample === true);
    const originalNote = applyTableRollup(table, savedNote);
    const block = element('div', 'report-chart-block');
    const tools = element('div', 'report-chart-tools');
    const group = element('div', 'report-chart-switch');
    group.setAttribute('role', 'group');
    group.setAttribute('aria-label', `${item.data.title || '统计表'}视图切换`);
    const button = (label, className) => {
      const control = element('button', className, label);
      control.type = 'button';
      return control;
    };
    const png = button('复制图片', 'report-chart-download');
    const card = element('div', 'report-chart-card');
    const details = element('div', 'report-chart-caption');
    const title = element('span', 'report-chart-title');
    const subtitle = element('span', 'report-chart-subtitle');
    const plot = element('div', 'report-chart-plot');
    const tooltip = element('div', 'report-chart-tooltip');
    const boxKey = element('div', 'report-chart-key');
    const lowKey = element('div', 'report-chart-low-key', LOW_LEGEND);
    const rollupKey = element('div', 'report-chart-rollup-note', note);
    for (const [kind, label] of [
      ['box', '箱体 · 中间 50%'], ['median', '横线 · 中位数'],
      ['mean', '菱形 · 均值'], ['outlier', '红圈 · 离群值'],
    ]) boxKey.append(element('span', `report-chart-key-${kind}`, label));
    const status = element('span', 'report-chart-status');
    status.setAttribute('role', 'status');
    const originalPanel = element('div', 'report-chart-original');
    details.append(title, subtitle);
    card.append(details, plot, tooltip, boxKey, lowKey, rollupKey);
    tools.append(group, png);
    block.append(tools, card, originalPanel, status);
    original.before(block);
    originalPanel.append(original);
    if (originalNote) {
      originalNote.classList.add('report-chart-rollup-note');
      originalPanel.append(originalNote);
    }
    let current;
    let lastWidth;
    let copying = false;
    let copiedTimer;
    let viewRevision = 0;

    const resetCopyButton = () => {
      clearTimeout(copiedTimer);
      png.textContent = '复制图片';
      png.classList.remove('is-copied');
    };
    const clearCopyFeedback = () => {
      viewRevision += 1;
      resetCopyButton();
      status.textContent = '';
    };

    const reveal = value => {
      tooltip.textContent = value;
      tooltip.hidden = !value;
    };
    const redraw = () => {
      if (!current || current.type === 'table' || !block.isConnected) return;
      const minimum = compact ? 340 : 520;
      const width = Math.max(minimum, Math.min(760, Math.floor(plot.clientWidth || minimum)));
      if (width === lastWidth) return;
      try {
        const label = [data.title, current.label].filter(Boolean).join(' · ');
        plot.replaceChildren(renders[current.type](width, data, label, reveal));
        lastWidth = width;
      } catch (error) {
        console.warn('[report-charts] Chart could not be rendered', error);
        select('table', false);
        status.textContent = '图表暂时无法显示，已打开原表格。';
      }
    };
    const buttons = new Map();
    function select(type, persist) {
      const choice = choices.find(entry => entry.type === type);
      current = choice || { type: 'table' };
      for (const [id, control] of buttons) control.setAttribute('aria-pressed', String(id === current.type));
      card.hidden = !choice;
      originalPanel.hidden = Boolean(choice);
      boxKey.hidden = choice?.type !== 'boxplot';
      lowKey.hidden = !hasLow || !supportsLowSample(choice?.type);
      rollupKey.hidden = !note;
      png.disabled = !choice || copying;
      clearCopyFeedback();
      reveal('');
      lastWidth = null;
      if (choice) {
        const n = data.n_label ? ` · ${data.n_label}` : '';
        title.textContent = [data.title, choice.label].filter(Boolean).join(' · ') + n;
        subtitle.textContent = choice.subtitle || '';
        redraw();
      }
      if (persist && current.type === type) {
        try { localStorage.setItem(key, type); } catch {}
      }
    }
    for (const { type, label } of [...choices, { type: 'table', label: '原表格' }]) {
      if (type === 'table') group.append(element('span', 'report-chart-divider'));
      const control = button(label, 'report-chart-tab');
      control.addEventListener('click', () => select(type, true));
      buttons.set(type, control);
      group.append(control);
    }
    png.addEventListener('click', async () => {
      const svg = plot.querySelector('svg');
      if (!svg || png.disabled) return;
      const revision = viewRevision;
      const isCurrent = () => revision === viewRevision && block.isConnected;
      resetCopyButton();
      status.textContent = '';
      copying = true;
      png.disabled = true;
      png.textContent = '复制中…';
      try {
        const image = renderCardPng(card, svg);
        const [copied] = await Promise.all([copyOrDownload(image, `${item.data.title || '统计表'}-${current.label}`), image]);
        if (!isCurrent()) return;
        if (copied) {
          png.textContent = '已复制';
          png.classList.add('is-copied');
          copiedTimer = setTimeout(resetCopyButton, 1800);
          status.textContent = '图片已复制到剪贴板。';
        } else {
          status.textContent = '当前环境不支持剪贴板写入图片，已改为下载 PNG。';
        }
      } catch {
        if (isCurrent()) status.textContent = '复制图片失败，可以再试一次。';
      } finally {
        copying = false;
        png.disabled = current.type === 'table';
        if (png.textContent === '复制中…') resetCopyButton();
      }
    });
    let preferred;
    try { preferred = localStorage.getItem(key); } catch {}
    select(buttons.has(preferred) ? preferred : choices[0].type, false);
    return { plot, redraw, clearCopyFeedback };
  }

  function dispose(content) {
    if (!content) return;
    cleanups.get(content)?.();
    cleanups.delete(content);
  }

  function enhance(content, ctx = {}, reportId = '') {
    if (!content) return;
    dispose(content);
    if (['comment', 'interview', 'annotate'].includes(ctx.mode)) return;
    let heading = '';
    const tables = [];
    for (const node of content.querySelectorAll('h1,h2,h3,h4,h5,h6,table')) {
      if (node.tagName !== 'TABLE') {
        heading = clean(node);
        continue;
      }
      const headers = [...node.querySelectorAll('thead th')].map(clean);
      const rows = [...node.querySelectorAll('tbody tr')].map(row => [...row.cells].map(originalCellText));
      const original = originalTableContainer(node);
      const preceding = original.previousElementSibling;
      const caption = preceding?.tagName === 'P' ? clean(preceding) : '';
      const following = original.nextElementSibling;
      const table = { node, heading, headers, rows, caption, signature: rowSignature(rows) };
      if (ctx.qaMessageIndex == null && !node.closest('.report-chart-block')) {
        if (rollupNotePattern.test(clean(following))) table.noteNode = following;
        else table.rollup = categoryRollup(table);
      }
      tables.push(table);
    }
    const matched = new Set();
    const mounted = new Map();
    const apply = (table, item) => {
      if (!item || !table || table.node.closest('.report-chart-block') || matched.has(table.node)) return;
      const scope = ctx.qaMessageIndex == null ? '' : `:qa-${ctx.qaMessageIndex}`;
      const key = `survey_report_chart_pref:${reportId || ctx.id || 'session'}:v${ctx.selectedVersion || ctx.activeVersion || 1}${scope}:${item.block_id}`;
      const result = mount(table, item, key, Boolean(scope));
      if (result) {
        matched.add(table.node);
        mounted.set(result.plot, result);
      }
    };
    if (ctx.reportCharts == null) {
      tables.forEach((table, index) => apply(table, legacyItem(table, index)));
    } else {
      for (const item of ctx.reportCharts.items || []) {
        if (!Array.isArray(item?.recommended)) continue;
        const matches = table => table && table.heading === item.heading && same(table.headers, item.headers || [])
          && (!item.row_signature || item.row_signature === table.signature);
        const atIndex = tables[item.table_index];
        if (matches(atIndex)) {
          apply(atIndex, item);
        } else {
          // A shifted index is recoverable only when the table match is unique.
          const candidates = tables.filter(matches);
          if (candidates.length === 1) apply(candidates[0], item);
        }
      }
    }
    for (const table of tables) {
      if (table.rollup && !matched.has(table.node)) {
        originalTableContainer(table.node).after(applyTableRollup(table));
      }
    }
    if (!mounted.size) return;
    let observer;
    let resizeTimer;
    if (typeof ResizeObserver === 'function') {
      const pending = new Set();
      observer = new ResizeObserver(entries => {
        entries.forEach(({ target }) => pending.add(target));
        clearTimeout(resizeTimer);
        resizeTimer = setTimeout(() => {
          pending.forEach(target => mounted.get(target)?.redraw());
          pending.clear();
        }, 80);
      });
      for (const target of mounted.keys()) observer.observe(target);
    }
    cleanups.set(content, () => {
      observer?.disconnect();
      clearTimeout(resizeTimer);
      mounted.forEach(chart => chart.clearCopyFeedback());
    });
  }

  window.ReportCharts = { enhance, dispose };
})();
