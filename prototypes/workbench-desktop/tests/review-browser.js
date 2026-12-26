const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { createHash } = require('node:crypto');
const { pathToFileURL } = require('node:url');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

const root = path.resolve(__dirname, '..');
const fixture = (name) => path.join(root, 'fixtures', name);
const url = pathToFileURL(path.join(root, 'review.html')).href;
const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'workbench-review-'));
const artifacts = path.resolve(root, '..', '..', 'demo-showcase', 'passport-review', 'evidence-binding-2026-12-22');
const replay = path.join(artifacts, 'replay');
const replayOther = path.join(artifacts, 'replay-other');
const replayFindingsSha256 = 'bc7fa6a37993337fe4e86ac977a48c65c1aef9218ea2c45aee98a3b3671c67e9';
fs.mkdirSync(artifacts, { recursive: true });

const sha256 = (text) => createHash('sha256').update(Buffer.from(text, 'utf8')).digest('hex');
const writeJson = (name, value) => {
  const destination = path.join(temp, name);
  fs.writeFileSync(destination, JSON.stringify(value, null, 2) + '\n', 'utf8');
  return destination;
};

async function openPage(browser, clipboardMode, disableSha, viewport = { width: 900, height: 640 }) {
  const page = await browser.newPage({ viewport });
  const externalRequests = [];
  page.on('request', (request) => {
    if (/^https?:/.test(request.url())) externalRequests.push(request.url());
  });
  await page.addInitScript((settings) => {
    window.__copied = [];
    const clipboard = {
      writeText(text) {
        if (settings.clipboardMode === 'reject') return Promise.reject(new DOMException('Denied', 'NotAllowedError'));
        window.__copied.push(text);
        return Promise.resolve();
      }
    };
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: clipboard });
    if (settings.clipboardMode === 'reject') document.execCommand = () => false;
    if (settings.disableSha) Object.defineProperty(window, 'crypto', { configurable: true, value: {} });
  }, { clipboardMode: clipboardMode || 'ok', disableSha: Boolean(disableSha) });
  await page.goto(url);
  return { page, externalRequests };
}

async function importNormal(page, report = 'link-check.json') {
  await page.locator('#findings-file').setInputFiles(fixture('findings.json'));
  await page.locator('#document-title').waitFor();
  await page.locator('#report-file').setInputFiles(fixture(report));
  await page.locator('#binding-status').filter({ hasText: 'SHA-256 совпал' }).waitFor();
}

async function assertInViewport(page, selector) {
  const box = await page.locator(selector).boundingBox();
  assert.ok(box, selector + ' must be visible');
  assert.ok(box.x >= 0 && box.y >= 0 && box.x + box.width <= 900 && box.y + box.height <= 640,
    selector + ' must fit 900×640: ' + JSON.stringify(box));
}

// A viewport-only bounding box misses clipping by the detail scrollport and
// footer. Leave enough clearance to display the focus ring at either size.
async function assertSourceActionsVisible(page) {
  const viewport = page.viewportSize();
  const detail = await page.locator('.detail').boundingBox();
  assert.ok(detail, 'detail scrollport must be visible');
  for (const selector of ['#copy-link', '#source-link']) {
    const locator = page.locator(selector);
    const box = await locator.boundingBox();
    assert.ok(box, selector + ' must be visible');
    assert.ok(box.x >= detail.x && box.x + box.width <= detail.x + detail.width &&
      box.y >= detail.y && box.y + box.height + 5 <= detail.y + detail.height &&
      box.x >= 0 && box.y >= 0 && box.x + box.width <= viewport.width &&
      box.y + box.height <= viewport.height,
      selector + ' must fit the detail scrollport with focus clearance at ' +
      viewport.width + '×' + viewport.height + ': ' + JSON.stringify({box, detail}));
    assert.ok(await locator.evaluate((node) => {
      const rect = node.getBoundingClientRect();
      return node.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2));
    }), selector + ' must not be obscured or clipped');
  }
}

async function expectMismatch(page, findingsPath, reportPath, screenshotPath) {
  await page.locator('#findings-file').setInputFiles(findingsPath);
  await page.locator('#document-title').waitFor();
  await page.locator('#report-file').setInputFiles(reportPath);
  await page.locator('#binding-status').filter({ hasText: 'SHA-256 не совпал' }).waitFor();
  assert.equal(await page.locator('#quote-status').textContent(), 'Текст: отчёт не применён');
  assert.equal(await page.locator('#files-status').textContent(), 'Файл: отчёт не применён');
  assert.equal(await page.locator('#owner-status').textContent(), 'Владелец: отчёт не применён');
  assert.equal(await page.locator('#review-status').textContent(), 'Требует сверки');
  assert.equal(await page.getByText('Сверка завершена', { exact: true }).count(), 0);
  assert.equal(await page.getByText('В импортированном отчёте указано совпадение', { exact: true }).count(), 0);
  assert.match(await page.locator('#binding-detail').textContent(), /Ожидался [0-9a-f]{64}; фактический [0-9a-f]{64}/);
  if (screenshotPath) await page.screenshot({ path: screenshotPath });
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
    assert.equal(await page.locator('#quote-status').textContent(), 'Текст: совпадение в связанном отчёте');
    assert.equal(await page.locator('#files-status').textContent(), 'Файл: совпадение в связанном отчёте');
    assert.equal(await page.locator('#owner-status').textContent(), 'Владелец: совпадение в связанном отчёте');
    assert.equal(await page.locator('#operator-status').textContent(), 'Исходный файл: оператор подтвердил вывод');
    assert.equal(await page.locator('#review-status').textContent(), 'Сверка завершена');
    assert.equal(await page.locator('#source-link').inputValue(), 'source://synthetic-prihod-2026-12-20/Documents/ПриходТовара/Ext/ObjectModule.bsl#L14-L17');
    assert.match(await page.locator('#summary').textContent(), /4/);
    assert.match(await page.locator('#summary').textContent(), /5/);
    assert.match(await page.locator('#summary').textContent(), /3/);
    await assertInViewport(page, '#copy-link');
    await assertInViewport(page, '#source-link');
    await assertSourceActionsVisible(page);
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
    await page.screenshot({ path: path.join(artifacts, 'review-normal.png') });
    await page.locator('#filter-review').click();
    assert.equal(await page.locator('#findings-list .finding').count(), 3);
    await page.locator('#filter-all').click();
    assert.equal(await page.locator('#findings-list .finding').count(), 6);
    assert.deepEqual(externalRequests, []);
    await page.close();

    const replayFindingsBytes = fs.readFileSync(path.join(replay, 'findings.json'));
    const replayFindings = JSON.parse(replayFindingsBytes.toString('utf8'));
    const replayReport = JSON.parse(fs.readFileSync(path.join(replay, 'link-check.json'), 'utf8'));
    assert.equal(createHash('sha256').update(replayFindingsBytes).digest('hex'), replayFindingsSha256);
    assert.equal(replayReport.findings_sha256, replayFindingsSha256);
    assert.equal(replayFindings.findings.length, 14);
    assert.ok(replayFindings.findings.every((finding) => finding.status === 'draft'));
    const replaySession = await openPage(browser);
    await replaySession.page.locator('#findings-file').setInputFiles(path.join(replay, 'findings.json'));
    await replaySession.page.locator('#document-title').waitFor();
    await replaySession.page.locator('#report-file').setInputFiles(path.join(replay, 'link-check.json'));
    await replaySession.page.locator('#binding-status').filter({ hasText: 'SHA-256 совпал' }).waitFor();
    assert.match(await replaySession.page.locator('#binding-detail').textContent(), new RegExp(replayFindingsSha256));
    assert.equal(await replaySession.page.locator('#findings-list .finding').count(), 14);
    assert.equal(await replaySession.page.locator('#findings-list .finding.needs').count(), 14);
    assert.equal(await replaySession.page.getByText('Сверка завершена', { exact: true }).count(), 0);
    await replaySession.page.locator('[data-id="subscription-001"]').click();
    assert.equal(await replaySession.page.locator('#finding-path').textContent(), 'Путь не указан');
    assert.equal(await replaySession.page.locator('#source-link').inputValue(), '');
    assert.equal(await replaySession.page.locator('#copy-link').isDisabled(), true);
    assert.match(await replaySession.page.locator('#quote').textContent(), /Цитата отсутствует/);
    assert.equal(await replaySession.page.locator('#subscription-name').textContent(), 'ПроведениеПоПодписке');
    assert.equal(await replaySession.page.locator('#subscription-event').textContent(), 'ОбработкаПроведения');
    assert.equal(await replaySession.page.locator('#subscription-source').textContent(), 'Document.ПеремещениеПроб');
    assert.equal(await replaySession.page.locator('#subscription-matched-source').textContent(), 'cfg:DocumentObject.ПеремещениеПроб');
    assert.equal(await replaySession.page.locator('#subscription-handler-module').textContent(), 'ПроведениеПоПодписке');
    assert.equal(await replaySession.page.locator('#subscription-handler-proc').textContent(), 'ПроведениеПоПодпискеОбработкаПроведения');
    assert.match(await replaySession.page.locator('#subscription-review-note').textContent(), /требуют ручной проверки/);
    assert.equal(await replaySession.page.locator('#review-status').textContent(), 'Требует сверки');
    assert.deepEqual(replaySession.externalRequests, []);
    await replaySession.page.close();

    const ambiguous = JSON.parse(fs.readFileSync(fixture('link-check.json'), 'utf8'));
    ambiguous.results[0].owner = {
      status: 'ambiguous',
      message: 'У пути несколько владельцев в карте модулей; владельца автоматически не выбираю.'
    };
    const ambiguousPath = writeJson('ambiguous-link-check.json', ambiguous);
    const ambiguousSession = await openPage(browser);
    await ambiguousSession.page.locator('#findings-file').setInputFiles(fixture('findings.json'));
    await ambiguousSession.page.locator('#document-title').waitFor();
    await ambiguousSession.page.locator('#report-file').setInputFiles(ambiguousPath);
    await ambiguousSession.page.locator('#owner-warning').waitFor();
    assert.equal(await ambiguousSession.page.locator('#binding-status').textContent(), 'Привязка артефактов: SHA-256 совпал');
    assert.equal(await ambiguousSession.page.locator('#quote-status').textContent(), 'Текст: совпадение в связанном отчёте');
    assert.equal(await ambiguousSession.page.locator('#review-status').textContent(), 'Требует сверки');
    assert.match(await ambiguousSession.page.locator('#owner-warning').textContent(), /несколько владельцев/);
    await assertInViewport(ambiguousSession.page, '#copy-link');
    await assertInViewport(ambiguousSession.page, '#source-link');
    await assertSourceActionsVisible(ambiguousSession.page);
    await ambiguousSession.page.locator('#quote').focus();
    await ambiguousSession.page.keyboard.press('Tab');
    assert.equal(await ambiguousSession.page.evaluate(() => document.activeElement.id), 'source-link');
    await ambiguousSession.page.keyboard.press('Tab');
    assert.equal(await ambiguousSession.page.evaluate(() => document.activeElement.id), 'copy-link');
    await ambiguousSession.page.close();

    const wideAmbiguousSession = await openPage(browser, 'ok', false, { width: 1280, height: 720 });
    await wideAmbiguousSession.page.locator('#findings-file').setInputFiles(fixture('findings.json'));
    await wideAmbiguousSession.page.locator('#document-title').waitFor();
    await wideAmbiguousSession.page.locator('#report-file').setInputFiles(ambiguousPath);
    await wideAmbiguousSession.page.locator('#owner-warning').waitFor();
    await assertSourceActionsVisible(wideAmbiguousSession.page);
    await wideAmbiguousSession.page.close();

    const tampered = JSON.parse(fs.readFileSync(fixture('findings.json'), 'utf8'));
    Object.assign(tampered.findings[0], {
      quote: 'ПОДМЕНЁННАЯ ЦИТАТА',
      owner: 'подменённый владелец',
      extension_name: 'подменённое расширение',
      line_start: 9999,
      line_end: 9999
    });
    const tamperedPath = writeJson('tampered-findings.json', tampered);
    const tamperedSession = await openPage(browser);
    await expectMismatch(
      tamperedSession.page,
      tamperedPath,
      fixture('link-check.json'),
      path.join(artifacts, 'review-mismatch.png')
    );
    assert.deepEqual(tamperedSession.externalRequests, []);
    await tamperedSession.page.close();

    const reordered = JSON.parse(fs.readFileSync(fixture('findings.json'), 'utf8'));
    reordered.findings.reverse();
    const reorderedPath = writeJson('reordered-findings.json', reordered);
    const reorderedSession = await openPage(browser);
    await expectMismatch(reorderedSession.page, reorderedPath, fixture('link-check.json'));
    await reorderedSession.page.close();

    const otherRunPath = path.join(temp, 'other-run-findings.json');
    fs.writeFileSync(
      otherRunPath,
      fs.readFileSync(fixture('findings.json'), 'utf8').replaceAll('synthetic-prihod-2026-12-20', 'another-run'),
      'utf8'
    );
    const mixedSession = await openPage(browser);
    await expectMismatch(mixedSession.page, otherRunPath, fixture('link-check.json'));
    await mixedSession.page.close();

    const realMixedSession = await openPage(browser);
    await expectMismatch(
      realMixedSession.page,
      path.join(replay, 'findings.json'),
      path.join(replayOther, 'link-check.json')
    );
    assert.deepEqual(realMixedSession.externalRequests, []);
    await realMixedSession.page.close();

    const crlfPath = path.join(temp, 'crlf-findings.json');
    fs.writeFileSync(crlfPath, fs.readFileSync(fixture('findings.json'), 'utf8').replaceAll('\n', '\r\n'), 'utf8');
    const crlfSession = await openPage(browser);
    await expectMismatch(crlfSession.page, crlfPath, fixture('link-check.json'));
    await crlfSession.page.close();

    const legacyPayload = JSON.parse(fs.readFileSync(fixture('link-check.json'), 'utf8'));
    delete legacyPayload.findings_sha256;
    const legacyPath = writeJson('legacy-link-check.json', legacyPayload);
    const legacySession = await openPage(browser);
    await legacySession.page.locator('#findings-file').setInputFiles(fixture('findings.json'));
    await legacySession.page.locator('#document-title').waitFor();
    await legacySession.page.locator('#report-file').setInputFiles(legacyPath);
    await legacySession.page.locator('#binding-status').filter({ hasText: 'старый формат' }).waitFor();
    assert.equal(await legacySession.page.locator('#quote-status').textContent(), 'Текст: отчёт утверждает совпадение');
    assert.equal(await legacySession.page.locator('#review-status').textContent(), 'Требует сверки');
    await legacySession.page.locator('#filter-review').click();
    assert.equal(await legacySession.page.locator('#findings-list .finding').count(), 6);
    await legacySession.page.close();

    const invalidPayload = JSON.parse(fs.readFileSync(fixture('link-check.json'), 'utf8'));
    invalidPayload.findings_sha256 = 'not-a-sha256';
    const invalidHashPath = writeJson('invalid-hash-link-check.json', invalidPayload);
    const invalidHashSession = await openPage(browser);
    await invalidHashSession.page.locator('#findings-file').setInputFiles(fixture('findings.json'));
    await invalidHashSession.page.locator('#document-title').waitFor();
    await invalidHashSession.page.locator('#report-file').setInputFiles(invalidHashPath);
    await invalidHashSession.page.locator('#error').waitFor();
    assert.match(await invalidHashSession.page.locator('#error').textContent(), /findings_sha256|SHA-256/);
    assert.equal(await invalidHashSession.page.locator('#quote-status').textContent(), 'Текст: отчёт не применён');
    assert.equal(await invalidHashSession.page.locator('#review-status').textContent(), 'Требует сверки');
    await invalidHashSession.page.close();

    const unavailableSession = await openPage(browser, 'ok', true);
    await unavailableSession.page.locator('#findings-file').setInputFiles(fixture('findings.json'));
    await unavailableSession.page.locator('#document-title').waitFor();
    await unavailableSession.page.locator('#report-file').setInputFiles(fixture('link-check.json'));
    await unavailableSession.page.locator('#binding-status').filter({ hasText: 'SHA-256 недоступен' }).waitFor();
    assert.equal(await unavailableSession.page.locator('#quote-status').textContent(), 'Текст: отчёт утверждает совпадение');
    assert.equal(await unavailableSession.page.locator('#review-status').textContent(), 'Требует сверки');
    assert.match(await unavailableSession.page.locator('#attention').textContent(), /SHA-256 недоступн/);
    await unavailableSession.page.close();

    const subscriptionPayload = JSON.parse(fs.readFileSync(fixture('findings.json'), 'utf8'));
    subscriptionPayload.provenance = 'imported-unreviewed';
    subscriptionPayload.findings = [{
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
    const subscriptionText = JSON.stringify(subscriptionPayload, null, 2) + '\n';
    const subscriptionPath = path.join(temp, 'subscription-findings.json');
    fs.writeFileSync(subscriptionPath, subscriptionText, 'utf8');
    const subscriptionReport = JSON.parse(fs.readFileSync(fixture('link-check.json'), 'utf8'));
    subscriptionReport.provenance = 'imported-unreviewed';
    subscriptionReport.findings_sha256 = sha256(subscriptionText);
    subscriptionReport.results = [{
      id: 'subscription-001',
      path: null,
      text: { status: 'invalid_reference', message: 'Цитата отсутствует.' },
      files: { status: 'not_checked', message: 'Файл не проверен.' },
      owner: { status: 'not_checked', message: 'Владелец не проверен.' }
    }];
    const subscriptionReportPath = writeJson('subscription-link-check.json', subscriptionReport);
    const subscriptionSession = await openPage(browser);
    await subscriptionSession.page.locator('#findings-file').setInputFiles(subscriptionPath);
    await subscriptionSession.page.locator('#document-title').waitFor();
    await subscriptionSession.page.locator('#report-file').setInputFiles(subscriptionReportPath);
    await subscriptionSession.page.locator('#subscription-details').waitFor();
    const subscriptionTextOnScreen = await subscriptionSession.page.locator('#subscription-details').textContent();
    for (const expected of [
      'ПроведениеПоПодписке',
      'ОбработкаПроведения',
      'Document.ПеремещениеПроб',
      'ПроведениеПоПодпискеОбработкаПроведения',
      'Владелец, модуль, процедура и строки требуют ручной проверки.'
    ]) assert.match(subscriptionTextOnScreen, new RegExp(expected.replace(/[.*]/g, '\\$&')));
    assert.equal(await subscriptionSession.page.locator('#review-status').textContent(), 'Требует сверки');
    assert.match(await subscriptionSession.page.locator('#quote').textContent(), /Цитата отсутствует/);
    assert.equal(await subscriptionSession.page.locator('#copy-link').isDisabled(), true);
    await subscriptionSession.page.close();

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
    const invalidUtf8Path = path.join(temp, 'invalid-utf8.json');
    fs.writeFileSync(emptyPath, '');
    fs.writeFileSync(invalidPath, '{broken');
    fs.writeFileSync(unsupportedPath, JSON.stringify({ schema: '1c-document-passport-findings', schema_version: 99 }));
    fs.writeFileSync(invalidUtf8Path, Buffer.from([0xff, 0xfe, 0xfd]));
    const errorSession = await openPage(browser);
    for (const [file, pattern] of [
      [emptyPath, /пуст/],
      [invalidPath, /разобрать JSON/],
      [unsupportedPath, /версия 99/],
      [invalidUtf8Path, /UTF-8/]
    ]) {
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

    console.log('PASS browser: bound pair, fresh public replay, real mixed replays, legacy, altered/reordered/mixed runs, invalid/unavailable SHA-256, ambiguous owner, draft subscription, UTF-8, LF/CRLF, keyboard, clipboard fallback, offline, 900×640');
  } finally {
    await browser.close();
    fs.rmSync(temp, { recursive: true, force: true });
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
