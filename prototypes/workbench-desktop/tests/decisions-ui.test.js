const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const { webcrypto } = require('node:crypto');
const Review = require('../review-core.js');
const Decisions = require('../decision-core.js');
const findings = fs.readFileSync(path.join(__dirname, '../fixtures/findings.json'));
const report = fs.readFileSync(path.join(__dirname, '../fixtures/link-check.json'));
const source = fs.readFileSync(path.join(__dirname, '../review.js'), 'utf8');
const file = (bytes) => ({ name: 'fixture.json', size: bytes.length, arrayBuffer: async () => bytes });

function setup(decider = Decisions) {
  const nodes = new Map();
  const $ = (id) => {
    if (!nodes.has(id)) nodes.set(id, { textContent: '', value: '', hidden: false, disabled: false,
      focus() {}, replaceChildren() {}, append() {}, addEventListener() {} });
    return nodes.get(id);
  };
  const window = { WorkbenchReview: Review, WorkbenchDecisions: decider, crypto: webcrypto };
  const exports = [];
  let lastBlob;
  // Only the DOM renderer is replaced: exercise production import/generation and decision handlers.
  const checked = source.replace('function renderAll() {', 'function originalRenderAll() {').replace(
    "  $('import-findings').addEventListener",
    "  function renderAll(){ state.rows=Review.viewModel(state.findings,state.joined,state.binding); state.selectedId=state.rows[0]?.id; } window.harness={state,importFindings,importReport,prepareDecisions,recordDecision,importDecisions,exportDecisions};\n  $('import-findings').addEventListener");
  vm.runInNewContext(checked, { window, document: { getElementById: $, body: { append() {} },
    createElement: (tag) => tag === 'a' ? { click() { exports.push({ name: this.download, blob: lastBlob }); }, remove() {} } : ({}) },
    URL: { createObjectURL(blob) { lastBlob = blob; return 'blob:stub'; }, revokeObjectURL() {} },
    Blob, setTimeout: (cb) => cb(), TextDecoder, Uint8Array });
  return { ...window.harness, $, exports };
}

test('operator decisions never rewrite findings; report replacement clears draft journal', async () => {
  const h = setup();
  await h.importFindings(file(findings));
  await h.importReport(file(report));
  await h.prepareDecisions();
  h.$('decision-status').value = 'accepted';
  h.$('decision-kind').value = 'direct_write';
  h.$('decision-note').value = 'Эксперт проверил запись';
  const original = JSON.stringify(h.state.findings);
  h.recordDecision();
  assert.equal(h.state.decisionJournal.events.length, 1);
  assert.equal(JSON.stringify(h.state.findings), original);
  await h.importReport(file(report));
  assert.equal(h.state.decisionJournal, null);
});

test('a stale decision binding cannot restore a journal after new input', async () => {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const slow = { ...Decisions, async bind(...args) { const ctx = await Decisions.bind(...args); await gate; return ctx; } };
  const h = setup(slow);
  await h.importFindings(file(findings));
  await h.importReport(file(report));
  const pending = h.prepareDecisions();
  await h.importFindings(file(findings));
  release();
  await pending;
  assert.equal(h.state.decisionContext, null);
  assert.equal(h.state.decisionJournal, null);
});


test('explicit export downloads a new decisions JSON, and a nonempty history cannot be silently replaced', async () => {
  const h = setup();
  await h.importFindings(file(findings));
  await h.importReport(file(report));
  await h.prepareDecisions();
  h.$('decision-status').value = 'accepted';
  h.$('decision-kind').value = 'direct_write';
  h.$('decision-note').value = 'Эксперт проверил запись';
  h.recordDecision();
  h.exportDecisions();
  h.exportDecisions();
  assert.equal(h.exports.length, 2);
  assert.match(h.exports[0].name, /^operator-decisions-[0-9a-f-]+\.json$/);
  assert.notEqual(h.exports[0].name, h.exports[1].name);
  const downloaded = await h.exports[0].blob.text();
  assert.equal(JSON.parse(downloaded).events[0].accepted_kind, 'direct_write');
  const empty = Decisions.empty(h.state.decisionContext);
  await h.importDecisions(file(Buffer.from(JSON.stringify(empty))));
  assert.equal(h.state.decisionJournal.events.length, 1);
  const newSession = setup();
  await newSession.importFindings(file(findings));
  await newSession.importReport(file(report));
  await newSession.prepareDecisions();
  await newSession.importDecisions(file(Buffer.from(downloaded)));
  assert.equal(newSession.state.decisionJournal.events.length, 1);
});

test('import from a different link-check byte identity yields no history', async () => {
  const ctx = await Decisions.bind(findings, report, webcrypto.subtle);
  const journal = Decisions.append(ctx, Decisions.empty(ctx), {
    id: 'syn-base-write', status: 'accepted', accepted_kind: 'direct_write', note: 'Проверено',
    at: '2026-12-23T00:00:00.000Z'
  });
  const h = setup();
  await h.importFindings(file(findings));
  await h.importReport(file(Buffer.concat([report, Buffer.from('\n')])));
  await h.prepareDecisions();
  await h.importDecisions(file(Buffer.from(JSON.stringify(journal))));
  assert.equal(h.state.decisionJournal.events.length, 0);
  assert.match(h.$('error').textContent, /SHA-256/);
});
