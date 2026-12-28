const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { createHash, webcrypto } = require('node:crypto');
const Review = require('../review-core.js');

const fixture = (name) => fs.readFileSync(path.join(__dirname, '..', 'fixtures', name), 'utf8');
const findingsText = fixture('findings.json');
const reportText = fixture('link-check.json');
const utf8 = (text) => new TextEncoder().encode(text);
const sha256 = (text) => createHash('sha256').update(Buffer.from(text, 'utf8')).digest('hex');

function publicFinding(id) {
  return Review.parseFindings(findingsText).findings.find((item) => item.id === id);
}

test('imports the published normal findings and link-check artifacts', async () => {
  const findings = Review.parseFindings(findingsText);
  const report = Review.parseLinkCheck(reportText);
  const joined = Review.joinReport(findings, report);
  const binding = await Review.findingsBinding(report, utf8(findingsText), webcrypto.subtle);
  const rows = Review.viewModel(findings, joined, binding);

  assert.equal(binding.status, 'matched');
  assert.equal(binding.actual, sha256(findingsText));
  assert.equal(rows.length, 6);
  assert.equal(rows[0].quoteMatched, true);
  assert.equal(rows[0].quoteVerified, true);
  assert.equal(rows[0].operatorReviewed, true);
  assert.equal(rows[0].needsReview, false);
  assert.equal(rows[0].link, 'source://synthetic-prihod-2026-12-20/Documents/ПриходТовара/Ext/ObjectModule.bsl#L14-L17');
  assert.deepEqual(Review.summary(rows), { quoteMatched: 4, operatorReviewed: 5, needsReview: 3 });
});

test('a legacy report imports only as unverified assertions', async () => {
  const findings = Review.parseFindings(findingsText);
  const legacyPayload = JSON.parse(reportText);
  delete legacyPayload.findings_sha256;
  const report = Review.parseLinkCheck(JSON.stringify(legacyPayload));
  const joined = Review.joinReport(findings, report);
  const binding = await Review.findingsBinding(report, utf8(findingsText), webcrypto.subtle);
  const rows = Review.viewModel(findings, joined, binding);

  assert.equal(binding.status, 'legacy');
  assert.equal(rows[0].quoteMatched, true, 'the imported report still claims a match');
  assert.equal(rows[0].quoteVerified, false);
  assert.equal(rows[0].needsReview, true);
  assert.equal(rows.every((row) => row.needsReview), true);
  assert.match(rows[0].attention.join(' '), /SHA-256|содержим/i);
});

test('keeps quote match separate from operator review', () => {
  const findings = Review.parseFindings(findingsText);
  const joined = Review.joinReport(findings, Review.parseLinkCheck(reportText));
  const row = Review.viewModel(findings, joined).find((item) => item.id === 'syn-unconfirmed-branch');

  assert.equal(row.quoteMatched, true);
  assert.equal(row.operatorReviewed, false);
  assert.equal(row.needsReview, true);
});

test('an ambiguous owner requires review even when text and operator status match', () => {
  const findings = Review.parseFindings(findingsText);
  const report = Review.parseLinkCheck(reportText);
  report.results[0].owner = {
    status: 'ambiguous',
    message: 'У пути несколько владельцев в карте модулей; владельца автоматически не выбираю.'
  };
  const row = Review.viewModel(findings, Review.joinReport(findings, report))[0];

  assert.equal(row.quoteMatched, true);
  assert.equal(row.operatorReviewed, true);
  assert.equal(row.ownerAmbiguous, true);
  assert.equal(row.needsReview, true);
  assert.match(row.attention.join(' '), /несколько владельцев/i);
});

test('rejects empty and malformed JSON with a readable error', () => {
  for (const input of ['', '   ', '{broken', '[]', 'null']) {
    assert.throws(() => Review.parseFindings(input), (error) => {
      assert.equal(error.name, 'ReviewInputError');
      assert.match(error.message, /JSON|пуст|объект/i);
      return true;
    });
  }
});

test('rejects unsupported findings and report versions', () => {
  const findings = JSON.parse(findingsText);
  findings.schema_version = 2;
  assert.throws(() => Review.parseFindings(JSON.stringify(findings)), /верси[яю].*2/i);

  const report = JSON.parse(reportText);
  report.schema_version = 2;
  assert.throws(() => Review.parseLinkCheck(JSON.stringify(report)), /верси[яю].*2/i);
});

test('rejects wrong schemas and invalid roots', () => {
  const findings = JSON.parse(findingsText);
  findings.schema = 'other';
  assert.throws(() => Review.parseFindings(JSON.stringify(findings)), /schema/i);
  assert.throws(() => Review.parseFindings('{"schema":"1c-document-passport-findings","schema_version":1}'), /provenance|snapshot|findings/i);
});

test('joins only a complete exact id set without duplicates', () => {
  const findings = Review.parseFindings(findingsText);
  const missing = JSON.parse(reportText);
  missing.results.pop();
  assert.throws(() => Review.joinReport(findings, Review.parseLinkCheck(JSON.stringify(missing))), /набор|отсутств|id/i);

  const duplicate = JSON.parse(reportText);
  duplicate.results[1].id = duplicate.results[0].id;
  assert.throws(() => Review.parseLinkCheck(JSON.stringify(duplicate)), /повтор|duplicate/i);

  const extra = JSON.parse(reportText);
  extra.results.push({ ...extra.results[0], id: 'unknown' });
  assert.throws(() => Review.joinReport(findings, Review.parseLinkCheck(JSON.stringify(extra))), /набор|лишн|unknown/i);
});

test('refuses a report from another snapshot or provenance', () => {
  const findings = Review.parseFindings(findingsText);
  for (const key of ['snapshot_id', 'provenance']) {
    const report = JSON.parse(reportText);
    report[key] = 'another-value';
    assert.throws(() => Review.joinReport(findings, Review.parseLinkCheck(JSON.stringify(report))), /snapshot|provenance|сним|происхож/i);
  }
});

test('refuses a report row whose path does not match its finding', () => {
  const findings = Review.parseFindings(findingsText);
  const report = JSON.parse(reportText);
  report.results[0].path = report.results[1].path;
  assert.throws(
    () => Review.joinReport(findings, Review.parseLinkCheck(JSON.stringify(report))),
    /path|путь/i
  );
});

test('does not create links for arbitrary protocols, absolute paths or traversal', () => {
  const snapshot = { id: 'safe-snapshot' };
  for (const unsafe of ['https://evil.example/a', 'file:///tmp/a', 'C:/private/a', '/etc/passwd', '../secret', 'a/../secret', 'a//b', 'a\nb']) {
    assert.equal(Review.sourceLink(snapshot, { path: unsafe, line_start: 1, line_end: 1 }), null);
  }
  assert.equal(Review.sourceLink(snapshot, { path: 'Documents/A.bsl', line_start: 0, line_end: 2 }), null);
  assert.equal(Review.sourceLink(snapshot, { path: 'Documents/A.bsl', line_start: 3, line_end: 2 }), null);
  assert.equal(Review.sourceLink(snapshot, { path: 'Documents/A.bsl', line_start: 3 }), null);
});

test('normalizes safe Windows separators without opening the path', () => {
  assert.equal(
    Review.sourceLink({ id: 'snap' }, { path: 'Documents\\A.bsl', line_start: 2, line_end: 2 }),
    'source://snap/Documents/A.bsl#L2-L2'
  );
});

test('a missing report never confirms a citation', () => {
  const findings = Review.parseFindings(findingsText);
  const row = Review.viewModel(findings, null)[0];
  assert.equal(row.quoteMatched, false);
  assert.equal(row.operatorReviewed, true);
  assert.equal(row.needsReview, true);
  assert.match(row.attention.join(' '), /отчёт/i);
});

test('public invalid references remain visible but cannot produce a link', () => {
  const findings = Review.parseFindings(findingsText);
  const joined = Review.joinReport(findings, Review.parseLinkCheck(reportText));
  const rows = Review.viewModel(findings, joined);
  assert.equal(rows.find((row) => row.id === 'syn-missing-path').link, null);
  assert.equal(rows.find((row) => row.id === 'syn-bad-range').link, null);
  assert.equal(rows.find((row) => row.id === 'syn-bad-range').needsReview, true);
});


test('altered quote, lines and owner cannot keep positive statuses on a hash mismatch', async () => {
  const original = Review.parseFindings(findingsText);
  const report = Review.parseLinkCheck(reportText);
  const joined = Review.joinReport(original, report);
  const alteredPayload = JSON.parse(findingsText);
  Object.assign(alteredPayload.findings[0], {
    quote: 'ПОДМЕНЁННАЯ ЦИТАТА',
    owner: 'подменённый владелец',
    extension_name: 'подменённое расширение',
    line_start: 9999,
    line_end: 9999
  });
  const alteredText = JSON.stringify(alteredPayload, null, 2) + '\n';
  const altered = Review.parseFindings(alteredText);
  const alteredJoined = Review.joinReport(altered, report);
  const binding = await Review.findingsBinding(report, utf8(alteredText), webcrypto.subtle);
  const row = Review.viewModel(altered, alteredJoined, binding)[0];

  assert.equal(binding.status, 'mismatch');
  assert.equal(joined.get(alteredPayload.findings[0].id).text.status, 'match', 'old report was positive');
  assert.equal(row.quoteMatched, false);
  assert.equal(row.quoteVerified, false);
  assert.equal(row.needsReview, true);
});

test('reordered or reserialized JSON rows have a different byte binding', async () => {
  const report = Review.parseLinkCheck(reportText);
  for (const mutate of [
    (value) => value.findings.reverse(),
    (value) => { value.findings[0].quote += ' '; }
  ]) {
    const payload = JSON.parse(findingsText);
    mutate(payload);
    const alteredText = JSON.stringify(payload, null, 2) + '\n';
    const altered = Review.parseFindings(alteredText);
    const joined = Review.joinReport(altered, report);
    const binding = await Review.findingsBinding(report, utf8(alteredText), webcrypto.subtle);
    assert.equal(binding.status, 'mismatch');
    assert.equal(Review.viewModel(altered, joined, binding).every((row) => row.quoteMatched === false), true);
  }
});

test('mixing two runs cannot establish a content binding', async () => {
  const otherRunText = findingsText.replaceAll('synthetic-prihod-2026-12-20', 'another-run');
  const otherRun = Review.parseFindings(otherRunText);
  const report = Review.parseLinkCheck(reportText);
  const binding = await Review.findingsBinding(report, utf8(otherRunText), webcrypto.subtle);

  assert.equal(binding.status, 'mismatch');
  assert.throws(() => Review.joinReport(otherRun, report), /snapshot|сним/i);
});

test('a present invalid findings hash is rejected', () => {
  for (const invalid of ['not-a-sha256', 'A'.repeat(64), 42, null]) {
    const payload = JSON.parse(reportText);
    payload.findings_sha256 = invalid;
    assert.throws(() => Review.parseLinkCheck(JSON.stringify(payload)), /findings_sha256|SHA-256/i);
  }
});

test('unavailable local SHA-256 is explicit and never counts as a match', async () => {
  const findings = Review.parseFindings(findingsText);
  const report = Review.parseLinkCheck(reportText);
  const joined = Review.joinReport(findings, report);
  const binding = await Review.findingsBinding(report, utf8(findingsText), null);
  const row = Review.viewModel(findings, joined, binding)[0];

  assert.equal(binding.status, 'unavailable');
  assert.equal(binding.actual, null);
  assert.equal(row.quoteMatched, true, 'the report claim remains visible as a claim');
  assert.equal(row.quoteVerified, false);
  assert.equal(row.needsReview, true);
  assert.match(row.attention.join(' '), /SHA-256.*недоступ/i);
});

test('UTF-8 and LF versus CRLF are hashed as exact bytes', async () => {
  const report = Review.parseLinkCheck(reportText);
  const lf = await Review.findingsBinding(report, utf8(findingsText), webcrypto.subtle);
  const crlfText = findingsText.replaceAll('\n', '\r\n');
  const crlf = await Review.findingsBinding(report, utf8(crlfText), webcrypto.subtle);

  assert.deepEqual(Review.parseFindings(crlfText), Review.parseFindings(findingsText));
  assert.equal(lf.status, 'matched');
  assert.equal(lf.actual, sha256(findingsText));
  assert.match(lf.actual, /^[0-9a-f]{64}$/);
  assert.equal(crlf.status, 'mismatch');
  assert.equal(crlf.actual, sha256(crlfText));
  assert.notEqual(crlf.actual, lf.actual);
});

test('a draft subscription without a quote never completes review', async () => {
  const findingsPayload = JSON.parse(findingsText);
  findingsPayload.provenance = 'imported-unreviewed';
  findingsPayload.findings = [{
    id: 'subscription-001',
    status: 'draft',
    kind: 'subscription_handler_candidate',
    subscription: 'ПроведениеПоПодписке',
    event: 'ОбработкаПроведения',
    source: 'Document.ПеремещениеПроб',
    handler_module: 'ПроведениеПоПодписке',
    handler_proc: 'ПроведениеПоПодпискеОбработкаПроведения',
    review_note: 'Владелец, модуль, процедура и строки требуют ручной проверки.'
  }];
  const subscriptionText = JSON.stringify(findingsPayload, null, 2) + '\n';
  const reportPayload = JSON.parse(reportText);
  reportPayload.provenance = 'imported-unreviewed';
  reportPayload.findings_sha256 = sha256(subscriptionText);
  reportPayload.results = [{
    id: 'subscription-001',
    path: null,
    text: { status: 'invalid_reference', message: 'Цитата отсутствует.' },
    files: { status: 'not_checked', message: 'Файл не проверен.' },
    owner: { status: 'not_checked', message: 'Владелец не проверен.' }
  }];
  const findings = Review.parseFindings(subscriptionText);
  const report = Review.parseLinkCheck(JSON.stringify(reportPayload));
  const joined = Review.joinReport(findings, report);
  const binding = await Review.findingsBinding(report, utf8(subscriptionText), webcrypto.subtle);
  const row = Review.viewModel(findings, joined, binding)[0];

  assert.equal(binding.status, 'matched');
  assert.equal(row.quoteMatched, false);
  assert.equal(row.quoteVerified, false);
  assert.equal(row.operatorReviewed, false);
  assert.equal(row.needsReview, true);
});

// WB-82-UI-01: review boundaries are statements of findings.json only.
test('limits model exposes findings.limits boundaries with record counts, never a completeness share', () => {
  const findings = Review.parseFindings(findingsText);
  const model = Review.limitsModel(findings, { status: 'matched' });
  assert.equal(model.state, 'listed');
  assert.equal(model.present, true);
  assert.equal(model.counts.sourceGaps, 1);
  assert.equal(model.counts.closedModules, 1);
  assert.equal(model.counts.total, 2);
  assert.equal(model.unusable, 0);
  assert.equal(model.reportBound, true);
  assert.equal(model.sourceGaps[0].kind, 'source_gaps');
  assert.equal(model.sourceGaps[0].what, 'модуль менеджера документа');
  assert.equal(model.closedModules[0].kind, 'closed_modules');
  assert.equal(model.closedModules[0].module, 'FormModule');
  assert.equal(model.closedModules[0].path, 'Documents/ПриходТовара/Forms/ФормаДокумента/Ext/Form/Module.bsl');
  assert.equal(JSON.stringify(model).includes('%'), false, 'boundaries are counted, not a percentage');
});

test('absent, unreadable and empty limits stay distinguishable from completeness', () => {
  const absentPayload = JSON.parse(findingsText);
  delete absentPayload.limits;
  const absent = Review.limitsModel(absentPayload, { status: 'matched' });
  assert.equal(absent.state, 'absent');
  assert.equal(absent.present, false);
  assert.equal(absent.counts.total, 0);

  const unreadable = Review.limitsModel({ ...JSON.parse(findingsText), limits: 'нет' }, { status: 'matched' });
  assert.equal(unreadable.state, 'unreadable');
  assert.equal(unreadable.counts.total, 0);

  const empty = Review.limitsModel({ ...JSON.parse(findingsText), limits: { source_gaps: [], closed_modules: [] } }, { status: 'matched' });
  assert.equal(empty.state, 'empty');
  assert.equal(empty.counts.total, 0);

  const malformed = Review.limitsModel({ ...JSON.parse(findingsText), limits: { source_gaps: 'нет', closed_modules: [null, 7] } }, { status: 'matched' });
  assert.equal(malformed.state, 'empty');
  assert.equal(malformed.malformed, true);
  assert.equal(malformed.unusable, 3);
  assert.equal(malformed.counts.total, 0);
});

test('an unbound or invalid pair never marks boundaries as confirmed by the report', () => {
  const findings = Review.parseFindings(findingsText);
  for (const status of ['no-report', 'pending', 'mismatch', 'legacy', 'unavailable', 'invalid', 'not-applied']) {
    const model = Review.limitsModel(findings, { status });
    assert.equal(model.reportBound, false, status);
    assert.equal(model.bindingStatus, status);
    assert.equal(model.state, 'listed');
  }
  assert.equal(Review.limitsModel(findings, null).bindingStatus, 'no-report');
  assert.equal(Review.limitsModel(null, { status: 'matched' }).state, 'absent');
});

test('limit warnings fire only on exact path or name equality', () => {
  const findings = Review.parseFindings(findingsText);
  const payload = JSON.parse(findingsText);
  payload.limits = {
    source_gaps: [
      { what: 'AccumulationRegister.ОстаткиТоваров', note: 'Профиль MCP сообщил имя регистра, но не источник.' },
      { what: 'Documents/ПриходТовара.xml', note: 'Путь без однозначного владельца.' },
      { what: 'get_event_subscriptions', note: 'Ответ подписок неполон.' }
    ],
    closed_modules: [
      { module: 'ObjectModule', path: 'Documents/ПриходТовара/Ext/ObjectModule.bsl', note: 'Модуль не индексирован.' }
    ]
  };
  const model = Review.limitsModel(payload, { status: 'matched' });
  const base = findings.findings.find((item) => item.id === 'syn-base-write');
  const warnings = Review.limitWarnings(model, base);
  assert.deepEqual(warnings.map((item) => item.kind), ['source_gap', 'closed_module']);
  assert.equal(warnings[0].what, 'AccumulationRegister.ОстаткиТоваров');
  assert.equal(warnings[1].path, 'Documents/ПриходТовара/Ext/ObjectModule.bsl');

  const other = findings.findings.find((item) => item.id === 'syn-missing-path');
  assert.deepEqual(Review.limitWarnings(model, other), [], 'no fuzzy match on a different register');
  assert.deepEqual(Review.limitWarnings(null, base), []);
  assert.deepEqual(Review.limitWarnings(Review.limitsModel(findings, { status: 'matched' }), base), []);
  assert.deepEqual(Review.limitWarnings(model, null), []);
});

test('limit text is preserved verbatim and truncated to a bounded length', () => {
  const payload = JSON.parse(findingsText);
  const marker = '<img src=x onerror="alert(1)">';
  payload.limits = { source_gaps: [{ what: 'пробел с разметкой', note: marker + 'x'.repeat(5000) }], closed_modules: [] };
  const model = Review.limitsModel(payload, { status: 'matched' });
  assert.equal(model.sourceGaps[0].what, 'пробел с разметкой');
  assert.equal(model.sourceGaps[0].note.slice(0, marker.length), marker);
  assert.equal(model.sourceGaps[0].note.length, 4000);
  assert.deepEqual(Review.limitWarnings(model, { path: 'Documents/ПриходТовара/Ext/ObjectModule.bsl' }), []);
});
