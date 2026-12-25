// Production functions, synthetic DOM, no server or external network.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const root = path.join(__dirname, '..');
const read = file => fs.readFileSync(path.join(root, file), 'utf8');
const online = read('static/js/features/report-sources.js');
const offline = read('app/services/export_html_template.html');

class Element {
  constructor(tag, className = '', text = '') { this.tagName = tag; this.className = className; this.textContent = text; this.children = []; this.attrs = {}; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute(name, value) { this.attrs[name] = value; }
  removeAttribute(name) { delete this.attrs[name]; }
  getAttribute(name) { return this.attrs[name]; }
  get attributes() { return Object.entries(this.attrs).map(([name,value]) => ({name,value})); }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  select() { this.selected = true; }
  set innerHTML(value) { throw new Error('Untrusted HTML rendering is forbidden'); }
}
const walk = node => [node, ...node.children.flatMap(walk)];
const plain = value => JSON.parse(JSON.stringify(value));

function renderer(source) {
  const writes = [];
  const element = (tag, cls, text) => new Element(tag, cls, text);
  const context = vm.createContext({URL, element, el: element,
    button: (text, click, cls) => Object.assign(element('button', cls, text), {click}),
    navigator: {clipboard: {writeText: async text => writes.push(text)}},
    translatedText: text => element('div', '', text),
  });
  vm.runInContext(source.split('// ATTACHMENT_RENDER_START')[1].split('// ATTACHMENT_RENDER_END')[0], context);
  return {context, writes};
}

for (const [name, source] of [['online', online], ['offline', offline]]) {
  test(name + ': zero attachments renders nothing; unsafe schemes are inert', () => {
    const {context} = renderer(source);
    for (const groups of [undefined, [], [{urls: []}], [{urls: ['javascript:alert(1)', 'data:text/html,x', '//example.test/a', 'https://']}]] ) {
      assert.equal(context.attachmentBlock(groups), null);
    }
    const url = 'https://example.test/?q=<img-onerror=alert(1)>';
    const card = context.attachmentBlock([{column: '<script>', urls: [url, 'javascript:alert(1)']}]);
    const link = walk(card).find(node => node.tagName === 'a');
    assert.equal(link.attrs.href, url);
    assert.equal(link.attrs.target, '_blank');
    assert.equal(link.attrs.rel, 'noopener noreferrer');
    assert.equal(link.children[1].textContent, url);
    assert.equal(walk(card).filter(node => node.tagName === 'button').length, 1);
  });

  test(name + ': multi-link copy, single-link copy and manual fallback', async () => {
    const {context, writes} = renderer(source);
    const card = context.attachmentBlock([{urls: ['https://example.test/a', 'https://example.test/b', 'https://example.test/a']}]);
    assert.equal(card.children[0].children[0].textContent, '相关附件 · 2');
    const buttons = walk(card).filter(node => node.tagName === 'button');
    await buttons[0].click();
    await buttons[1].click();
    assert.deepEqual(writes, ['https://example.test/a\nhttps://example.test/b', 'https://example.test/a']);
    context.navigator.clipboard.writeText = async () => { throw new Error('denied'); };
    await buttons[2].click();
    const fallback = walk(card).find(node => node.tagName === 'textarea');
    assert.equal(fallback.value, 'https://example.test/b');
    assert.equal(fallback.selected, true);
  });

  test(name + ': answer cards mount only their own attachments below original text', () => {
    const {context} = renderer(source);
    const start = source.indexOf('function answerCard(');
    const end = source.indexOf(name === 'online' ? 'function removeDraftPrefix(' : 'function playerInfo(', start);
    vm.runInContext(source.slice(start, end), context);
    for (const [index, urls] of [[0, ['https://example.test/part1']], [1, ['https://example.test/part2']], [2, []]]) {
      const card = context.answerCard({question: 'Part ' + index, text: '原文', response_id: 'q' + index,
        attachments: [{urls}]});
      assert.deepEqual(walk(card).filter(node => node.tagName === 'a').map(node => node.attrs.href), urls);
      if (urls.length) assert.equal(card.children.at(-1).className, 'inline-att');
      else assert.equal(walk(card).some(node => node.className === 'inline-att'), false);
    }
    assert.match(source, /attachmentBlock\(player\.unattached_attachments, true\)/);
  });
}

test('confirmation excludes attachments from analysis, preserves choices, and clears stale bindings', () => {
  const source = read('static/js/features/survey.js');
  const model = source.split('// COLUMN_MODEL_START:')[1].split('// COLUMN_MODEL_END')[0];
  const context = vm.createContext({});
  vm.runInContext(model.slice(model.indexOf('function cloneColumn')), context);
  const columns = [{role: 'open_text', column_indexes: [0]},
    {role: 'attachment', column_indexes: [1], attached_to_column_index: 0, use_as_profile: true}];
  context.normalizeAttachmentBindings(columns);
  assert.equal(columns[1].use_as_profile, false);
  assert.equal(context.isMainConfirmationColumn(columns[1]), true);
  assert.equal(context.isSelectableColumn(columns[1]), false);
  assert.deepEqual(plain(context.selectedColumnsForSave(columns, ['0', '1'])), ['0']);
  assert.equal(context.serializeColumnDraft(columns[1]).attached_to_column_index, 0);
  columns[1].attached_to_column_index = null;
  context.normalizeAttachmentBindings(columns);
  assert.equal(columns[1].attached_to_column_index, null);
  columns[1].attached_to_column_index = 0;
  columns[0].role = 'single_choice';
  context.normalizeAttachmentBindings(columns);
  assert.equal(columns[1].attached_to_column_index, null);
});

test('online dossier shows unattached card after open answers only when nonempty', () => {
  const {context} = renderer(online);
  Object.assign(context, {
    playerHeader: new Element('header'), playerBody: new Element('main'),
    canEdit: () => false, $: () => ({placeholder: '只读'}), playerInfo: () => new Element('section', 'identity'),
    refreshTranslations: () => {}, bulkIds: [], bulkButton: null,
  });
  const start = online.indexOf('function answerCard(');
  vm.runInContext(online.slice(start, online.indexOf('function removeDraftPrefix(', start)), context);
  const render = online.indexOf('function renderPlayer(');
  vm.runInContext(online.slice(render, online.indexOf('async function openPlayer(', render)), context);
  const player = {player_label: 'R2', source_id: 'P00002', open_answers: [{question: '开放题', text: '回答'}], objective_answers: []};
  context.renderPlayer(player);
  assert.equal(walk(context.playerBody).some(node => node.className === 'source-card attachment-card'), false);
  player.unattached_attachments = [{urls: ['https://example.test/standalone']}];
  context.renderPlayer(player);
  const children = context.playerBody.children;
  assert.equal(children.at(-2).className, 'source-card attachment-card');
  assert.equal(children.at(-3).tagName, 'article');
  assert.equal(children.at(-1).tagName, 'details');
});

test('online report links retain only HTTP(S) or local navigation', () => {
  const report = read('static/js/features/report.js');
  const context = vm.createContext({URL});
  vm.runInContext(report.slice(report.indexOf('function secureReportLinks('), report.indexOf('function renderManualBody(')), context);
  const links = ['https://example.test/a', 'http://example.test/b', 'javascript:alert(1)', '#part-2', 'https://', '#notes'].map(href => {
    const link = new Element('a'); link.setAttribute('href', href); link.setAttribute('onclick', 'evil()'); return link;
  });
  context.secureReportLinks({querySelectorAll: () => links});
  assert.equal(links[0].attrs.rel, 'noopener noreferrer');
  assert.equal(links[1].attrs.target, '_blank');
  assert.equal(links[2].attrs.href, undefined);
  assert.equal(links[3].attrs.href, '#part-2');
  assert.equal(links[4].attrs.href, undefined);
  assert.equal(links[5].attrs.href, '#notes');
  assert.ok(links.every(link => !link.attrs.onclick));
});
