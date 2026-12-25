/* Full operator scenario UI regressions on public fixtures via file:// (offline). */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

const root = path.resolve(__dirname, '..');
const repo = path.resolve(root, '..', '..');
const qualifiedDir = path.join(repo, 'tests', 'fixtures', 'operator-passport', 'qualified');
const Q = (name) => path.join(qualifiedDir, name);
const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'workbench-journey-'));
const shotDir = process.env.WORKBENCH_TEST_SHOTS ? path.resolve(process.env.WORKBENCH_TEST_SHOTS) : null;
if (shotDir) fs.mkdirSync(shotDir, { recursive: true });

const reviewUrl = pathToFileURL(path.join(root, 'review.html')).href;
const indexUrl = pathToFileURL(path.join(root, 'index.html')).href;

async function openPage(browser, viewport, theme, file) {
  const page = await browser.newPage({ viewport });
  const external = [];
  page.on('request', (r) => { if (/^https?:/i.test(r.url())) external.push(r.url()); });
  await page.goto((file === 'index' ? indexUrl : reviewUrl) + '?theme=' + theme);
  return { page, external };
}

async function importBound(page, fPath, lPath) {
  await page.locator('#findings-file').setInputFiles(fPath);
  await page.locator('#review-screen').waitFor();
  await page.locator('#report-file').setInputFiles(lPath);
  await page.locator('#binding-status').filter({ hasText: 'SHA-256 совпал' }).waitFor();
}

async function assertSourceActionsFit(page) {
  const ok = await page.evaluate(() => {
    const detail = document.querySelector('.detail').getBoundingClientRect();
    return ['#source-link', '#copy-link'].every((s) => {
      const el = document.querySelector(s);
      const b = el.getBoundingClientRect();
      return b.x >= detail.x && b.right <= detail.right && b.top >= detail.top &&
        b.bottom + 5 <= detail.bottom && b.bottom <= window.innerHeight && b.width > 0;
    }) && document.documentElement.scrollWidth <= window.innerWidth;
  });
  assert.ok(ok, 'source actions must fit detail scrollport and viewport without horizontal overflow');
}

async function inViewport(page, selector) {
  const box = await page.locator(selector).boundingBox();
  const vp = page.viewportSize();
  assert.ok(box && box.x >= 0 && box.y >= 0 && box.x + box.width <= vp.width && box.y + box.height <= vp.height,
    selector + ' outside viewport: ' + JSON.stringify(box));
}

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    // 1. Resolutions, themes, green-only-for-crypto semantics, keyboard and viewport fit.
    for (const viewport of [{ width: 900, height: 640 }, { width: 1280, height: 720 }]) {
      for (const theme of ['light', 'dark']) {
        const { page, external } = await openPage(browser, viewport, theme, 'review');
        await importBound(page, path.join(root, 'fixtures', 'findings.json'), path.join(root, 'fixtures', 'link-check.json'));
        const okCount = await page.locator('#review-screen .status.ok').count();
        assert.equal(okCount, 1, 'only cryptographic binding may use green .status.ok (' + theme + ')');
        assert.ok(await page.locator('#binding-status').evaluate((el) => el.classList.contains('ok')));
        await assertSourceActionsFit(page);
        await inViewport(page, '#import-findings');
        await inViewport(page, '#binding-status');
        await inViewport(page, '#filter-all');
        const key = await page.locator('#concepts-key').textContent();
        assert.match(key, /криптопривязк/i);
        assert.match(key, /цитат/i);
        assert.match(key, /журнал/i);
        assert.match(await page.locator('#binding-detail').textContent(), /[0-9a-f]{64}/);
        assert.match(key, /свежест/);
        assert.match(key, /фактических байтов findings\.json/);
        assert.match(key, /не подтверждает байты или подлинность самого отчёта/);

        // Keyboard: quote -> Tab -> source-link -> Tab -> copy-link; visible focus ring.
        await page.locator('#quote').focus();
        await page.keyboard.press('Tab');
        assert.equal(await page.evaluate(() => document.activeElement.id), 'source-link');
        await page.keyboard.press('Tab');
        assert.equal(await page.evaluate(() => document.activeElement.id), 'copy-link');
        const outline = await page.evaluate(() => getComputedStyle(document.activeElement).outlineStyle);
        assert.notEqual(outline, 'none');
        assert.deepEqual(external, []);
        if (shotDir) await page.screenshot({ path: path.join(shotDir, `journey-proto-${viewport.width}x${viewport.height}-${theme}.png`) });
        await page.close();
      }
    }

    // 2. Localized badges (no raw status enums as badge text) and non-green quote/operator flags.
    {
      const { page, external } = await openPage(browser, { width: 1280, height: 720 }, 'light', 'review');
      await importBound(page, path.join(root, 'fixtures', 'findings.json'), path.join(root, 'fixtures', 'link-check.json'));
      await page.locator('#findings-list .finding[data-id="syn-missing-path"]').click();
      const qText = await page.locator('#quote-status').textContent();
      assert.doesNotMatch(qText, /invalid_reference/);
      const greenFlags = await page.locator('.row-flags .matched').count();
      assert.equal(greenFlags, 0, 'row flags must not render green for report match or source operator status');
      assert.deepEqual(external, []);
      await page.close();
    }

    // 3. Ambiguous owner: explicit visible reason for disabled acceptance (public qualified pair + owner ambiguous).
    {
      const report = JSON.parse(fs.readFileSync(Q('link-check.json'), 'utf8'));
      report.results = report.results.map((r) => r.id === 'grep-007'
        ? { ...r, owner: { status: 'ambiguous', message: 'Найдено несколько владельцев: база и расширение.' } } : r);
      const ambPath = path.join(temp, 'amb-link-check.json');
      fs.writeFileSync(ambPath, JSON.stringify(report, null, 2) + '\n');
      const { page, external } = await openPage(browser, { width: 900, height: 640 }, 'dark', 'review');
      await importBound(page, Q('findings.json'), ambPath);
      assert.equal(await page.locator('#owner-status').textContent().then((t) => /ambiguous/.test(t)), false, 'owner badge must localize ambiguous');
      await page.locator('#findings-list .finding[data-id="grep-007"]').click();
      await page.locator('#prepare-decisions').click();
      await page.locator('#decision-form').waitFor();
      assert.equal(await page.locator('#decision-status option[value="accepted"]').isDisabled(), true);
      const hint = await page.locator('#decision-accept-hint').textContent();
      assert.match(hint, /Владел|владел/);
      assert.match(hint, /неоднознач/i);
      assert.deepEqual(external, []);
      if (shotDir) await page.screenshot({ path: path.join(shotDir, 'journey-ambiguous-reason-900x640-dark.png') });
      await page.close();
    }

    // 4. Full journal -> export gate -> confirmation on repeat import -> PR50 disposition -> downloaded journal contract.
    for (const [viewport, theme] of [[{ width: 1280, height: 720 }, 'light'], [{ width: 900, height: 640 }, 'dark']]) {
      const { page, external } = await openPage(browser, viewport, theme, 'review');
      await importBound(page, Q('findings.json'), Q('link-check.json'));
      await page.locator('#prepare-decisions').click();
      await page.locator('#decision-form').waitFor();
      assert.equal(await page.locator('#prepare-decisions').isHidden(), true, 'start-journal button hidden once open');

      // Accept grep-007 only -> partial coverage gate.
      await page.locator('#findings-list .finding[data-id="grep-007"]').click();
      await page.locator('#decision-status').selectOption('accepted');
      await page.locator('#decision-kind').selectOption('direct_write');
      await page.locator('#decision-note').fill('Сверил модуль обработки проведения вручную');
      await page.locator('#record-decision').click();
      assert.equal(await page.locator('#export-decisions').isDisabled(), true);
      assert.equal(await page.locator('#export-draft-decisions').isDisabled(), false);
      const draftDownload = page.waitForEvent('download');
      await page.locator('#export-draft-decisions').click();
      const draftArtifact = await draftDownload;
      const draftPath = path.join(temp, `ui-draft-${viewport.width}-${theme}.json`);
      await draftArtifact.saveAs(draftPath);
      assert.match(draftArtifact.suggestedFilename(), /^operator-decisions-draft-/);
      assert.equal(JSON.parse(fs.readFileSync(draftPath, 'utf8')).events.length, 1);
      assert.match(await page.locator('#live-status').textContent(), /Проверьте сохранение/);
      const sum1 = await page.locator('#decision-summary').textContent();
      assert.match(sum1, /Принято: 1/);
      assert.match(sum1, /Без решения: 13/);
      assert.match(await page.locator('#decision-latest').textContent(), /принято/);
      await page.locator('#decision-status').scrollIntoViewIfNeeded();
      if (shotDir) await page.screenshot({ path: path.join(shotDir, `journey-partial-gate-${viewport.width}x${viewport.height}-${theme}.png`) });

      // Repeated report import with unsaved journal: dismiss keeps journal, accept resets with notice.
      page.once('dialog', (d) => { assert.match(d.message(), /журнал|решени/i); return d.dismiss(); });
      await page.locator('#report-file').setInputFiles(Q('link-check.json'));
      await page.waitForTimeout(150);
      assert.match(await page.locator('#decision-summary').textContent(), /Принято: 1/, 'dismiss must preserve journal');

      page.once('dialog', (d) => d.accept());
      await page.locator('#report-file').setInputFiles(Q('link-check.json'));
      await page.locator('#journal-reset-notice').waitFor();
      assert.match(await page.locator('#journal-reset-notice').textContent(), /сброшен/);
      assert.equal(await page.locator('#decision-form').isHidden(), true);

      // Reopen journal and record all 14 rejected (all-rejected edge case).
      await page.locator('#prepare-decisions').click();
      await page.locator('#decision-form').waitFor();
      const ids = await page.locator('#findings-list .finding').evaluateAll((els) => els.map((e) => e.dataset.id));
      for (const id of ids) {
        await page.locator(`#findings-list .finding[data-id="${id}"]`).click();
        await page.locator('#decision-status').selectOption('rejected');
        await page.locator('#decision-note').fill('Отклонено после сверки: ' + id);
        await page.locator('#record-decision').click();
      }
      assert.match(await page.locator('#decision-summary').textContent(), /Отклонено: 14/);
      assert.match(await page.locator('#decision-summary').textContent(), /Без решения: 0/);
      assert.match(await page.locator('#decision-disposition').textContent(),
        /Подтверждённых находок нет; все находки отклонены экспертом; не разрешено: 0/);
      assert.match(await page.locator('#decision-passport-hint').textContent(), /35_finalize_operator_passport\.py/);
      assert.match(await page.locator('#decision-passport-hint').textContent(), /--export-root/);
      assert.match(await page.locator('#passport-command').inputValue(), /--journal/);
      assert.equal(await page.locator('#export-decisions').isDisabled(), false);
      await page.locator('#decision-summary').scrollIntoViewIfNeeded();
      if (shotDir) await page.screenshot({ path: path.join(shotDir, `journey-all-rejected-${viewport.width}x${viewport.height}-${theme}.png`) });

      const dlP = page.waitForEvent('download');
      await page.locator('#export-decisions').click();
      const dl = await dlP;
      const outJson = path.join(temp, `ui-journal-${viewport.width}-${theme}.json`);
      await dl.saveAs(outJson);
      const saved = JSON.parse(fs.readFileSync(outJson, 'utf8'));
      assert.equal(saved.events.length, 14);
      assert.ok(saved.events.every((e) => e.status === 'rejected'));
      let postDownloadConfirm = false;
      page.once('dialog', (d) => { postDownloadConfirm = true; return d.dismiss(); });
      await page.locator('#report-file').setInputFiles(Q('link-check.json'));
      await page.waitForTimeout(150);
      assert.equal(postDownloadConfirm, true, 'anchor download does not attest persisted journal');
      assert.match(await page.locator('#decision-summary').textContent(), /Отклонено: 14/);

      // Switch all to unresolved via UI and verify unresolved disposition differs from all-rejected.
      for (const id of ids) {
        await page.locator(`#findings-list .finding[data-id="${id}"]`).click();
        await page.locator('#decision-status').selectOption('unresolved');
        await page.locator('#decision-note').fill('Недостаточно доказательств: ' + id);
        await page.locator('#record-decision').click();
      }
      assert.match(await page.locator('#decision-disposition').textContent(),
        /Подтверждённых находок нет; экспертная сверка не завершена; не разрешено: 14/);
      // Now journal modified after previous export -> unsaved changes dirty again -> confirm on findings repeat.
      let confirmSeen = false;
      page.once('dialog', (d) => { confirmSeen = true; return d.dismiss(); });
      await page.locator('#findings-file').setInputFiles(Q('findings.json'));
      await page.waitForTimeout(150);
      assert.equal(confirmSeen, true, 'modified-after-export journal prompts before findings reset');
      assert.deepEqual(external, []);
      await page.close();
    }

    // 5. SHA mismatch: previous positives hidden, keyboard-only recovery action next to error.
    {
      const wrongReport = JSON.parse(fs.readFileSync(Q('link-check.json'), 'utf8'));
      wrongReport.findings_sha256 = '0123456789abcdef'.repeat(4);
      const tamPath = path.join(temp, 'wrong-sha-link-check.json');
      fs.writeFileSync(tamPath, JSON.stringify(wrongReport, null, 2) + '\n');
      const { page, external } = await openPage(browser, { width: 900, height: 640 }, 'dark', 'review');
      await importBound(page, Q('findings.json'), Q('link-check.json'));
      await page.locator('#report-file').setInputFiles(tamPath);
      await page.locator('#binding-status').filter({ hasText: 'SHA-256 не совпал' }).waitFor();
      assert.equal(await page.locator('#review-screen .status.ok').count(), 0);
      assert.ok(await page.locator('#error').isVisible());
      await page.locator('#error-pick-report').waitFor();
      await inViewport(page, '#error-pick-report');
      await page.locator('#error').focus();
      await page.keyboard.press('Tab');
      assert.equal(await page.evaluate(() => document.activeElement.id), 'error-pick-report');
      const [fc] = await Promise.all([
        page.waitForEvent('filechooser'),
        page.locator('#error-pick-report').press('Enter'),
      ]);
      await fc.setFiles(Q('link-check.json'));
      await page.locator('#binding-status').filter({ hasText: 'SHA-256 совпал' }).waitFor();
      assert.equal(await page.locator('#error').isVisible(), false);
      if (shotDir) await page.screenshot({ path: path.join(shotDir, 'journey-after-recovery-900x640-dark.png') });
      assert.deepEqual(external, []);
      await page.close();
    }

    // 6. Simulation stays labelled as simulation; keyboard hints and Esc and "/" behave truthfully.
    {
      const { page, external } = await openPage(browser, { width: 1280, height: 720 }, 'light', 'index');
      assert.equal(await page.locator('.pill').textContent(), 'Имитация');
      assert.match(await page.locator('.sim').textContent(), /имитация на синтетических данных/);
      await page.locator('#try-example').click();
      await page.locator('#index-ready').waitFor();
      assert.match(await page.locator('#index-ready').textContent(), /Реальные файлы не читались/);
      await page.keyboard.press('Enter');
      await page.locator('#work').waitFor();
      await page.keyboard.type('сумма документа');
      await page.locator('#results .card').first().waitFor();
      await page.locator('#results .card').first().focus();
      const footer = await page.locator('.footer').textContent();
      assert.match(footer, /копир|ссылк/);
      assert.doesNotMatch(footer, /подтвердить/);
      await page.keyboard.press('Escape');
      assert.equal(await page.locator('#app').getAttribute('data-phase'), 'index-ready');
      assert.equal(await page.evaluate(() => document.activeElement.id), 'open-workbench');
      await page.keyboard.press('Escape');
      assert.equal(await page.locator('#app').getAttribute('data-phase'), 'welcome');
      await page.locator('#try-example').click();
      await page.locator('#index-ready').waitFor();
      await page.locator('#open-workbench').click();
      await page.locator('#search').fill('старый запрос');
      await page.locator('#search').blur();
      await page.locator('#change-folder').focus();
      await page.keyboard.press('/');
      assert.equal(await page.evaluate(() => document.activeElement.id), 'search');
      const sel = await page.evaluate(() => ({ start: document.getElementById('search').selectionStart, end: document.getElementById('search').selectionEnd }));
      assert.equal(sel.start, 0);
      assert.equal(sel.end, 'старый запрос'.length);
      await page.keyboard.type('сумма');
      assert.equal(await page.locator('#search').inputValue(), 'сумма');
      assert.deepEqual(external, []);
      await page.close();
    }

    console.log('PASS operator-journey browser: scenarios, edge cases, layouts, themes, keyboard, zero external requests');
  } finally {
    await browser.close();
    fs.rmSync(temp, { recursive: true, force: true });
  }
})().catch((error) => {
  console.error('FAIL operator-journey browser:', error && error.stack ? error.stack : String(error));
  process.exitCode = 1;
});
