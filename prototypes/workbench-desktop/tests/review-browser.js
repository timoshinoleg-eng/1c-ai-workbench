const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

const root = path.resolve(__dirname, '..');
const fixture = (name) => path.join(root, 'fixtures', name);
const url = pathToFileURL(path.join(root, 'review.html')).href;
const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'workbench-review-'));

async function openPage(browser, clipboardMode) {
  const page = await browser.newPage({ viewport: { width: 900, height: 640 } });
  const externalRequests = [];
  page.on('request', (request) => {
    if (/^https?:/.test(request.url())) externalRequests.push(request.url());
  });
  await page.addInitScript((mode) => {
    window.__copied = [];
    const clipboard = {
      writeText(text) {
        if (mode === 'reject') return Promise.reject(new DOMException('Denied', 'NotAllowedError'));
        window.__copied.push(text);
        return Promise.resolve();
      }
    };
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: clipboard });
    if (mode === 'reject') document.execCommand = () => false;
  }, clipboardMode || 'ok');
  await page.goto(url);
  return { page, externalRequests };
}

async function importNormal(page, report = 'link-check.json') {
  await page.locator('#findings-file').setInputFiles(fixture('findings.json'));
  await page.locator('#document-title').waitFor();
  await page.locator('#report-file').setInputFiles(fixture(report));
  await page.locator('#report-state').filter({ hasText: 'id/path' }).waitFor();
}

async function assertInViewport(page, selector) {
  const box = await page.locator(selector).boundingBox();
  assert.ok(box, selector + ' must be visible');
  assert.ok(box.x >= 0 && box.y >= 0 && box.x + box.width <= 900 && box.y + box.height <= 640,
    selector + ' must fit 900×640: ' + JSON.stringify(box));
}

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const { page, externalRequests } = await openPage(browser);
    await assertInViewport(page, '#import-findings');
    await assertInViewport(page, '#import-report');
    await assertInViewport(page, '#demo-mode');
    assert.match(await page.locator('h1').textContent(), /Сверка результатов/);

    await importNormal(page);
    assert.equal(await page.locator('#findings-list .finding').count(), 6);
    assert.match(await page.locator('#document-title').textContent(), /ПриходТовара/);
    assert.equal(await page.locator('#quote-status').textContent(), 'В импортированном отчёте указано совпадение');
    assert.equal(await page.locator('#operator-status').textContent(), 'Исходный файл: оператор подтвердил вывод');
    assert.equal(await page.locator('#review-status').textContent(), 'Требует сверки');
    assert.equal(await page.locator('#source-link').inputValue(), 'source://synthetic-prihod-2026-12-20/Documents/ПриходТовара/Ext/ObjectModule.bsl#L14-L17');
    assert.match(await page.locator('#summary').textContent(), /4/);
    assert.match(await page.locator('#summary').textContent(), /5/);
    assert.match(await page.locator('#summary').textContent(), /6/);
    await assertInViewport(page, '#copy-link');
    await assertInViewport(page, '#source-link');
    assert.equal(await page.locator('a[href^="source:"]').count(), 0);
    assert.equal(await page.locator('a[href^="http:"], a[href^="https:"], a[href^="file:"]').count(), 0);

    await page.locator('#findings-list .finding').first().focus();
    await page.keyboard.press('ArrowDown');
    assert.equal(await page.locator('#findings-list .finding').nth(1).getAttribute('aria-selected'), 'true');
    assert.match(await page.locator('#finding-id').textContent(), /syn-ext-write/);
    await page.locator('#copy-link').focus();
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => window.__copied.length === 1);
    assert.match(await page.evaluate(() => window.__copied[0]), /extensions\/Расш_Склад.*#L9-L12$/);
    assert.match(await page.locator('#live-status').textContent(), /Скопировано/);

    await page.locator('#findings-list .finding').first().click();
    await page.screenshot({ path: path.join(root, 'review-normal.png') });

    await page.locator('#filter-review').click();
    assert.equal(await page.locator('#findings-list .finding').count(), 6);
    await page.locator('#filter-all').click();
    assert.equal(await page.locator('#findings-list .finding').count(), 6);
    assert.deepEqual(externalRequests, []);
    await page.close();

    const ambiguousPath = path.join(temp, 'ambiguous-link-check.json');
    const ambiguous = JSON.parse(fs.readFileSync(fixture('link-check.json'), 'utf8'));
    ambiguous.results[0].owner = {
      status: 'ambiguous',
      message: 'У пути несколько владельцев в карте модулей; владельца автоматически не выбираю.'
    };
    fs.writeFileSync(ambiguousPath, JSON.stringify(ambiguous, null, 2));
    const ambiguousSession = await openPage(browser);
    await ambiguousSession.page.locator('#findings-file').setInputFiles(fixture('findings.json'));
    await ambiguousSession.page.locator('#document-title').waitFor();
    await ambiguousSession.page.locator('#report-file').setInputFiles(ambiguousPath);
    await ambiguousSession.page.locator('#owner-warning').waitFor();
    assert.equal(await ambiguousSession.page.locator('#quote-status').textContent(), 'В импортированном отчёте указано совпадение');
    assert.equal(await ambiguousSession.page.locator('#review-status').textContent(), 'Требует сверки');
    assert.match(await ambiguousSession.page.locator('#owner-warning').textContent(), /несколько владельцев/);
    await assertInViewport(ambiguousSession.page, '#copy-link');
    await ambiguousSession.page.screenshot({ path: path.join(root, 'review-ambiguous.png') });
    await ambiguousSession.page.close();

    const tamperedPath = path.join(temp, 'tampered-findings.json');
    const tampered = JSON.parse(fs.readFileSync(fixture('findings.json'), 'utf8'));
    Object.assign(tampered.findings[0], {
      quote: 'ПОДМЕНЁННАЯ ЦИТАТА',
      owner: 'подменённый владелец',
      extension_name: 'подменённое расширение',
      line_start: 9999,
      line_end: 9999
    });
    fs.writeFileSync(tamperedPath, JSON.stringify(tampered, null, 2));
    const tamperedSession = await openPage(browser);
    await tamperedSession.page.locator('#findings-file').setInputFiles(tamperedPath);
    await tamperedSession.page.locator('#document-title').waitFor();
    await tamperedSession.page.locator('#report-file').setInputFiles(fixture('link-check.json'));
    await tamperedSession.page.locator('#report-state').filter({ hasText: 'id/path' }).waitFor();
    assert.equal(await tamperedSession.page.locator('#quote-status').textContent(), 'В импортированном отчёте указано совпадение');
    assert.equal(await tamperedSession.page.locator('#review-status').textContent(), 'Требует сверки');
    assert.match(await tamperedSession.page.locator('#attention').textContent(), /SHA-256/);
    await tamperedSession.page.close();

    const fallbackSession = await openPage(browser, 'reject');
    await importNormal(fallbackSession.page);
    await fallbackSession.page.locator('#copy-link').focus();
    await fallbackSession.page.keyboard.press('Enter');
    await fallbackSession.page.waitForFunction(() => document.activeElement && document.activeElement.id === 'source-link');
    const selection = await fallbackSession.page.locator('#source-link').evaluate((input) => input.value.slice(input.selectionStart, input.selectionEnd));
    assert.equal(selection, await fallbackSession.page.locator('#source-link').inputValue());
    assert.match(await fallbackSession.page.locator('#live-status').textContent(), /вручную/);
    await fallbackSession.page.close();

    const emptyPath = path.join(temp, 'empty.json');
    const invalidPath = path.join(temp, 'invalid.json');
    const unsupportedPath = path.join(temp, 'unsupported.json');
    fs.writeFileSync(emptyPath, '');
    fs.writeFileSync(invalidPath, '{broken');
    fs.writeFileSync(unsupportedPath, JSON.stringify({ schema: '1c-document-passport-findings', schema_version: 99 }));
    const errorSession = await openPage(browser);
    for (const [file, pattern] of [[emptyPath, /пуст/], [invalidPath, /разобрать JSON/], [unsupportedPath, /версия 99/]]) {
      await errorSession.page.locator('#findings-file').setInputFiles(file);
      await errorSession.page.locator('#error').waitFor();
      assert.match(await errorSession.page.locator('#error').textContent(), pattern);
      assert.equal(await errorSession.page.locator('#review-screen').isVisible(), false);
    }
    await importNormal(errorSession.page);
    assert.equal(await errorSession.page.locator('#error').isVisible(), false);
    assert.deepEqual(errorSession.externalRequests, []);
    await errorSession.page.close();

    const demo = await browser.newPage({ viewport: { width: 900, height: 640 } });
    await demo.goto(pathToFileURL(path.join(root, 'index.html')).href);
    assert.equal(await demo.getByText('Имитация', { exact: true }).first().isVisible(), true);
    await demo.close();

    console.log('PASS browser: normal, ambiguous owner, altered findings, empty/invalid/version, keyboard, clipboard fallback, offline, 900×640');
  } finally {
    await browser.close();
    fs.rmSync(temp, { recursive: true, force: true });
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
