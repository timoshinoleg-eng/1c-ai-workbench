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
