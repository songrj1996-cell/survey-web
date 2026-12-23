// Keep the editable document independent of the preview's links, charts and audit decorations.
window.ReportEditor = (() => {
  'use strict';

  const originals = new WeakMap();
  const marker = /^(\s*)([-*+]|\d{1,9}[.)])[ \t]+(.*)$/;
  const coreStart = /^\s*<!--\s*CORE_START\s*-->\s*$/;
  const coreEnd = /^\s*<!--\s*CORE_END\s*-->\s*$/;
  const blockTags = /^(H[1-6]|P|DIV|BLOCKQUOTE|UL|OL|LI|TABLE|PRE|HR|SECTION)$/;

  function element(parent, tag) {
    const node = parent.ownerDocument.createElement(tag);
    parent.append(node);
    return node;
  }

  // Only construct known elements. Never assign report or clipboard text to innerHTML.
  function inline(parent, text) {
    const entities = {amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'", nbsp: '\u00a0'};
    const addText = value => {
      if (value) parent.append(value.replace(/&(amp|lt|gt|quot|#39|nbsp);/g, (_, key) => entities[key]));
    };
    const pattern = /<br\s*\/?>|(\*\*|__)(?!\s)(.+?)(?<!\s)\1|<(u|strong|b|em)>(.+?)<\/\3>|(?<!\*)\*(?![\s*])(.+?)(?<!\s)\*(?!\*)/gi;
    let offset = 0;
    for (const match of text.matchAll(pattern)) {
      addText(text.slice(offset, match.index));
      const [, bold, body, tag, htmlBody, emphasis] = match;
      if (bold || tag || emphasis) {
        inline(element(parent, tag || (bold ? 'strong' : 'em')), body || htmlBody || emphasis);
      } else {
        element(parent, 'br');
      }
      offset = match.index + match[0].length;
    }
    addText(text.slice(offset));
  }

  function cells(line) {
    const text = line.trim();
    const fields = [''];
    for (let i = 0; i < text.length; i++) {
      if (text[i] === '\\' && /[\\|]/.test(text[i + 1])) {
        fields[fields.length - 1] += '\\' + text[++i];
      } else if (text[i] === '|') {
        fields.push('');
      } else {
        fields[fields.length - 1] += text[i];
      }
    }
    if (fields.length === 1) return [];
    if (!fields[0]) fields.shift();
    if (!fields.at(-1)) fields.pop();
    return fields.map(field => field.trim());
  }

  function readTable(parent, lines, i) {
    const head = cells(lines[i]);
    const rules = cells(lines[i + 1] || '');
    if (!head.length || head.length !== rules.length || !rules.every(rule => /^:?-+:?$/.test(rule))) return i;
    const table = element(parent, 'table');
    const thead = element(table, 'thead');
    const tbody = element(table, 'tbody');
    function row(group, values, tag) {
      const tr = element(group, 'tr');
      for (let k = 0; k < Math.max(values.length, head.length); k++) {
        const cell = element(tr, tag);
        const rule = rules[k] || '';
        if (rule.startsWith(':')) cell.align = rule.endsWith(':') ? 'center' : 'left';
        else if (rule.endsWith(':')) cell.align = 'right';
        const raw = values[k] || '';
        inline(cell, raw.replace(/\\([\\|])/g, '$1'));
        originals.set(cell, {html: cell.outerHTML, raw});
      }
    }
    row(thead, head, 'th');
    i += 2;
    while (i < lines.length) {
      const values = cells(lines[i]);
      if (!values.length) break;
      row(tbody, values, 'td');
      i++;
    }
    return i;
  }

  function readList(parent, lines, i, first) {
    const ordered = /^\d/.test(first[2]);
    const list = element(parent, ordered ? 'ol' : 'ul');
    if (ordered) list.start = parseInt(first[2], 10);
    while (i < lines.length) {
      const item = lines[i].match(marker);
      if (!item || item[1] !== first[1] || /^\d/.test(item[2]) !== ordered) break;
      const li = element(list, 'li');
      inline(li, item[3]);
      i++;
      const children = [];
      const width = item[1].length + item[2].length + 1;
      while (i < lines.length && lines[i].trim() && lines[i].search(/\S/) > item[1].length) {
        children.push(lines[i].slice(Math.min(width, lines[i].search(/\S/))));
        i++;
      }
      if (children.length) readBlocks(li, children);
    }
    return i;
  }

  function readBlocks(parent, lines) {
    let previousEnd = 0;
    for (let i = 0; i < lines.length;) {
      const start = i;
      const line = lines[i];
      if (!line.trim()) { i++; continue; }
      const heading = line.match(/^\s*(#{1,6})[ \t]+(.*)$/);
      const list = line.match(marker);
      const fence = line.match(/^\s*(\x60{3,}|~{3,})/);
      const end = coreStart.test(line) ? lines.findIndex((row, index) => index > i && coreEnd.test(row)) : -1;
      if (end >= 0) {
        const section = element(parent, 'section');
        section.dataset.reportCore = '';
        readBlocks(section, lines.slice(i + 1, end));
        i = end + 1;
      } else if (fence) {
        const pre = element(parent, 'pre');
        i++;
        while (i < lines.length && !lines[i].trim().startsWith(fence[1])) i++;
        pre.textContent = lines.slice(start + 1, i).join('\n');
        if (i < lines.length) i++;
      } else if (heading) {
        inline(element(parent, 'h' + heading[1].length), heading[2]);
        i++;
      } else if (/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
        element(parent, 'hr');
        i++;
      } else if (/^\s*>/.test(line)) {
        const quote = [];
        while (i < lines.length && /^\s*>/.test(lines[i])) quote.push(lines[i++].replace(/^\s*> ?/, ''));
        readBlocks(element(parent, 'blockquote'), quote);
      } else if (list) {
        i = readList(parent, lines, i, list);
      } else {
        if (line.includes('|')) i = readTable(parent, lines, i);
        if (i === start) {
          inline(element(parent, 'p'), line);
          i++;
        }
      }
      // Use the exact source for untouched blocks, including unsupported Markdown.
      const node = parent.lastElementChild;
      originals.set(node, {
        html: node.outerHTML, raw: lines.slice(start, i).join('\n'),
        gap: '\n'.repeat(start - previousEnd + 1),
      });
      previousEnd = i;
    }
  }

  function richText(node) {
    if (node.nodeType === 3) return node.nodeValue.replace(/\u00a0/g, ' ').replace(/</g, '&lt;');
    if (node.nodeType !== 1) return '';
    if (node.tagName === 'BR') return '\n';
    const inner = Array.from(node.childNodes, richText).join('');
    if (!inner.trim()) return inner;
    const bold = /^(STRONG|B)$/.test(node.tagName) || /^(bold|[6-9]00)$/.test(node.style.fontWeight);
    const wrap = bold ? '**' : /^(EM|I)$/.test(node.tagName) ? '*' : '';
    if (wrap) return inner.replace(/^(\s*)([\s\S]*?)(\s*)$/, (_, left, text, right) => left + wrap + text + wrap + right);
    return node.tagName === 'U' ? '<u>' + inner + '</u>' : inner;
  }

  function writeTable(table) {
    const rows = Array.from(table.rows);
    if (!rows.length) return '';
    const width = Math.max(...rows.map(row => row.cells.length));
    const rowText = values => '| ' + values.join(' | ') + ' |';
    const result = rows.map(row => rowText(Array.from({length: width}, (_, i) => {
      const cell = row.cells[i];
      if (!cell) return '';
      const original = originals.get(cell);
      if (original?.html === cell.outerHTML) return original.raw;
      const text = writeBlocks(cell, '\n');
      return text.replace(/\\/g, '\\\\').replace(/\|/g, '\\|').replace(/\n/g, '<br>');
    })));
    const rules = {left: ':---', center: ':---:', right: '---:'};
    result.splice(1, 0, rowText(Array.from({length: width}, (_, i) => rules[rows[0].cells[i]?.align] || '---')));
    return result.join('\n');
  }

  function writeBlock(node) {
    const original = originals.get(node);
    if (original?.html === node.outerHTML) return original.raw;
    const tag = node.tagName;
    if (tag === 'HR') return '---';
    if (tag === 'TABLE') return writeTable(node);
    if (tag === 'PRE') {
      const fence = original?.raw.split('\n')[0] || '~~~';
      return [fence, node.textContent, fence.match(/^\s*(\x60+|~+)/)[1]].join('\n');
    }
    if (tag === 'UL' || tag === 'OL') {
      let order = node.start;
      return Array.from(node.children, item => {
        // Native indent sometimes places a nested list next to its parent li.
        if (item.tagName !== 'LI') return writeBlock(item).replace(/^/gm, '    ');
        const prefix = tag === 'OL' ? order++ + '. ' : '- ';
        return prefix + writeBlocks(item, '\n').replace(/\n/g, '\n' + ' '.repeat(prefix.length));
      }).join('\n');
    }
    const body = writeBlocks(node, '\n');
    if (/^H[1-6]$/.test(tag)) return body.replace(/^(?=\S)/gm, '#'.repeat(Number(tag[1])) + ' ');
    if (tag === 'BLOCKQUOTE') return body.replace(/^/gm, '> ');
    if (node.hasAttribute('data-report-core')) {
      const source = original?.raw.split('\n');
      return [source?.[0] || '<!--CORE_START-->', body, source?.at(-1) || '<!--CORE_END-->'].join('\n');
    }
    return body;
  }

  function writeBlocks(root, separator = '\n\n') {
    let output = '', pending = '';
    function append(text, gap = separator) {
      if (text.trim()) output += (output ? gap : '') + text;
    }
    for (const child of root.childNodes) {
      if (!blockTags.test(child.tagName)) {
        pending += richText(child);
        continue;
      }
      append(pending);
      pending = '';
      append(writeBlock(child), originals.get(child)?.gap);
    }
    append(pending);
    return output.trim();
  }

  function plainText(clipboardData) {
    return (clipboardData?.getData('text/plain') || '').replace(/\r\n?|\u2028|\u2029/g, '\n').replace(/\0/g, '');
  }

  function mount(surface, toolbar, markdown) {
    const doc = surface.ownerDocument;
    const style = toolbar.querySelector('select[data-style]');
    const buttons = toolbar.querySelectorAll('button[data-format]');
    const source = String(markdown || '');
    const controller = new AbortController();
    const on = (el, type, fn) => el.addEventListener(type, fn, {signal: controller.signal});
    surface.replaceChildren();
    surface.contentEditable = 'true';
    const lines = source.replace(/\r\n?/g, '\n').split('\n').flatMap(line => {
      if (!line.includes('CORE_') || coreStart.test(line) || coreEnd.test(line)) return [line];
      return line.split(/(<!--\s*CORE_(?:START|END)\s*-->)/).filter(Boolean);
    });
    readBlocks(surface, lines);
    const initial = surface.innerHTML;
    const value = () => surface.innerHTML === initial ? source : writeBlocks(surface);

    let range;
    function syncSelection() {
      if (surface.contentEditable !== 'true') return;
      const sel = doc.getSelection();
      if (!sel.rangeCount || !surface.contains(sel.anchorNode) || !surface.contains(sel.focusNode)) return;
      range = sel.getRangeAt(0).cloneRange();
      const current = sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement;
      const inCell = current.closest('td,th') || (!range.collapsed &&
        Array.from(surface.querySelectorAll('table')).some(table => range.intersectsNode(table)));
      style.value = current.closest('h2,h3')?.tagName.toLowerCase() || 'p';
      style.disabled = !!inCell;
      for (const button of buttons) {
        const format = button.dataset.format;
        const active = format === 'bold' ? doc.queryCommandState('bold') : !!current.closest(format);
        button.setAttribute('aria-pressed', String(active));
        button.disabled = !!inCell && format !== 'bold';
      }
    }
    // Native editing commands preserve the browser's undo stack, including paste.
    function apply(command, argument) {
      syncSelection();
      if (surface.contentEditable !== 'true' || !range || !surface.contains(range.commonAncestorContainer)) return;
      if (command !== 'bold' && style.disabled) return;
      surface.focus({preventScroll: true});
      const selection = doc.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      // Avoid Chromium's invalid <h2><ul>…</ul></h2> when changing block types.
      if (command === 'formatBlock' && argument !== 'blockquote'
          && (doc.queryCommandState('insertOrderedList') || doc.queryCommandState('insertUnorderedList'))) {
        doc.execCommand('outdent');
      } else if (command.endsWith('List') && Array.from(surface.querySelectorAll('h1,h2,h3,h4,h5,h6'))
          .some(heading => range.intersectsNode(heading))) {
        doc.execCommand('formatBlock', false, 'p');
      }
      doc.execCommand(command, false, argument);
      syncSelection();
    }
    on(doc, 'selectionchange', syncSelection);
    on(style, 'change', () => apply('formatBlock', style.value));
    for (const button of buttons) {
      on(button, 'mousedown', event => event.preventDefault());
      on(button, 'click', () => {
        const format = button.dataset.format;
        if (format === 'blockquote') {
          syncSelection();
          if (button.getAttribute('aria-pressed') === 'true') apply('outdent');
          else apply('formatBlock', 'blockquote');
        } else {
          apply({bold: 'bold', ul: 'insertUnorderedList', ol: 'insertOrderedList'}[format]);
        }
      });
    }
    on(surface, 'paste', event => {
      event.preventDefault();
      const text = plainText(event.clipboardData);
      if (text) doc.execCommand('insertText', false, text);
    });
    on(surface, 'drop', event => event.preventDefault());
    surface.focus({preventScroll: true});
    syncSelection();
    return {
      markdown: value,
      dirty: () => value() !== source,
      destroy() {
        controller.abort();
        surface.contentEditable = 'false';
      },
    };
  }

  return {mount, plainText};
})();
