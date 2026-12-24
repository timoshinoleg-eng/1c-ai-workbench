const fs = require('node:fs');
const path = require('node:path');
const { webcrypto } = require('node:crypto');

const root = path.resolve(__dirname, '..', '..', '..');
const output = process.argv[2];
if (!output) throw new Error('output path is required');
const Decisions = require(path.join(root, 'prototypes', 'workbench-desktop', 'decision-core.js'));

(async () => {
  const findingsBytes = fs.readFileSync(path.join(root, 'tests', 'fixtures', 'operator-passport', 'qualified', 'findings.json'));
  const reportBytes = fs.readFileSync(path.join(root, 'tests', 'fixtures', 'operator-passport', 'qualified', 'link-check.json'));
  const findings = JSON.parse(findingsBytes.toString('utf8'));
  const ctx = await Decisions.bind(findingsBytes, reportBytes, webcrypto.subtle);
  let journal = Decisions.empty(ctx);
  findings.findings.forEach((finding, index) => {
    const accepted = finding.id === 'grep-007';
    journal = Decisions.append(ctx, journal, {
      id: finding.id,
      status: accepted ? 'accepted' : 'unresolved',
      accepted_kind: accepted ? 'direct_write' : null,
      note: `Независимо сверено: ${finding.id}.`,
      at: `2026-12-23T01:00:${String(index).padStart(2, '0')}.123456Z`,
    });
  });
  fs.writeFileSync(output, JSON.stringify(journal, null, 2) + '\n');
})().catch((error) => {
  console.error(error && error.stack ? error.stack : String(error));
  process.exitCode = 1;
});
