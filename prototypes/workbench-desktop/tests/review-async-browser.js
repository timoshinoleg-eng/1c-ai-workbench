const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { test, before, after } = require('node:test');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

const root = path.resolve(__dirname, '..');
const fixture = (name) => path.join(root, 'fixtures', name);
const url = pathToFileURL(path.join(root, 'review.html')).href;
const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'workbench-review-async-'));
const tampered = JSON.parse(fs.readFileSync(fixture('findings.json'), 'utf8'));
Object.assign(tampered.findings[0], { quote: 'ПОДМЕНЁННАЯ ЦИТАТА', line_start: 9999, line_end: 9999 });
const tamperedPath = path.join(temp, 'tampered-findings.json');
fs.writeFileSync(tamperedPath, JSON.stringify(tampered, null, 2) + '\n', 'utf8');
let browser;

before(async () => {
  browser = await chromium.launch({ headless: true });
});

after(async () => {
  if (browser) await browser.close();
  fs.rmSync(temp, { recursive: true, force: true });
});

function input(filePath, name) {
  return { name, mimeType: 'application/json', buffer: fs.readFileSync(filePath) };
}

async function openPage(controls) {
  const page = await browser.newPage({ viewport: { width: 900, height: 640 } });
  await page.addInitScript((settings) => {
    window.__digestRequests = [];
    window.__readRequests = [];
    if (settings.digest) {
      const originalDigest = window.crypto.subtle.digest.bind(window.crypto.subtle);
      window.crypto.subtle.digest = (algorithm, data) => new Promise((resolve, reject) => {
        const request = { algorithm, settled: false, finish: null };
        request.finish = () => {
          originalDigest(algorithm, data).then((value) => {
            request.settled = true;
            resolve(value);
          }, (error) => {
            request.settled = true;
            reject(error);
          });
        };
        window.__digestRequests.push(request);
      });
    }
    if (settings.reads) {
      const originalArrayBuffer = File.prototype.arrayBuffer;
      File.prototype.arrayBuffer = function () {
        const file = this;
        return new Promise((resolve, reject) => {
          const request = { name: file.name, settled: false, finish: null };
          request.finish = () => {
            originalArrayBuffer.call(file).then((value) => {
              request.settled = true;
              resolve(value);
            }, (error) => {
              request.settled = true;
              reject(error);
            });
          };
          window.__readRequests.push(request);
        });
      };
    }
  }, controls);
  await page.goto(url);
  return page;
}

async function waitForRequest(page, kind, count) {
  await page.waitForFunction(({ kind, count }) => window[kind].length === count, { kind, count });
}

async function finishRequest(page, kind, index) {
  await page.evaluate(({ kind, index }) => window[kind][index].finish(), { kind, index });
  await page.waitForFunction(({ kind, index }) => window[kind][index].settled, { kind, index });
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => resolve())));
}

async function chooseFindings(page, filePath, name) {
  await page.locator('#findings-file').setInputFiles(input(filePath, name));
}

async function chooseReport(page, name) {
  await page.locator('#report-file').setInputFiles(input(fixture('link-check.json'), name));
}

async function assertReportNotApplied(page) {
  assert.equal(await page.locator('#quote-status').textContent(), 'Текст: отчёт не применён');
  assert.equal(await page.locator('#files-status').textContent(), 'Файл: отчёт не применён');
  assert.equal(await page.locator('#owner-status').textContent(), 'Владелец: отчёт не применён');
  assert.equal(await page.getByText('Сверка завершена', { exact: true }).count(), 0);
}

test('stale digest cannot bind report A to changed findings B', async () => {
  const page = await openPage({ digest: true, reads: false });
  try {
    await chooseFindings(page, fixture('findings.json'), 'findings-a.json');
    await page.locator('#document-title').waitFor();
    await chooseReport(page, 'report-a.json');
    await waitForRequest(page, '__digestRequests', 1);

    await chooseFindings(page, tamperedPath, 'findings-b.json');
    await page.locator('#quote').filter({ hasText: 'ПОДМЕНЁННАЯ ЦИТАТА' }).waitFor();
    await assertReportNotApplied(page);
    assert.match(await page.locator('#finding-path').textContent(), /9999/);

    await finishRequest(page, '__digestRequests', 0);
    assert.equal(await page.locator('#binding-status').textContent(), 'Привязка артефактов: отчёт не загружен');
    await assertReportNotApplied(page);
    assert.match(await page.locator('#quote').textContent(), /ПОДМЕНЁННАЯ ЦИТАТА/);
    assert.match(await page.locator('#finding-path').textContent(), /9999/);
    assert.equal(await page.locator('#error').isVisible(), false);
  } finally {
    await page.close();
  }
});

test('last report selection wins when digests finish in reverse order', async () => {
  const page = await openPage({ digest: true, reads: false });
  try {
    await chooseFindings(page, fixture('findings.json'), 'findings-a.json');
    await page.locator('#document-title').waitFor();
    await chooseReport(page, 'report-a.json');
    await waitForRequest(page, '__digestRequests', 1);
    await chooseReport(page, 'report-b.json');
    await waitForRequest(page, '__digestRequests', 2);

    await finishRequest(page, '__digestRequests', 1);
    assert.match(await page.locator('#report-state').textContent(), /report-b\.json/);
    assert.equal(await page.locator('#binding-status').textContent(), 'Привязка артефактов: SHA-256 совпал');

    await finishRequest(page, '__digestRequests', 0);
    assert.match(await page.locator('#report-state').textContent(), /report-b\.json/);
    assert.doesNotMatch(await page.locator('#report-state').textContent(), /report-a\.json/);
    assert.equal(await page.locator('#binding-status').textContent(), 'Привязка артефактов: SHA-256 совпал');
    assert.equal(await page.locator('#error').isVisible(), false);
  } finally {
    await page.close();
  }
});

test('pending report import removes previous positive statuses', async () => {
  const page = await openPage({ digest: true, reads: false });
  try {
    await chooseFindings(page, fixture('findings.json'), 'findings-a.json');
    await page.locator('#document-title').waitFor();
    await chooseReport(page, 'report-initial.json');
    await waitForRequest(page, '__digestRequests', 1);
    await finishRequest(page, '__digestRequests', 0);
    assert.equal(await page.locator('#quote-status').textContent(), 'Текст: совпадение в связанном отчёте');

    await chooseReport(page, 'report-next.json');
    await waitForRequest(page, '__digestRequests', 2);
    await assertReportNotApplied(page);
    assert.match(await page.locator('#binding-status').textContent(), /провер/i);

    await finishRequest(page, '__digestRequests', 1);
    assert.match(await page.locator('#report-state').textContent(), /report-next\.json/);
    assert.equal(await page.locator('#binding-status').textContent(), 'Привязка артефактов: SHA-256 совпал');
  } finally {
    await page.close();
  }
});

test('last findings selection wins when file reads finish in reverse order', async () => {
  const page = await openPage({ digest: false, reads: true });
  try {
    await chooseFindings(page, fixture('findings.json'), 'findings-a.json');
    await waitForRequest(page, '__readRequests', 1);
    await chooseFindings(page, tamperedPath, 'findings-b.json');
    await waitForRequest(page, '__readRequests', 2);

    await finishRequest(page, '__readRequests', 1);
    assert.match(await page.locator('#quote').textContent(), /ПОДМЕНЁННАЯ ЦИТАТА/);
    assert.match(await page.locator('#finding-path').textContent(), /9999/);

    await finishRequest(page, '__readRequests', 0);
    assert.match(await page.locator('#quote').textContent(), /ПОДМЕНЁННАЯ ЦИТАТА/);
    assert.match(await page.locator('#finding-path').textContent(), /9999/);
    assert.equal(await page.locator('#error').isVisible(), false);
    await assertReportNotApplied(page);
  } finally {
    await page.close();
  }
});

test('findings error reset survives a stale report digest', async () => {
  const page = await openPage({ digest: true, reads: false });
  try {
    await chooseFindings(page, fixture('findings.json'), 'findings-a.json');
    await page.locator('#document-title').waitFor();
    await chooseReport(page, 'report-a.json');
    await waitForRequest(page, '__digestRequests', 1);

    await page.locator('#findings-file').setInputFiles({
      name: 'findings-broken.json',
      mimeType: 'application/json',
      buffer: Buffer.from('{broken', 'utf8')
    });
    await page.locator('#error').waitFor();
    const error = await page.locator('#error').textContent();
    assert.match(error, /findings\.json не открыт/);
    assert.equal(await page.locator('#review-screen').isVisible(), false);

    await finishRequest(page, '__digestRequests', 0);
    assert.equal(await page.locator('#error').isVisible(), true);
    assert.equal(await page.locator('#error').textContent(), error);
    assert.equal(await page.locator('#review-screen').isVisible(), false);
  } finally {
    await page.close();
  }
});
