// Synthetic DOM and in-memory requests only; no server, data files or model calls.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = path.join(__dirname, '..');
const sources = fs.readFileSync(path.join(root, 'static/js/features/report-sources.js'), 'utf8');
const report = fs.readFileSync(path.join(root, 'static/js/features/report.js'), 'utf8');
const template = fs.readFileSync(path.join(root, 'app/services/export_html_template.html'), 'utf8');

class Element {
  constructor(tag, text = '') {
    this.tagName = tag.toUpperCase();
    this.childNodes = [];
    this.dataset = {};
    this.attrs = {};
    this.listeners = {};
    this.style = {};
    this.textContent = text;
    this.classes = new Set();
    this.part = new Set();
    this.scrollTop = this.offsetTop = this.offsetHeight = 0;
    this.clientHeight = 100;
    this.classList = {
      add: name => this.classes.add(name), remove: name => this.classes.delete(name),
      contains: name => this.classes.has(name),
      toggle: (name, on) => on ? this.classes.add(name) : this.classes.delete(name),
    };
  }
  set className(value) { this.classes = new Set(value.split(/\s+/)); }
  get children() { return this.childNodes.filter(child => child instanceof Element); }
  append(...children) {
    for (const child of children) {
      if (child instanceof Element) { child.remove(); child.parentElement = this; }
      this.childNodes.push(child);
    }
  }
  prepend(child) { child.remove(); child.parentElement = this; this.childNodes.unshift(child); }
  remove() {
    if (this.parentElement) {
      const list = this.parentElement.childNodes;
      list.splice(list.indexOf(this), 1);
      this.parentElement = null;
    }
  }
  after(child) {
    child.remove();
    child.parentElement = this.parentElement;
    const list = this.parentElement.childNodes;
    list.splice(list.indexOf(this) + 1, 0, child);
  }
  replaceChildren(...children) { this.childNodes = []; this.append(...children); }
  setAttribute(name, value) { this.attrs[name] = value; }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  click() { for (const fn of this.listeners.click || []) fn({detail: 0}); }
  focus() {}
  getBoundingClientRect() { return {width: 100, top: 10, bottom: 34, left: 10}; }
  attachShadow() { return this.shadowRoot = new Element('shadow-root'); }
  querySelectorAll(selector) {
    const matches = el => selector === 'button' ? el.tagName === 'BUTTON'
      : selector === '[data-source-tab="player"]' ? el.dataset.sourceTab === 'player'
      : selector.startsWith('.') ? el.classes.has(selector.slice(1))
      : selector === '[data-source-translation]' ? !!el.dataset.sourceTranslation : false;
    return this.children.flatMap(child => [...(matches(child) ? [child] : []), ...child.querySelectorAll(selector)]);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}

function fixture() {
  const nodes = Object.fromEntries(['qa-side', 'report-source-tabs', 'report-player-dossier', 'qa-input']
    .map(id => [id, new Element('div')]));
  nodes['qa-input'].value = '';
  const tab = new Element('button');
  tab.dataset.sourceTab = 'player';
  nodes['report-source-tabs'].append(tab);
  const ctx = {reportMode: 'quick', inputSnapshot: {report_engine: 'postwrite-v1'}};
  const requests = [];
  const document = {
    body: new Element('body'), documentElement: {clientWidth: 1200, clientHeight: 900},
    createElement: tag => new Element(tag),
    createDocumentFragment: () => new Element('fragment'),
    createTreeWalker: content => {
      let index = 0;
      return {nextNode: () => content.textNodes[index++] || null};
    },
    addEventListener() {},
  };
  const sandbox = vm.createContext({
    window: {addEventListener() {}, getSelection: () => null}, document, NodeFilter: {SHOW_TEXT: 4},
    $: id => nodes[id], state: {viewMode: 'history'},
    activeReportId: () => 'synthetic-report', activeReportCtx: () => ctx,
    activeVersionNumber: () => 2, AbortController, URLSearchParams,
    MutationObserver: class { observe() {} disconnect() {} },
    fetch: async url => {
      requests.push(url);
      const label = new URL(url, 'http://test').pathname.split('/').at(-1);
      return {ok: true, json: async () => ({
        player_label: label.replace(/^[RP]0*(?=\d)/, 'R'), source_id: label, ids: {}, profile: {},
        open_answers: [], objective_answers: [],
      })};
    },
  });
  // Expose private helpers in this VM only, without changing production exports.
  vm.runInContext(sources.replace('return {mount};', 'return {mount, distinctPlayers, enhancePlayerRefs};'), sandbox);
  function content(text, excluded = false) {
    const node = {data: text, length: text.length, parentElement: {closest: () => excluded},
      replaceWith(fragment) { this.fragment = fragment; }};
    return {textNodes: [node], node};
  }
  return {api: sandbox.window.QuickReportSources, nodes, ctx, requests, content, document};
}

test('P/R aliases deduplicate by player while retaining the first spelling and large IDs', () => {
  const {api} = fixture();
  assert.deepEqual(Array.from(api.distinctPlayers(['P00065', 'R65', 'P65', 'R00065', 'R97', 'P00097'])),
    ['P00065', 'R97']);
  const large = '123456789012345678901234567890';
  assert.deepEqual(Array.from(api.distinctPlayers(['P00' + large, 'R' + large, 'R0', 'P000'])), ['P00' + large, 'R0']);
});

test('P single references and four-player comma lists become clickable with exact source text', () => {
  const {api, content} = fixture();
  for (const label of ['P00065', 'P65', 'R65', 'R00065']) {
    const refs = api.enhancePlayerRefs(content('引用 ' + label + '。'));
    assert.equal(refs.length, 1);
    assert.equal(refs[0].ref.dataset.playerRef, label);
    assert.equal(refs[0].host.textContent, label);
  }
  const original = 'P00065, P00097, P00169, P00151';
  const refs = api.enhancePlayerRefs(content(original));
  assert.equal(refs.length, 1);
  assert.deepEqual(Array.from(refs[0].labels), ['P00065', 'P00097', 'P00169', 'P00151']);
  assert(refs[0].ref.classes.has('r-cluster-pill'));
  assert.equal(refs[0].host.textContent, original);
});

test('all existing separators, mixed prefixes, duplicate aliases and wrapped clusters work', () => {
  const {api, content} = fixture();
  for (const separator of [', ', '、', '，', '/', '和', '与', '及']) {
    const text = ['P00065', 'R65', 'P00097', 'R169', 'P00151'].join(separator);
    const refs = api.enhancePlayerRefs(content('（' + text + '等）'));
    assert.equal(refs.length, 1);
    assert.deepEqual(Array.from(refs[0].labels), ['P00065', 'P00097', 'R169', 'P00151']);
    assert.equal(refs[0].host.textContent, '（' + text + '等）');
    assert.equal(refs[0].ref.children[0].textContent, '4位玩家 ▾');
  }
  const refs = api.enhancePlayerRefs(content('P00065, R65, P65'));
  assert.equal(refs.length, 3, 'aliases of one player must not become a three-player group');
  assert(refs.every(entry => entry.ref.classes.has('r-player-ref')));
});

test('word/path boundaries and excluded elements remain literal; re-enhancement is inert', () => {
  const {api, content} = fixture();
  const invalid = 'AP00065 A_P65 P65b P65_A q1/P65 /P65 _P65 p65 AR65 R65x q1/R65';
  const body = content(invalid);
  assert.equal(api.enhancePlayerRefs(body).length, 0);
  assert.equal(body.node.fragment, undefined);
  assert.equal(api.enhancePlayerRefs(content('P00065, R97, P169', true)).length, 0);
  // Host descendants are excluded by the same closest() guard on the next pass.
  assert.equal(api.enhancePlayerRefs(content('P00065', true)).length, 0);
});

test('mount clicks send P spelling and version context; alias selection highlights both references', async () => {
  const f = fixture();
  const content = f.content('P00065 与 R65');
  f.api.mount(content, f.ctx);
  const hosts = content.node.fragment.children;
  const refs = hosts.map(host => host.shadowRoot.children[0]);
  refs[0].click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.requests.length, 1);
  assert.match(f.requests[0], /\/sources\/player\/P00065\?version=2&history_id=synthetic-report$/);
  assert.equal(f.nodes['report-player-dossier'].hidden, false);
  assert(refs.every(ref => ref.classes.has('is-active')));
  refs[1].click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.requests.length, 1, 'an alias of the already loaded player should reuse the dossier');
  const switcher = f.nodes['report-player-dossier'].querySelector('.source-switcher');
  assert.equal(switcher.children.length, 1);
  assert.equal(switcher.children[0].attrs['aria-pressed'], 'true');
});

test('four-player clusters open a picker and page through every P/R player without losing the group', async () => {
  const f = fixture();
  const labels = ['P00065', 'P00097', 'R169', 'P00151'];
  const content = f.content('P00065, R65, P00097, R169, P00151');
  f.api.mount(content, f.ctx);
  const pill = content.node.fragment.children[0].shadowRoot.children[0];
  pill.click();
  const choices = f.document.body.querySelector('.r-cluster-chips').children;
  assert.deepEqual(choices.map(choice => choice.textContent), labels);
  choices[0].click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(pill.attrs['aria-expanded'], 'false');
  const group = f.nodes['report-player-dossier'].querySelector('.source-group');
  const pager = group.children[0];
  const [position, previous, next] = pager.children;
  for (let index = 0; index < labels.length; index++) {
    assert.equal(position.textContent, `本组 ${index + 1} / 4 位`);
    assert.equal(previous.disabled, index === 0);
    assert.equal(next.disabled, index === 3);
    assert.match(f.requests.at(-1), new RegExp('/player/' + labels[index] + '\\?'));
    assert.equal(group.querySelector('.source-switcher').children[index].attrs['aria-pressed'], 'true');
    if (index < 3) { next.click(); await new Promise(resolve => setImmediate(resolve)); }
  }
  previous.click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(position.textContent, '本组 3 / 4 位');
  assert.match(f.requests.at(-1), /\/player\/R169\?/);
});

test('P player case labels, paragraphs and mixed lists use the same rules as R', () => {
  const sandbox = vm.createContext({});
  const helpers = report.split('// POSTWRITE_PLAYER_CASES_START')[1].split('// POSTWRITE_PLAYER_CASES_END')[0];
  vm.runInContext(helpers, sandbox);
  assert.equal(sandbox.playerCaseLabelKind('典型玩家案例\nP00065：反馈。'), 'inline');
  assert.equal(sandbox.playerCaseLabelKind('典型玩家案例\nR65：反馈。'), 'inline');
  for (const label of ['P00065', 'P65', 'R65']) {
    for (const suffix of ['：反馈', ':反馈', '｜反馈', '|反馈', ' 玩家反馈', '号玩家反馈', ' 反馈']) {
      assert.equal(sandbox.playerCaseBody(new Element('p', label + suffix)), true);
    }
  }
  const list = new Element('ul');
  list.append(new Element('li', 'P00065：第一位。'), new Element('li', 'R97 玩家第二位。'));
  assert.equal(sandbox.playerCaseBody(list), true);
  list.append(new Element('li', '普通分析。'));
  assert.equal(sandbox.playerCaseBody(list), false);
  for (const text of ['AP65：反馈', 'q1/P65：反馈', 'P65x：反馈', '65：反馈']) {
    assert.equal(sandbox.playerCaseBody(new Element('p', text)), false);
  }
});

test('offline export click keys resolve P and R labels to the same embedded dossier', () => {
  const line = template.split('\n').find(line => line.includes('const keyOf ='));
  const sandbox = vm.createContext({});
  vm.runInContext(line + '\nglobalThis.resolveKey = keyOf;', sandbox);
  for (const label of ['P00065', 'P65', 'R00065', 'R65', 'p00065']) {
    assert.equal(sandbox.resolveKey(label), 'R65');
  }
});
