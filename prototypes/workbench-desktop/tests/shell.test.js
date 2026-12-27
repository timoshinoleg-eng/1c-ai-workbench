const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const read = (name) => fs.readFileSync(path.join(__dirname, '..', name), 'utf8');

function harness() {
  const nodes = new Map();
  const listeners = new Map();
  const document = { addEventListener(name, cb) { listeners.set(name, cb); }, activeElement: null };
  function node(tag = 'div') {
    return {
      tagName: tag.toUpperCase(), dataset: {}, attributes: new Map(), style: {}, children: [],
      addEventListener(name, cb) { this['on' + name] = cb; },
      setAttribute(name, value) { this.attributes.set(name, value); },
      getAttribute(name) { return this.attributes.get(name); },
      appendChild(child) { this.children.push(child); },
      replaceChildren(...children) { this.children = children; },
      querySelector() { return null; },
      focus() { document.activeElement = this; },
    };
  }
  document.documentElement = node('html');
  document.createElement = node;
  document.createTextNode = (text) => ({ textContent: text });
  document.querySelectorAll = () => [];
  document.getElementById = (id) => {
    if (!nodes.has(id)) nodes.set(id, node());
    return nodes.get(id);
  };
  const timers = [];
  const local = new Map();
  const window = {};
  const context = { document, window, location: { hash: '', search: '' }, URLSearchParams,
    localStorage: { setItem: (k, v) => local.set(k, v), getItem: (k) => local.get(k) },
    setTimeout(cb) { timers.push(cb); return timers.length; }, clearTimeout() {}, };
  const tickAll = () => { while (timers.length) timers.shift()(); };
  const $ = document.getElementById;
  return { context, document, window, $, local, listeners, tickAll };
}

test('synthetic wizard waits on H2; Enter-compatible button opens search and restores focus', () => {
  const h = harness();
  const script = [...read('index.html').matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)[1];
  // Execute the actual page script, driving its registered DOM events.
  vm.runInNewContext(script, h.context);
  h.$('try-example').onclick();
  h.tickAll();
  assert.equal(h.window.__demo.phase, 'index-ready');
  assert.equal(h.$('index-ready').hidden, false);
  assert.equal(h.$('work').hidden, true);
  assert.equal(h.document.activeElement, h.$('open-workbench'));
  h.$('open-workbench').onclick();
  assert.equal(h.window.__demo.phase, 'ready');
  assert.equal(h.$('work').hidden, false);
  assert.equal(h.document.activeElement, h.$('search'));
});

test('both pages reuse shared palette and theme toggle; theme changes remain local', () => {
  for (const file of ['index.html', 'review.html']) {
    assert.match(read(file), /href="shell-theme.css"/);
    assert.match(read(file), /src="shell-theme.js"/);
    assert.match(read(file), /id="theme-toggle"/);
  }
  const h = harness();
  vm.runInNewContext(read('shell-theme.js'), h.context);
  h.listeners.get('DOMContentLoaded')();
  assert.equal(h.document.documentElement.getAttribute('data-theme'), 'light');
  h.$('theme-toggle').onclick();
  assert.equal(h.document.documentElement.getAttribute('data-theme'), 'dark');
  assert.equal(h.$('theme-toggle').getAttribute('aria-pressed'), 'true');
  assert.equal(h.local.get('workbench-desktop-theme'), 'dark');
  assert.match(read('review.css'), /\.topbar\s*\{[^}]*height:\s*36px/);
});
