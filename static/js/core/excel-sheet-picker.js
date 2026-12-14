'use strict';

function createExcelSheetPicker(container, { endpoint, onStateChange }) {
  let currentFile = null;
  let pending = null;
  let status = 'idle';
  let sheets = [];
  let sheetName = null;

  function element(tag, className, text) {
    const node = document.createElement(tag);
    node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function show(content, hidden = false) {
    container.replaceChildren(...content);
    container.hidden = hidden;
    onStateChange();
  }

  async function setFile(file, { retry = false } = {}) {
    const xlsx = /\.xlsx$/i.test(file?.name || '') ? file : null;
    if (currentFile === xlsx && !retry) return;
    pending?.abort();
    pending = null;
    currentFile = xlsx;
    sheets = [];
    sheetName = null;

    if (!xlsx) {
      status = 'idle';
      show([], true);
      return;
    }

    const request = new AbortController();
    pending = request;
    status = 'loading';
    const progress = element('p', 'excel-sheet-status', '正在读取 Excel 工作表…');
    progress.setAttribute('role', 'status');
    show([progress]);

    try {
      const body = new FormData();
      body.append('file', xlsx);
      const response = await fetch(endpoint, { method: 'POST', body, signal: request.signal });
      const data = await response.json();
      if (pending !== request) return;
      if (!response.ok || !Array.isArray(data.sheets)) {
        throw new Error(typeof data.detail === 'string' ? data.detail : '无法读取工作表，请重试');
      }
      sheets = data.sheets;
      const defaultName = sheets.find(sheet => sheet.name === data.default_sheet)?.name;
      sheetName = sheets.length > 1
        ? (defaultName ?? sheets[0].name)
        : (sheets[0] && !sheets[0].is_active ? sheets[0].name : null);
      status = 'ready';
      if (sheets.length < 2) show([], true);
      else show([renderChoices(data.recommended_sheet)]);
    } catch (error) {
      if (pending !== request) return;
      status = 'error';
      const message = element('p', 'excel-sheet-status', '读取工作表失败：' + error.message);
      message.setAttribute('role', 'alert');
      const retryButton = element('button', 'btn btn--ghost', '重新读取');
      retryButton.type = 'button';
      retryButton.addEventListener('click', () => setFile(xlsx, { retry: true }));
      show([message, retryButton]);
    } finally {
      if (pending === request) pending = null;
    }
  }

  function renderChoices(recommendedSheet) {
    const fieldset = element('fieldset', 'excel-sheet-choices');
    const legend = element('legend', 'excel-sheet-title',
      `检测到该 Excel 包含 ${sheets.length} 个工作表，请选择要分析的目标 Sheet`);
    const list = element('div', 'excel-sheet-list');
    for (const sheet of sheets) {
      const choice = element('label', 'excel-sheet-choice');
      const radio = document.createElement('input');
      radio.type = 'radio';
      radio.name = container.id + '-sheet';
      radio.value = sheet.name;
      radio.checked = sheet.name === sheetName;
      radio.addEventListener('change', () => { if (radio.checked) sheetName = radio.value; });

      const detail = element('span', 'excel-sheet-detail');
      const title = element('span', 'excel-sheet-label');
      title.append(element('strong', '', sheet.name));
      if (sheet.row_count < 2) {
        title.append(element('span', 'excel-sheet-warning', '无有效数据行'));
      } else if (sheet.name === recommendedSheet) {
        title.append(element('span', 'excel-sheet-recommended', '推荐 · 样本最多'));
      }
      detail.append(title, element('small', '', `${sheet.row_count} 行 × ${sheet.col_count} 列`));
      if (sheet.headers_preview.length) {
        detail.append(element('small', 'excel-sheet-headers', '表头：' + sheet.headers_preview.join(' · ')));
      }
      choice.append(radio, detail);
      list.append(choice);
    }
    fieldset.append(legend, list);
    return fieldset;
  }

  return {
    setFile,
    get status() { return status; },
    get hasChoices() { return sheets.length > 1; },
    get sheetName() { return sheetName; },
  };
}
