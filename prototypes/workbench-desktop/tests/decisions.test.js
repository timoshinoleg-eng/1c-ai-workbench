const { test } = require('node:test');
const assert = require('node:assert/strict');
const { webcrypto, createHash } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const Decisions = require('../decision-core.js');
const load = (name) => fs.readFileSync(path.join(__dirname, '../fixtures', name));
const findings = load('findings.json');
const report = load('link-check.json');
const at = '2026-12-23T00:00:00.000Z';

async function bound(f = findings, r = report) {
  return Decisions.bind(f, r, webcrypto.subtle);
}
function add(ctx, journal, id, status, kind = null) {
  return Decisions.append(ctx, journal, { id, status, accepted_kind: kind, note: 'Сверено оператором', at });
}

test('decision history binds exact bytes of both files and preserves immutable history', async () => {
  const ctx = await bound();
  const blank = Decisions.empty(ctx);
  const accepted = add(ctx, blank, 'syn-base-write', 'accepted', 'direct_write');
  const updated = add(ctx, accepted, 'syn-base-write', 'rejected');
  assert.equal(blank.events.length, 0);
  assert.equal(accepted.events.length, 1);
  assert.equal(updated.events.length, 2);
  assert.equal(updated.events[1].previous_sequence, 1);
  assert.equal(updated.findings_sha256, createHash('sha256').update(findings).digest('hex'));
  assert.equal(updated.link_check_sha256, createHash('sha256').update(report).digest('hex'));
  assert.deepEqual(Decisions.parse(ctx, JSON.stringify(updated)), updated);
  assert.deepEqual(load('findings.json'), findings);
  assert.deepEqual(load('link-check.json'), report);
});

test('changed report bytes invalidate prior decisions even when finding hash still matches', async () => {
  const ctx = await bound();
  const journal = add(ctx, Decisions.empty(ctx), 'syn-base-write', 'accepted', 'direct_write');
  const modifiedReport = Buffer.concat([report, Buffer.from('\n')]);
  const changed = await bound(findings, modifiedReport);
  assert.throws(() => Decisions.parse(changed, JSON.stringify(journal)), /SHA-256/);
});

test('old, mismatched or unavailable SHA bindings cannot create a decision session', async () => {
  await assert.rejects(() => bound(Buffer.concat([findings, Buffer.from('\n')]), report), /SHA-256/);
  const legacy = JSON.parse(report); delete legacy.findings_sha256;
  await assert.rejects(() => bound(findings, Buffer.from(JSON.stringify(legacy))), /SHA-256/);
  await assert.rejects(() => Decisions.bind(findings, report, null), /SHA-256/);
});

test('accepted requires explicit compatible kind and complete, bound evidence', async () => {
  const ctx = await bound();
  for (const [id, kind] of [['syn-base-write', null], ['syn-base-write', 'subscription_handler'],
    ['syn-missing-path', 'direct_write'], ['syn-bad-range', 'direct_write'], ['syn-unconfirmed-branch', 'direct_write']]) {
    assert.throws(() => add(ctx, Decisions.empty(ctx), id, 'accepted', kind));
  }
  const rejected = add(ctx, Decisions.empty(ctx), 'syn-missing-path', 'unresolved');
  assert.equal(rejected.events[0].status, 'unresolved');
  const changed = JSON.parse(report);
  changed.results[0].owner.status = 'ambiguous';
  const other = await bound(findings, Buffer.from(JSON.stringify(changed)));
  assert.throws(() => add(other, Decisions.empty(other), 'syn-base-write', 'accepted', 'direct_write'));
});

test('import rejects unknown ids, corrupted history, unsupported statuses and missing notes', async () => {
  const ctx = await bound();
  const journal = add(ctx, Decisions.empty(ctx), 'syn-base-write', 'accepted', 'direct_write');
  for (const bad of [
    { ...journal.events[0], id: 'foreign' },
    { ...journal.events[0], sequence: 9 },
    { ...journal.events[0], previous_sequence: 1 },
    { ...journal.events[0], status: 'confirmed' },
    { ...journal.events[0], note: ' ' },
  ]) {
    assert.throws(() => Decisions.parse(ctx, JSON.stringify({ ...journal, events: [bad] })));
  }
});

test('decision timestamps accept valid UTC ISO forms and reject impossible instants', async () => {
  const ctx = await bound();
  for (const timestamp of ['2026-12-23T00:00:00Z', '2026-12-23T00:00:00.1Z', '2026-12-23T00:00:00.123456Z']) {
    const journal = Decisions.append(ctx, Decisions.empty(ctx), {
      id: 'syn-base-write', status: 'rejected', accepted_kind: null,
      note: 'Сверено оператором', at: timestamp
    });
    assert.equal(journal.events[0].at, timestamp);
    assert.deepEqual(Decisions.parse(ctx, JSON.stringify(journal)), journal);
  }
  for (const timestamp of ['2026-02-30T00:00:00Z', '2026-12-23T24:00:00Z', '2026-12-23T00:00:00.1234567Z']) {
    assert.throws(() => Decisions.append(ctx, Decisions.empty(ctx), {
      id: 'syn-base-write', status: 'rejected', accepted_kind: null,
      note: 'Сверено оператором', at: timestamp
    }), /ISO UTC/);
  }
});

test('bundled prototype fixtures keep exact LF bytes bound by findings_sha256', () => {
  const expected = JSON.parse(report.toString('utf8')).findings_sha256;
  assert.equal(createHash('sha256').update(findings).digest('hex'), expected,
    'fixtures/findings.json bytes differ from findings_sha256 (check .gitattributes eol=lf on Windows autocrlf)');
});

test('summarize separates latest dispositions, explicit unresolved and undecided findings', async () => {
  const ctx = await bound();
  let j = Decisions.empty(ctx);
  let s = Decisions.summarize(ctx, j);
  assert.equal(s.totalFindings, 6);
  assert.equal(s.covered, 0);
  assert.equal(s.undecided, 6);
  assert.equal(s.complete, false);
  assert.match(Decisions.dispositionText(s), /неполн|без решения/);

  j = add(ctx, j, 'syn-base-write', 'accepted', 'direct_write');
  s = Decisions.summarize(ctx, j);
  assert.equal(s.accepted, 1);
  assert.equal(s.covered, 1);
  assert.equal(s.undecided, 5);
  assert.equal(s.complete, false);
  assert.equal(s.undecidedIds.length, 5);
  assert.ok(!s.undecidedIds.includes('syn-base-write'));

  // Re-decision changes latest outcome without increasing covered count
  j = add(ctx, j, 'syn-base-write', 'rejected');
  s = Decisions.summarize(ctx, j);
  assert.equal(s.events, 2);
  assert.equal(s.covered, 1);
  assert.equal(s.accepted, 0);
  assert.equal(s.rejected, 1);
  assert.equal(s.undecided, 5);

  // Explicit unresolved is not the same as never-decided
  j = add(ctx, j, 'syn-ext-write', 'unresolved');
  s = Decisions.summarize(ctx, j);
  assert.equal(s.unresolved, 1);
  assert.equal(s.undecided, 4);

  // Complete all-rejected journal matches PR50 zero-accepted wording
  let allRejected = Decisions.empty(ctx);
  for (const id of ['syn-base-write', 'syn-ext-write', 'syn-register-declared', 'syn-unconfirmed-branch', 'syn-missing-path', 'syn-bad-range']) {
    allRejected = add(ctx, allRejected, id, 'rejected');
  }
  const sr = Decisions.summarize(ctx, allRejected);
  assert.equal(sr.complete, true);
  assert.equal(sr.undecided, 0);
  assert.equal(sr.accepted, 0);
  assert.equal(sr.rejected, 6);
  assert.equal(Decisions.dispositionText(sr), 'Подтверждённых находок нет; все находки отклонены экспертом; не разрешено: 0');

  // Complete all-unresolved journal matches PR50 wording and is distinct from all-rejected
  let allUnresolved = Decisions.empty(ctx);
  for (const id of ['syn-base-write', 'syn-ext-write', 'syn-register-declared', 'syn-unconfirmed-branch', 'syn-missing-path', 'syn-bad-range']) {
    allUnresolved = add(ctx, allUnresolved, id, 'unresolved');
  }
  const su = Decisions.summarize(ctx, allUnresolved);
  assert.equal(su.complete, true);
  assert.equal(Decisions.dispositionText(su), 'Подтверждённых находок нет; экспертная сверка не завершена; не разрешено: 6');

  // Accepted>0 disposition never claims a verified final passport on its own
  let oneAcc = add(ctx, allUnresolved, 'syn-base-write', 'accepted', 'direct_write');
  const sa = Decisions.summarize(ctx, oneAcc);
  assert.match(Decisions.dispositionText(sa), /Принято экспертом: 1/);
  assert.doesNotMatch(Decisions.dispositionText(sa), /ИТОГОВЫЙ/);
});

test('summarize handles an empty findings array as complete zero-finding journal', async () => {
  const fObj = JSON.parse(findings.toString('utf8'));
  fObj.findings = [];
  const fBytes = Buffer.from(JSON.stringify(fObj, null, 2) + '\n');
  const rObj = JSON.parse(report.toString('utf8'));
  rObj.results = [];
  rObj.findings_sha256 = createHash('sha256').update(fBytes).digest('hex');
  const rBytes = Buffer.from(JSON.stringify(rObj, null, 2) + '\n');
  const ctx = await Decisions.bind(fBytes, rBytes, webcrypto.subtle);
  const s = Decisions.summarize(ctx, Decisions.empty(ctx));
  assert.equal(s.complete, true);
  assert.equal(s.totalFindings, 0);
  assert.equal(Decisions.dispositionText(s), 'Подтверждённых находок нет; нет находок для экспертной сверки; не разрешено: 0');
});

test('acceptanceBlockers explains disabled acceptance and matches allowedKinds exactly', async () => {
  const ctx = await bound();
  assert.deepEqual(Decisions.acceptanceBlockers(ctx, 'syn-base-write'), []);
  assert.ok(Decisions.acceptanceBlockers(ctx, 'syn-unconfirmed-branch').some((m) => /вид|контракт|подписк|перехват/i.test(m)));
  assert.ok(Decisions.acceptanceBlockers(ctx, 'syn-bad-range').some((m) => /цитат|ссылк|текст|строк|путь/i.test(m)));

  const changed = JSON.parse(report.toString('utf8'));
  changed.results.find((r) => r.id === 'syn-base-write').owner = { status: 'ambiguous', message: 'несколько владельцев' };
  const amb = await bound(findings, Buffer.from(JSON.stringify(changed)));
  const reasons = Decisions.acceptanceBlockers(amb, 'syn-base-write');
  assert.ok(reasons.some((m) => /владел/i.test(m) && /неоднознач/i.test(m)), reasons.join(' | '));

  const qDir = path.resolve(__dirname, '../../../tests/fixtures/operator-passport/qualified');
  const qf = fs.readFileSync(path.join(qDir, 'findings.json'));
  const qr = fs.readFileSync(path.join(qDir, 'link-check.json'));
  const qctx = await bound(qf, qr);
  for (const id of ['syn-base-write', 'syn-ext-write', 'syn-register-declared', 'syn-unconfirmed-branch', 'syn-missing-path', 'syn-bad-range']) {
    assert.equal(Decisions.acceptanceBlockers(ctx, id).length === 0, Decisions.allowedKinds(ctx, id).length > 0);
  }
  for (const item of JSON.parse(qf.toString('utf8')).findings) {
    assert.equal(Decisions.acceptanceBlockers(qctx, item.id).length === 0, Decisions.allowedKinds(qctx, item.id).length > 0, item.id);
  }
});

test('legacy register declaration is reviewable but has no qualified XML evidence', async () => {
  const ctx = await bound();
  assert.deepEqual(Decisions.allowedKinds(ctx, 'syn-register-declared'), []);
  assert.equal(add(ctx, Decisions.empty(ctx), 'syn-register-declared', 'unresolved').events.length, 1);
});
