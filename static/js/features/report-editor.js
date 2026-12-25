// Keep the editable document independent of the preview's links, charts and audit decorations.
window.ReportEditor = (() => {
  'use strict';

  const originals = new WeakMap();
  const marker = /^(\s*)([-*+]|\d{1,9}[.)])[ \t]+(.*)$/;
  const maxOrder = 999999999;
  const coreStart = /^\s*<!--\s*CORE_START\s*-->\s*$/;
  const coreEnd = /^\s*<!--\s*CORE_END\s*-->\s*$/;
  const blockTags = /^(H[1-6]|P|DIV|BLOCKQUOTE|UL|OL|LI|TABLE|PRE|HR|SECTION)$/;
  const inlineFormats = new Set(['bold', 'strikeThrough', 'italic', 'underline']);
  const colors = {
    fg: {
      '': ['', '默认'], gray: ['#8f959e', '灰'], red: ['#d83931', '红'], orange: ['#de7802', '橙'],
      yellow: ['#dc9b04', '黄'], green: ['#2ea121', '绿'], blue: ['#245bdb', '蓝'], purple: ['#6425d0', '紫'],
    },
    bg: {
      '': ['', '无背景'], 'light-gray': ['#f2f3f5', '浅灰'], 'light-red': ['#fbbfbc', '浅红'],
      'light-orange': ['#fed4a4', '浅橙'], 'light-yellow': ['#fff67a', '浅黄'], 'light-green': ['#b7edb1', '浅绿'],
      'light-blue': ['#bacefd', '浅蓝'], 'light-purple': ['#cdb2fa', '浅紫'],
      gray: ['#dee0e3', '中灰'], 'dark-gray': ['#bbbfc4', '深灰'], red: ['#f54a45', '红'], orange: ['#f8a035', '橙'],
      yellow: ['#f5e427', '黄'], green: ['#62cf56', '绿'], blue: ['#7ba2fb', '蓝'], purple: ['#ad82f7', '紫'],
    },
  };

  function isColor(name, value) {
    return (name === 'data-fg' || name === 'data-bg') && typeof value === 'string'
      && value !== '' && Object.hasOwn(colors[name.slice(5)], value);
  }

  function colorSpan({fg, bg}) {
    return '<span' + (fg ? ' data-fg="' + fg + '"' : '') + (bg ? ' data-bg="' + bg + '"' : '') + '>';
  }

  function parseColors(raw) {
    const result = {};
    for (const [, name, , value] of raw.matchAll(/\s([^\s=]+)\s*=\s*(["'])(.*?)\2/g)) {
      if (isColor(name, value)) result[name.slice(5)] = value;
    }
    return result;
  }

  function element(parent, tag) {
    const node = parent.ownerDocument.createElement(tag);
    parent.append(node);
    return node;
  }

  // Pair delimiters before constructing any markup. A run of stars may both close
  // and open formatting, e.g. **甲***乙*. Unmatched delimiters stay literal.
  function inlineTokens(text) {
    const tokens = [], stack = [];
    let skip = 0;
    const syntax = /\\[*~_\x60<]|\x60+|<br\s*\/?>|<span(?:\s[^<>]*)?>|<\/?(?:u|strong|b|em|i|del|s|strike)>|<\/span>|\*+|~~|__/gi;
    for (const match of text.matchAll(syntax)) {
      const {index, 0: raw} = match;
      if (index < skip || raw.startsWith('\\')) continue;
      if (raw.startsWith('\x60')) {
        const end = text.indexOf(raw, index + raw.length);
        if (end >= 0) skip = end + raw.length;
        continue;
      }
      // Even two adjacent bold+italic runs only need six stars.
      if (raw[0] === '*' && raw.length > 6) continue;
      const token = {index, raw, open: [], close: []};
      tokens.push(token);
      if (raw[0] === '<') {
        const tag = raw.match(/[a-z]+/i)[0].toLowerCase();
        if (tag === 'br') token.markup = '<br>';
        else if (raw[1] !== '/') {
          if (tag === 'span') token.colors = parseColors(raw);
          stack.push({tag, token});
        } else {
          const pos = stack.findLastIndex(item => item.tag === tag);
          if (pos < 0) continue;
          stack[pos].token.open.push(tag);
          token.close.push(tag);
          stack.length = pos;
        }
        continue;
      }
      const next = text[index + raw.length], prev = text[index - 1];
      const canOpen = next && !/\s/.test(next), canClose = prev && !/\s/.test(prev);
      const both = canOpen && canClose;
      let remaining = raw.length;
      while (canClose && remaining && stack.at(-1)?.mark === raw[0]) {
        const start = stack.at(-1);
        // Markdown's rule of three distinguishes nested *甲**乙*** from *甲*.
        if (raw[0] === '*' && (both || start.both) && raw.length % 3
            && (raw.length + start.token.raw.length) % 3 === 0) break;
        const size = Math.min(2, start.remaining, remaining);
        const tag = raw === '~~' ? 'del' : size === 2 ? 'strong' : 'em';
        start.token.open.unshift(tag);
        token.close.push(tag);
        remaining -= size;
        start.remaining -= size;
        if (!start.remaining) stack.pop();
      }
      if (canOpen && remaining) stack.push({mark: raw[0], token, remaining, both});
    }
    for (const token of tokens) {
      if (token.raw[0] === '*') {
        const used = [...token.close, ...token.open].reduce((n, tag) => n + (tag === 'strong' ? 2 : 1), 0);
        if (!token.close.length) token.index += token.raw.length - used;
        token.raw = token.raw.slice(0, used);
      }
      token.markup ||= token.close.map(tag => '</' + tag + '>').join('')
        + token.open.map(tag => tag === 'span' ? colorSpan(token.colors) : '<' + tag + '>').join('');
    }
    return tokens.filter(token => token.markup);
  }

  // Only construct known elements. Never assign report or clipboard text to innerHTML.
  function inline(parent, text) {
    const entities = {amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'", nbsp: '\u00a0',
      '#42': '*', '#95': '_', '#96': '\x60', '#126': '~'};
    const addText = value => {
      if (value) parent.append(value.replace(/&(amp|lt|gt|quot|#39|#42|#95|#96|#126|nbsp);/g, (_, key) => entities[key]));
    };
    let offset = 0;
    for (const token of inlineTokens(text)) {
      addText(text.slice(offset, token.index));
      for (const tag of token.close) parent = parent.parentElement;
      if (token.markup === '<br>') element(parent, 'br');
      for (const tag of token.open) {
        // Chromium can't toggle <del> off, or split a data-* CSS rule on a
        // partial reset. Give its editing engine native, splittable styles.
        parent = element(parent, /^(s|del)$/.test(tag) ? 'strike' : tag);
        if (token.colors?.fg) parent.style.color = colors.fg[token.colors.fg][0];
        if (token.colors?.bg) parent.style.backgroundColor = colors.bg[token.colors.bg][0];
      }
      offset = token.index + token.raw.length;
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
      if (ordered && item[2].at(-1) !== first[2].at(-1)) break;
      const li = element(list, 'li');
      inline(li, item[3]);
      i++;
      const children = [];
      const width = item[1].length + item[2].length + 1;
      // A blank line only belongs to this item if an indented block follows.
      for (let j = i; j < lines.length; j++) {
        const indent = lines[j].search(/\S/);
        if (indent < 0) continue;
        if (indent <= item[1].length || (j > i && indent < width)) break;
        while (i < j) { children.push(''); i++; }
        children.push(lines[i++].slice(Math.min(width, indent)));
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
        gap: '\n'.repeat(start - previousEnd + 1), previous: node.previousElementSibling,
      });
      previousEnd = i;
    }
  }

  function colorId(group, value) {
    const rgb = value.match(/^rgba?\(\s*(\d+),\s*(\d+),\s*(\d+)(?:,\s*1)?\s*\)$/i);
    const hex = rgb ? '#' + rgb.slice(1).map(n => Number(n).toString(16).padStart(2, '0')).join('') : value.toLowerCase();
    return Object.keys(colors[group]).find(id => colors[group][id][0] === hex) || '';
  }

  function readColors(node, base) {
    const fg = node.style.color || (node.tagName === 'FONT' && node.getAttribute('color'));
    const bg = node.style.backgroundColor;
    return {
      fg: fg ? colorId('fg', fg) : isColor('data-fg', node.dataset.fg) ? node.dataset.fg : base.fg,
      bg: bg ? colorId('bg', bg) : isColor('data-bg', node.dataset.bg) ? node.dataset.bg : base.bg,
    };
  }

  function readStyle(node, base = {}) {
    const {fontWeight, fontStyle, textDecorationLine} = node.style;
    return {
      ...readColors(node, base),
      bold: fontWeight ? /^(bold|[6-9]00)$/.test(fontWeight) : /^(STRONG|B)$/.test(node.tagName) || base.bold,
      italic: fontStyle ? fontStyle === 'italic' : /^(EM|I)$/.test(node.tagName) || base.italic,
      underline: node.tagName === 'U' || textDecorationLine.includes('underline') || base.underline,
      strike: /^(S|STRIKE|DEL)$/.test(node.tagName) || textDecorationLine.includes('line-through') || base.strike,
    };
  }

  // Group adjacent text with the same decoration, regardless of the wrappers
  // generated by the browser. In particular, don't create **甲****乙**.
  function formattedRuns(runs, [key, ...rest] = ['color', 'underline', 'strike', 'emphasis']) {
    if (!key) return runs.map(run => run.text).join('');
    let output = '';
    for (let i = 0; i < runs.length;) {
      const run = runs[i];
      let end = i + 1;
      while (end < runs.length && runs[end][key] === run[key]) end++;
      const body = formattedRuns(runs.slice(i, end), rest);
      const open = {color: run.color, underline: '<u>', strike: '~~', emphasis: run.emphasis}[key];
      const close = key === 'color' ? '</span>' : key === 'underline' ? '</u>' : open;
      const formatted = run[key] && body.trim()
        ? body.replace(/^(\s*)([\s\S]*?)(\s*)$/, (_, left, text, right) => left + open + text + close + right)
        : body;
      // At a change from bold to italic (or both), separate adjacent star
      // runs so Markdown engines cannot pair them across the boundary.
      output += key === 'emphasis' && output.endsWith('*') && formatted.startsWith('*')
        ? '<span>' + formatted + '</span>' : formatted;
      i = end;
    }
    return output;
  }

  function richText(nodes, root) {
    const lines = [[]];
    function collect(node, style) {
      if (node.nodeType === 3) {
        const color = style.fg || style.bg ? colorSpan(style) : '';
        const emphasis = (style.bold ? '**' : '') + (style.italic ? '*' : '');
        let value = node.nodeValue.replace(/\u00a0/g, ' ').replace(/&/g, '&amp;').replace(/</g, '&lt;');
        if (emphasis || style.strike || style.underline || color) {
          value = value.replace(/[*~_\x60]/g, char => '&#' + char.charCodeAt(0) + ';');
        }
        value.split('\n').forEach((text, i) => {
          if (i) lines.push([]);
          if (text) lines.at(-1).push({...style, text, color, emphasis});
        });
      } else if (node.tagName === 'BR') {
        lines.push([]);
      } else if (node.nodeType === 1) {
        const nested = readStyle(node, style);
        for (const child of node.childNodes) collect(child, nested);
      }
    }
    const style = readStyle(root);
    for (const node of nodes) collect(node, style);
    return lines.map(line => formattedRuns(line)).join('\n');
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
        // Only the first marker determines start. Keep subsequent markers parseable at the limit.
        const prefix = tag === 'OL' ? (order <= maxOrder ? order++ : 1) + '. ' : '- ';
        const body = writeBlocks(item, '\n') || '&nbsp;';
        return prefix + body.replace(/\n/g, '\n' + ' '.repeat(prefix.length));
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
    let output = '', pending = [], previousMark = '', untouched = null;
    function append(text, gap = separator) {
      if (text.trim()) output += (output ? gap : '') + text;
    }
    for (const child of root.childNodes) {
      if (!blockTags.test(child.tagName)) {
        pending.push(child);
        continue;
      }
      if (pending.length) {
        append(richText(pending, root));
        previousMark = '';
        untouched = null;
      }
      pending = [];
      const original = originals.get(child);
      let text = writeBlock(child);
      const samePair = untouched && original?.previous === untouched && original.raw === text;
      // Markdown joins adjacent ordered lists even across blank lines. Change only
      // the markers at this depth, keeping cached text and nested markers intact.
      let mark = child.tagName === 'OL' && text.match(/^\s*\d+([.)])/)?.[1];
      if (!samePair && mark && mark === previousMark) {
        mark = mark === '.' ? ')' : '.';
        const indent = text.search(/\S/);
        text = text.replace(/^([ \t]*)(\d{1,9})[.)](?=[ \t])/gm, (raw, space, number) =>
          space.length === indent ? space + number + mark : raw);
      }
      previousMark = mark;
      untouched = original?.raw === text ? child : null;
      if (!output && root.tagName === 'LI' && child.matches('ol,ul')) output = '&nbsp;';
      let gap = original?.gap || separator;
      const previous = child.previousElementSibling;
      // Prevent paragraph text from becoming part of a list, or absorbing a non-1 start.
      if (!samePair && gap === '\n' && ((previous?.matches('ol,ul') && child.matches('p,div'))
          || (previous?.matches('p,div') && mark && child.start !== 1))) gap = '\n\n';
      append(text, gap);
    }
    if (pending.length) append(richText(pending, root));
    return output;
  }

  function plainText(clipboardData) {
    return (clipboardData?.getData('text/plain') || '').replace(/\r\n?|\u2028|\u2029/g, '\n').replace(/\0/g, '');
  }

  function selectionStart(range) {
    let start = range.startContainer;
    if (!range.collapsed && start.nodeType === 1) {
      start = start.childNodes[range.startOffset] || start;
      while (start.firstChild) start = start.firstChild;
    }
    return start.nodeType === 1 ? start : start.parentElement;
  }

  function splitList(item) {
    const list = item.parentElement;
    const previous = item.previousElementSibling;
    if (!previous) return list;
    const tail = list.ownerDocument.createElement(list.tagName);
    list.after(tail);
    while (previous.nextElementSibling) tail.append(previous.nextElementSibling);
    return tail;
  }

  function selectedSiblings(first, range) {
    const blocks = [first];
    for (let next = first.nextElementSibling; next && range.intersectsNode(next); next = next.nextElementSibling) {
      // Dragging up to the start of the next line does not select that line.
      if (!range.endOffset && next.contains(range.endContainer)) {
        const tail = range.cloneRange();
        tail.setStart(next, 0);
        if (!tail.toString()) break;
      }
      blocks.push(next);
    }
    return blocks;
  }

  function toggleList(range, tag, surface) {
    const current = selectionStart(range);
    const item = current.closest('li');
    if (item && surface.contains(item)) {
      const list = item.parentElement;
      if (list.tagName !== tag) {
        const replacement = list.ownerDocument.createElement(tag);
        replacement.append(...list.childNodes);
        list.replaceWith(replacement);
        return item;
      }
      // Unwrap only the selected items. Native commands can leave li inside li
      // or wrap nested lists in inline style spans.
      const items = selectedSiblings(item, range);
      const next = items.at(-1).nextElementSibling;
      if (next) {
        const index = Array.from(list.children).indexOf(next);
        const tail = splitList(next);
        if (tag === 'OL') tail.start = list.start + index;
      }
      const blocks = list.ownerDocument.createDocumentFragment();
      for (const li of items) {
        let paragraph;
        for (const child of [...li.childNodes]) {
          if (blockTags.test(child.tagName)) {
            blocks.append(child);
            paragraph = null;
          } else {
            paragraph ||= element(blocks, 'p');
            paragraph.append(child);
          }
        }
        li.remove();
      }
      const first = blocks.firstChild || element(blocks, 'p');
      list.after(blocks);
      if (!list.children.length) list.remove();
      return first;
    }

    const first = current.closest('p,div,h1,h2,h3,h4,h5,h6');
    if (!first || first === surface || !surface.contains(first)) return;
    const parent = first.parentElement;
    if (!parent.contains(range.endContainer)) return;
    const blocks = selectedSiblings(first, range);
    if (!blocks.every(block => block.matches('p,div,h1,h2,h3,h4,h5,h6'))) return;
    // Keep a following list independent, even when the selection sits between two lists.
    let list = first.previousElementSibling;
    if (list?.tagName !== tag) {
      list = first.ownerDocument.createElement(tag);
      first.before(list);
    }
    let target;
    for (const block of blocks) {
      const li = element(list, 'li');
      li.append(...block.childNodes);
      block.remove();
      target ||= li;
    }
    return target;
  }

  function changeIndent(item, outdent) {
    const list = item.parentElement;
    if (!outdent) {
      const previous = item.previousElementSibling;
      if (previous?.tagName !== 'LI') return;
      const last = previous.lastElementChild;
      const nested = last?.matches('ol,ul') ? last : element(previous, list.tagName);
      nested.append(item);
    } else {
      const parent = list.parentElement;
      if (parent.tagName !== 'LI') return;
      // Everything following the lifted item stays below it in document order.
      if (item.nextElementSibling) {
        const last = item.lastElementChild;
        const trailing = last?.tagName === list.tagName ? last : element(item, list.tagName);
        while (item.nextElementSibling) trailing.append(item.nextElementSibling);
      }
      while (list.nextSibling) item.append(list.nextSibling);
      parent.after(item);
      if (!list.children.length) list.remove();
    }
    return item;
  }

  function numberMenu(surface, on, change) {
    const doc = surface.ownerDocument;
    const panel = doc.createElement('div');
    panel.className = 'report-edit-number-menu';
    panel.setAttribute('role', 'group');
    panel.setAttribute('aria-label', '编号设置');
    function action(name, text) {
      const button = element(panel, 'button');
      button.type = 'button';
      button.dataset.action = name;
      button.textContent = text;
      return button;
    }
    const restart = action('restart', '重新开始编号');
    element(restart, 'span').textContent = '从 1 开始';
    const resume = action('continue', '继续上面的编号');
    const hint = element(resume, 'span');
    const label = element(panel, 'label');
    label.textContent = '起始编号';
    const input = element(label, 'input');
    input.type = 'number';
    input.min = '0';
    input.max = String(maxOrder);
    input.step = '1';

    let active, previous, pressed;
    const items = list => Array.from(list.children).filter(child => child.tagName === 'LI');
    function close() {
      active = previous = pressed = null;
      panel.remove();
    }
    function open(li, left, top, above = top) {
      const list = li.parentElement;
      const index = items(list).indexOf(li);
      active = li;
      previous = list.previousElementSibling;
      while (previous && previous.tagName !== 'OL') previous = previous.previousElementSibling;
      const next = previous && previous.start + items(previous).length;
      restart.disabled = !index && list.start === 1;
      resume.disabled = !previous || next > maxOrder;
      hint.textContent = previous ? '接续为 ' + next + '.' : '上方无编号';
      input.value = list.start + index;
      doc.body.append(panel);
      const view = doc.defaultView;
      panel.style.left = Math.max(4, Math.min(left, view.innerWidth - panel.offsetWidth - 4)) + 'px';
      // Do not cover the pressed marker before the browser delivers mouseup.
      if (top + panel.offsetHeight + 4 > view.innerHeight) top = above - panel.offsetHeight - 4;
      panel.style.top = Math.max(4, top) + 'px';
    }
    function apply(action) {
      const li = active, prev = previous;
      close();
      if (!li || !surface.contains(li) || surface.inert) return;
      change(() => {
        const list = li.parentElement;
        if (action === 'continue' && !li.previousElementSibling && list.previousElementSibling === prev) {
          prev.append(...list.children);
          list.remove();
        } else {
          const target = splitList(li);
          if (action === 'restart') target.removeAttribute('start');
          else target.start = action === 'continue' ? prev.start + items(prev).length : input.valueAsNumber;
        }
        return li;
      });
    }
    function setStart() {
      if (input.value && input.reportValidity()) apply('start');
    }
    function markerAt(event) {
      const list = event.target.closest('ol,ul');
      if (list?.tagName !== 'OL') return;
      // The browser targets either the li marker itself or the ol's padding.
      const candidates = event.target === list ? list.children : [event.target.closest('li')];
      for (const li of candidates) {
        if (li?.parentElement !== list || li.tagName !== 'LI') continue;
        const rect = li.getBoundingClientRect();
        if (event.clientY < rect.top) break;
        if (event.clientX >= rect.left || event.clientX < rect.left - 32 || event.clientY > rect.bottom) continue;
        const line = parseFloat(doc.defaultView.getComputedStyle(li).lineHeight) || rect.height;
        if (event.clientY <= rect.top + line) return {li, left: rect.left - 24, top: rect.top + line + 4, above: rect.top};
      }
    }
    on(surface, 'mousemove', event => surface.classList.toggle('is-over-number', !!markerAt(event)));
    on(surface, 'mouseleave', () => surface.classList.remove('is-over-number'));
    on(surface, 'mousedown', event => {
      pressed = null;
      if (event.button !== 0) return;
      const marker = markerAt(event);
      if (!marker) return;
      event.preventDefault();
      pressed = marker.li;
      open(marker.li, marker.left, marker.top, marker.above);
    });
    on(surface, 'click', event => {
      if (pressed && (pressed === event.target || pressed.parentElement === event.target)) event.stopPropagation();
      pressed = null;
    });
    on(surface, 'contextmenu', event => {
      const li = event.target.closest('li');
      const item = markerAt(event)?.li || (li?.parentElement.tagName === 'OL' && li);
      if (!item) return;
      event.preventDefault();
      open(item, event.clientX, event.clientY);
    });
    on(panel, 'mousedown', event => {
      if (event.target.closest('button')) event.preventDefault();
    });
    on(restart, 'click', () => apply('restart'));
    on(resume, 'click', () => apply('continue'));
    on(input, 'change', setStart);
    on(input, 'keydown', event => {
      if (event.key !== 'Enter') return;
      event.preventDefault();
      setStart();
    });
    on(doc, 'click', event => {
      if (active && !panel.contains(event.target)) close();
    });
    on(doc, 'keydown', event => {
      if (active && event.key === 'Escape') {
        event.preventDefault();
        close();
      }
    });
    on(surface, 'input', close);
    return {close};
  }

  function colorPicker(toolbar, on, apply) {
    const container = toolbar.querySelector('.report-edit-color');
    const toggle = container.querySelector('[data-color-toggle]');
    const icon = toggle.querySelector('span');
    const panel = container.querySelector('#report-edit-palette');
    const doc = toolbar.ownerDocument;
    const swatches = [];
    function show(open) {
      panel.hidden = !open;
      toggle.setAttribute('aria-expanded', String(open));
      if (!open) return;
      // Keep all eight columns inside the scrollable report pane.
      const area = toolbar.getBoundingClientRect();
      const anchor = toggle.getBoundingClientRect();
      panel.style.left = Math.max(area.left - anchor.left, Math.min(
        (anchor.width - panel.offsetWidth) / 2, area.right - anchor.left - panel.offsetWidth,
      )) + 'px';
    }
    for (const grid of panel.querySelectorAll('[data-palette]')) {
      const group = grid.dataset.palette;
      grid.replaceChildren();
      for (const [id, [hex, label]] of Object.entries(colors[group])) {
        const button = element(grid, 'button');
        button.type = 'button';
        button.dataset.color = id;
        button.title = (group === 'fg' ? '字体颜色' : '背景颜色') + ' · ' + label;
        button.setAttribute('aria-label', button.title);
        if (group === 'fg') {
          button.textContent = 'A';
          button.style.color = hex;
        } else {
          button.style.backgroundColor = hex || '#fff';
        }
        swatches.push({button, group, id});
        on(button, 'click', () => {
          apply({[group]: hex});
          show(false);
        });
      }
    }
    on(panel.querySelector('[data-color-reset]'), 'click', () => {
      apply({fg: '', bg: ''});
      show(false);
    });
    on(container, 'mousedown', event => event.preventDefault());
    on(toggle, 'click', () => show(panel.hidden));
    const outside = event => { if (!panel.hidden && !container.contains(event.target)) show(false); };
    on(doc, 'pointerdown', outside);
    on(doc, 'click', outside);
    on(doc, 'focusin', outside);
    on(doc, 'keydown', event => {
      if (!panel.hidden && event.key === 'Escape') {
        if (panel.contains(doc.activeElement)) toggle.focus({preventScroll: true});
        show(false);
        event.preventDefault();
      }
    });
    function update(active) {
      icon.style.color = colors.fg[active.fg][0];
      icon.style.backgroundColor = colors.bg[active.bg][0];
      for (const {button, group, id} of swatches) button.setAttribute('aria-pressed', String(active[group] === id));
    }
    update({fg: '', bg: ''});
    show(false);
    return {update, close: () => show(false)};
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
    const value = () => {
      if (surface.innerHTML === initial) return source;
      const output = writeBlocks(surface);
      return source.includes('\r\n') ? output.replace(/\n/g, '\r\n') : output;
    };

    let range;
    const picker = colorPicker(toolbar, on, applyColors);
    const numbers = numberMenu(surface, on, changeList);
    function syncSelection() {
      if (surface.contentEditable !== 'true') return;
      const sel = doc.getSelection();
      if (!sel.rangeCount || !surface.contains(sel.anchorNode) || !surface.contains(sel.focusNode)) return;
      range = sel.getRangeAt(0).cloneRange();
      const current = selectionStart(range);
      const chain = [];
      for (let node = current; node && node !== surface; node = node.parentElement) chain.unshift(node);
      const activeColors = chain.reduce((active, item) => readColors(item, active), {fg: '', bg: ''});
      if (range.collapsed) {
        // Pending typing styles at a caret are not represented in the DOM yet.
        activeColors.fg = colorId('fg', doc.queryCommandValue('foreColor')) || activeColors.fg;
        activeColors.bg = colorId('bg', doc.queryCommandValue('backColor')) || activeColors.bg;
      }
      picker.update(activeColors);
      const inCell = current.closest('td,th') || (!range.collapsed &&
        Array.from(surface.querySelectorAll('table')).some(table => range.intersectsNode(table)));
      style.value = current.closest('h2,h3')?.tagName.toLowerCase() || 'p';
      style.disabled = !!inCell;
      const activeList = current.closest('ol,ul')?.localName;
      for (const button of buttons) {
        const format = button.dataset.format;
        const active = inlineFormats.has(format) ? doc.queryCommandState(format)
          : format === 'ol' || format === 'ul' ? activeList === format : !!current.closest(format);
        button.setAttribute('aria-pressed', String(active));
        button.disabled = !!inCell && !inlineFormats.has(format);
      }
    }
    function restoreSelection() {
      syncSelection();
      if (surface.contentEditable !== 'true' || !range || !surface.contains(range.commonAncestorContainer)) return false;
      surface.focus({preventScroll: true});
      const selection = doc.getSelection();
      // Replacing an unchanged selection discards pending caret formatting.
      const current = selection.rangeCount && selection.getRangeAt(0);
      if (!current || current.compareBoundaryPoints(Range.START_TO_START, range)
          || current.compareBoundaryPoints(Range.END_TO_END, range)) {
        selection.removeAllRanges();
        selection.addRange(range);
      }
      return true;
    }
    function changeList(update) {
      // A live Range collapses when its li moves. Save the actual endpoints
      // so repeated Tab and toolbar actions stay on the same text.
      const selection = doc.getSelection();
      const {anchorNode, anchorOffset, focusNode, focusOffset} = selection;
      const target = update();
      if (!target) return false;
      if (surface.contains(anchorNode) && surface.contains(focusNode)
          && anchorNode.nodeType === 3 && focusNode.nodeType === 3) {
        selection.setBaseAndExtent(anchorNode, anchorOffset, focusNode, focusOffset);
      } else {
        selection.collapse(target, 0);
      }
      surface.dispatchEvent(new Event('input', {bubbles: true}));
      syncSelection();
      return true;
    }
    // Native editing commands preserve the browser's undo stack, including paste.
    function applyColors({fg, bg}) {
      if (!restoreSelection()) return;
      // Normalize any additional data-* spans in an existing editable DOM
      // before splitting the selection, including on a partial reset.
      for (const span of surface.querySelectorAll('span[data-fg],span[data-bg]')) {
        if (!range.intersectsNode(span)) continue;
        const active = readColors(span, {});
        if (active.fg) span.style.color = colors.fg[active.fg][0];
        if (active.bg) span.style.backgroundColor = colors.bg[active.bg][0];
        delete span.dataset.fg;
        delete span.dataset.bg;
      }
      const css = doc.queryCommandState('styleWithCSS');
      if (!css) doc.execCommand('styleWithCSS', false, true);
      try {
        if (fg !== undefined) doc.execCommand('foreColor', false, fg || 'inherit');
        if (bg !== undefined) doc.execCommand('hiliteColor', false, bg || 'transparent');
      } finally {
        if (!css) doc.execCommand('styleWithCSS', false, false);
      }
      syncSelection();
    }
    function apply(command, argument) {
      if (!restoreSelection() || (!inlineFormats.has(command) && style.disabled)) return;
      if (command.endsWith('List')) {
        const tag = command === 'insertOrderedList' ? 'OL' : 'UL';
        if (changeList(() => toggleList(range, tag, surface))) return;
      }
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
    on(surface, 'keydown', event => {
      if (event.key !== 'Tab' || event.ctrlKey || event.metaKey || event.altKey) return;
      syncSelection();
      if (!range || style.disabled || !surface.contains(doc.getSelection().anchorNode)) return;
      const item = selectionStart(range).closest('li');
      if (!item || !surface.contains(item)) return;
      event.preventDefault();
      changeList(() => changeIndent(item, event.shiftKey));
    });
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
          apply(inlineFormats.has(format) ? format : {ul: 'insertUnorderedList', ol: 'insertOrderedList'}[format]);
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
        picker.close();
        numbers.close();
        surface.classList.remove('is-over-number');
        controller.abort();
        surface.contentEditable = 'false';
      },
    };
  }

  return {mount, plainText, inlineTokens, isColor};
})();
