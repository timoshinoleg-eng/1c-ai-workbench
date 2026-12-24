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
    if (!nodes.has(id)) nodes.set(id, { textContent: '', value: '', className: '', hidden: false, disabled: false, dataset: {}, style: {},
      focus() {}, select() {}, replaceChildren() {}, append() {}, appendChild() {}, setAttribute() {}, getAttribute() { return null; }, querySelector() { return null; }, addEventListener() {} });
    return nodes.get(id);
  };
  const window = { WorkbenchReview: Review, WorkbenchDecisions: decider, crypto: webcrypto };
  let confirmFn = null;
  window.confirm = (msg) => confirmFn ? confirmFn(msg) : true;
  const exports = [];
  let lastBlob;
  // Only the DOM renderer is replaced: exercise production import/generation and decision handlers.
  const checked = source.replace('function renderAll() {', 'function originalRenderAll() {').replace(
    "  $('import-findings').addEventListener",
    "  function renderAll(){ state.rows=Review.viewModel(state.findings,state.joined,state.binding); state.selectedId=state.rows[0]?.id; } window.harness={state,selectRow,importFindings,importReport,prepareDecisions,recordDecision,importDecisions,exportDecisions};\n  $('import-findings').addEventListener");
  vm.runInNewContext(checked, { window, document: { getElementById: $, body: { append() {} },
    createElement: (tag) => tag === 'a' ? { click() { exports.push({ name: this.download, blob: lastBlob }); }, remove() {} } : ({ textContent: '', value: '', className: '', dataset: {}, style: {}, setAttribute() {}, append() {}, appendChild() {}, addEventListener() {}, remove() {} }) },
    URL: { createObjectURL(blob) { lastBlob = blob; return 'blob:stub'; }, revokeObjectURL() {} },
    Blob, setTimeout: (cb) => cb(), TextDecoder, Uint8Array });
  return { ...window.harness, $, exports, setConfirm(fn) { confirmFn = fn; } };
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


test('partial final export is refused, draft can be resumed, full export downloads a new JSON', async () => {
  const h = setup();
  await h.importFindings(file(findings));
  await h.importReport(file(report));
  await h.prepareDecisions();
  assert.equal(h.$('export-draft-decisions').disabled, true, 'empty draft is not downloadable');
  h.exportDecisions(true);
  assert.equal(h.exports.length, 0);
  h.selectRow('syn-base-write', false);
  h.$('decision-status').value = 'accepted';
  h.$('decision-kind').value = 'direct_write';
  h.$('decision-note').value = 'Эксперт проверил запись';
  h.recordDecision();
  assert.equal(h.state.decisionJournal.events.length, 1);

  // Only 1 of 6 findings decided: export button disabled AND direct exportDecisions() refuses.
  assert.equal(h.$('export-decisions').disabled, true);
  assert.match(h.$('decision-export-hint').textContent, /без решения|неполн|5 из 6/);
  h.exportDecisions();
  assert.equal(h.exports.length, 0);
  assert.match(h.$('error').textContent, /неполн|без решения|не выгружен/);

  assert.equal(h.$('export-draft-decisions').disabled, false);
  h.exportDecisions(true);
  assert.equal(h.exports.length, 1);
  assert.match(h.exports[0].name, /^operator-decisions-draft-[0-9a-f-]+\.json$/);
  assert.match(h.$('live-status').textContent, /Проверьте сохранение/);
  assert.equal(h.state.decisionDirty, true, 'browser click is not evidence of saved file');
  const draft = await h.exports[0].blob.text();
  const resume = setup();
  await resume.importFindings(file(findings));
  await resume.importReport(file(report));
  await resume.prepareDecisions();
  await resume.importDecisions(file(Buffer.from(draft)));
  assert.equal(resume.state.decisionJournal.events.length, 1);
  assert.equal(resume.state.decisionDirty, false, 'actual import represents a persisted journal');
  assert.equal(resume.$('export-decisions').disabled, true);

  // Cover remaining 5 findings (re-deciding an existing finding must not count as extra coverage).
  h.selectRow('syn-base-write', false);
  h.$('decision-status').value = 'unresolved';
  h.$('decision-note').value = 'Уточнено: не принято';
  h.recordDecision();
  assert.equal(h.$('export-decisions').disabled, true, 're-deciding same id still leaves 5 undecided');
  for (const id of ['syn-ext-write', 'syn-register-declared', 'syn-unconfirmed-branch', 'syn-missing-path', 'syn-bad-range']) {
    h.selectRow(id, false);
    h.$('decision-status').value = 'rejected';
    h.$('decision-note').value = 'Отклонено: ' + id;
    h.recordDecision();
  }
  assert.equal(h.$('export-decisions').disabled, false);
  assert.equal(h.$('export-draft-decisions').disabled, true, 'completed journal uses final export');
  h.exportDecisions(true);
  assert.equal(h.exports.length, 1);
  assert.match(h.$('decision-summary').textContent, /Принято: 0/);
  assert.match(h.$('decision-summary').textContent, /Без решения: 0/);

  const original = JSON.stringify(h.state.findings);
  h.exportDecisions();
  h.exportDecisions();
  assert.equal(h.exports.length, 3);
  assert.equal(JSON.stringify(h.state.findings), original, 'export never rewrites input findings');
  assert.match(h.exports[1].name, /^operator-decisions-[0-9a-f-]+\.json$/);
  assert.notEqual(h.exports[1].name, h.exports[2].name);
  const downloaded = await h.exports[1].blob.text();
  assert.equal(JSON.parse(downloaded).events.length, 7);

  // Importing a saved journal into a non-empty session is still blocked.
  const empty = Decisions.empty(h.state.decisionContext);
  await h.importDecisions(file(Buffer.from(JSON.stringify(empty))));
  assert.equal(h.state.decisionJournal.events.length, 7);

  const newSession = setup();
  await newSession.importFindings(file(findings));
  await newSession.importReport(file(report));
  await newSession.prepareDecisions();
  await newSession.importDecisions(file(Buffer.from(downloaded)));
  assert.equal(newSession.state.decisionJournal.events.length, 7);
});

test('repeated import with an unsaved journal requires confirmation; cancel keeps it, confirm resets with visible notice', async () => {
  const h = setup();
  let confirmCalls = 0;
  let answer = false;
  h.windowConfirm = (msg) => { confirmCalls++; h.lastConfirmMessage = msg; return answer; };
  // setup() closes over window; attach confirm via harness state window reference:
  h.setConfirm(h.windowConfirm);

  await h.importFindings(file(findings));
  await h.importReport(file(report));
  await h.prepareDecisions();
  h.selectRow('syn-base-write', false);
  h.$('decision-status').value = 'rejected';
  h.$('decision-note').value = 'Несохранённое решение';
  h.recordDecision();
  assert.equal(h.state.decisionJournal.events.length, 1);

  // Operator cancels dialog on repeated report import -> nothing lost, binding untouched.
  answer = false;
  await h.importReport(file(report));
  assert.equal(confirmCalls, 1);
  assert.match(h.lastConfirmMessage, /журнал|решени/i);
  assert.ok(h.state.decisionJournal);
  assert.equal(h.state.decisionJournal.events.length, 1);
  assert.equal(h.state.binding.status, 'matched');

  // Operator cancels repeated findings import -> journal kept.
  await h.importFindings(file(findings));
  assert.equal(confirmCalls, 2);
  assert.equal(h.state.decisionJournal.events.length, 1);

  // Operator accepts reset on changed report -> journal cleared and explicit notice shown.
  answer = true;
  await h.importReport(file(Buffer.concat([report, Buffer.from('\n')])));
  assert.equal(confirmCalls, 3);
  assert.equal(h.state.decisionJournal, null);
  assert.equal(h.$('journal-reset-notice').hidden, false);
  assert.match(h.$('journal-reset-notice').textContent, /сброшен|сброшен/i);
  assert.match(h.$('live-status').textContent, /журнал/i);

  // Starting a fresh journal clears the notice; clicking download alone is not proof of saving.
  await h.importReport(file(report));
  await h.prepareDecisions();
  assert.equal(h.$('journal-reset-notice').hidden, true);
  h.selectRow('syn-base-write', false);
  h.$('decision-status').value = 'rejected';
  h.$('decision-note').value = 'Отклонено';
  h.recordDecision();
  for (const id of ['syn-ext-write', 'syn-register-declared', 'syn-unconfirmed-branch', 'syn-missing-path', 'syn-bad-range']) {
    h.selectRow(id, false);
    h.$('decision-status').value = 'rejected';
    h.$('decision-note').value = 'Отклонено ' + id;
    h.recordDecision();
  }
  assert.equal(h.$('export-decisions').disabled, false);
  h.exportDecisions();
  assert.equal(h.exports.length, 1);
  const beforeConfirm = confirmCalls;
  answer = false;
  await h.importReport(file(report));
  assert.equal(confirmCalls, beforeConfirm + 1, 'download request cannot bypass discard confirmation');
  assert.equal(h.state.decisionJournal.events.length, 6);
  answer = true;
  await h.importReport(file(report));
  assert.equal(confirmCalls, beforeConfirm + 2);
  assert.equal(h.state.decisionJournal, null);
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

test('stale journal file read cannot write decisions into a newer session after input replacement', async () => {
  const ctx = await Decisions.bind(findings, report, webcrypto.subtle);
  let saved = Decisions.append(ctx, Decisions.empty(ctx), {
    id: 'syn-base-write', status: 'accepted', accepted_kind: 'direct_write', note: 'Старый журнал',
    at: '2026-12-23T00:00:00.000Z'
  });
  saved = JSON.stringify(saved);

  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const h = setup();
  await h.importFindings(file(findings));
  await h.importReport(file(report));
  await h.prepareDecisions();
  const slowFile = { name: 'slow-decisions.json', size: saved.length, arrayBuffer: async () => { await gate; return Buffer.from(saved); } };
  const pending = h.importDecisions(slowFile);
  assert.equal(h.state.decisionBusy, true);
  // Replace input files while the journal file read is still pending (journal empty -> no confirm prompt).
  await h.importReport(file(Buffer.concat([report, Buffer.from('\n')])));
  await h.importReport(file(report));
  await h.prepareDecisions();
  release();
  await pending;
  assert.equal(h.state.decisionJournal.events.length, 0, 'stale journal read must not populate newer journal');
});
