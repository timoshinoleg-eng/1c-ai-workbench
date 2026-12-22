const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const Review = require('../review-core.js');

const fixture = (name) => fs.readFileSync(path.join(__dirname, '..', 'fixtures', name), 'utf8');
const findingsText = fixture('findings.json');
const reportText = fixture('link-check.json');

function publicFinding(id) {
  return Review.parseFindings(findingsText).findings.find((item) => item.id === id);
}

test('imports the published normal findings and link-check artifacts', () => {
  const findings = Review.parseFindings(findingsText);
  const report = Review.parseLinkCheck(reportText);
  const joined = Review.joinReport(findings, report);
  const rows = Review.viewModel(findings, joined);

  assert.equal(rows.length, 6);
  assert.equal(rows[0].quoteMatched, true);
  assert.equal(rows[0].operatorReviewed, true);
  assert.equal(rows[0].needsReview, true);
  assert.equal(rows[0].link, 'source://synthetic-prihod-2026-12-20/Documents/ПриходТовара/Ext/ObjectModule.bsl#L14-L17');
  assert.deepEqual(Review.summary(rows), { quoteMatched: 4, operatorReviewed: 5, needsReview: 6 });
});

test('a legacy report cannot verify altered finding content', () => {
  const findings = Review.parseFindings(findingsText);
  const original = findings.findings[0];
  const identity = { id: original.id, path: original.path, snapshot: findings.snapshot, provenance: findings.provenance };
  Object.assign(original, {
    quote: 'ПОДМЕНЁННАЯ ЦИТАТА',
    owner: 'подменённый владелец',
    extension_name: 'подменённое расширение',
    line_start: 9999,
    line_end: 9999
  });
  const report = Review.parseLinkCheck(reportText);
  const joined = Review.joinReport(findings, report);
  const row = Review.viewModel(findings, joined)[0];

  assert.deepEqual({ id: original.id, path: original.path, snapshot: findings.snapshot, provenance: findings.provenance }, identity);
  assert.equal(row.quoteMatched, true, 'the imported report still claims a match');
  assert.equal(row.needsReview, true);
  assert.equal(row.quoteVerified, false);
  assert.match(row.attention.join(' '), /SHA-256|содержим/i);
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
