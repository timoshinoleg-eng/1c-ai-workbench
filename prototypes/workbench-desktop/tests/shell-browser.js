const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const { pathToFileURL } = require('node:url');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');
const root = path.resolve(__dirname, '..');
const local = (file, theme) => pathToFileURL(path.join(root, file)).href + '?theme=' + theme;

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    for (const [width, height] of [[900, 640], [1280, 720]]) {
      for (const theme of ['light', 'dark']) {
        const page = await browser.newPage({ viewport: { width, height } });
        const external = [];
        page.on('request', (request) => { if (/^https?:/.test(request.url())) external.push(request.url()); });
        await page.goto(local('index.html', theme));
        assert.equal(await page.locator('html').getAttribute('data-theme'), theme);
        await page.locator('#try-example').click();
        await page.locator('#index-ready').waitFor();
        assert.ok(await page.locator('#work').isHidden());
        assert.match(await page.locator('#ready-summary').textContent(), /48 модулей/);
        assert.match(await page.locator('#index-ready').textContent(), /Реальные файлы не читались/);
        assert.equal(await page.evaluate(() => document.activeElement.id), 'open-workbench');
        await page.keyboard.press('Enter');
        await page.locator('#work').waitFor();
        assert.equal(await page.evaluate(() => document.activeElement.id), 'search');
        await page.locator('#theme-toggle').click();
        const other = theme === 'dark' ? 'light' : 'dark';
        await page.locator('#review-mode').click();
        await page.locator('#import-findings').waitFor();
        assert.equal(await page.locator('html').getAttribute('data-theme'), other);
        assert.equal((await page.locator('.topbar').boundingBox()).height, 36);
        await page.locator('#findings-file').setInputFiles(path.join(root, 'fixtures/findings.json'));
        await page.locator("#document-title").waitFor();
        await page.locator('#report-file').setInputFiles(path.join(root, 'fixtures/link-check.json'));
        await page.locator('#binding-status').filter({ hasText: 'SHA-256 совпал' }).waitFor();
        for (const selector of ['#import-findings', '#import-report', '#binding-status', '#filter-all', '#theme-toggle']) {
          const b = await page.locator(selector).boundingBox();
          assert.ok(b && b.x >= 0 && b.y >= 0 && b.x + b.width <= width && b.y + b.height <= height,
            selector + ' outside ' + width + '×' + height);
        }
        await page.locator('#theme-toggle').click();
        assert.equal(await page.locator('html').getAttribute('data-theme'), theme);
        assert.match(await page.locator('#binding-status').textContent(), /SHA-256 совпал/);
        const original = await page.locator('#operator-status').textContent();
        await page.locator('#prepare-decisions').click();
        await page.locator('#decision-form').waitFor();
        await page.locator('#decision-status').selectOption('accepted');
        await page.locator('#decision-kind').selectOption('direct_write');
        await page.locator('#decision-note').fill('Проверено вручную');
        await page.locator('#record-decision').click();
        assert.match(await page.locator('#decision-latest').textContent(), /accepted/);
        assert.equal(await page.locator('#operator-status').textContent(), original);
        // Partial coverage must not be exportable (finalizer rejects incomplete ID set).
        assert.equal(await page.locator('#export-decisions').isDisabled(), true);
        const rest = [
          ['syn-ext-write', 'accepted', 'direct_write'],
          ['syn-register-declared', 'accepted', 'register_declaration'],
          ['syn-unconfirmed-branch', 'rejected', ''],
          ['syn-missing-path', 'rejected', ''],
          ['syn-bad-range', 'unresolved', ''],
        ];
        for (const [id, status, kind] of rest) {
          await page.locator('#findings-list .finding[data-id="' + id + '"]').click();
          await page.locator('#decision-status').selectOption(status);
          if (kind) await page.locator('#decision-kind').selectOption(kind);
          await page.locator('#decision-note').fill('Решение эксперта: ' + id);
          await page.locator('#record-decision').click();
        }
        assert.equal(await page.locator('#export-decisions').isDisabled(), false);
        await page.locator('#findings-list .finding[data-id="syn-base-write"]').click();
        assert.equal(await page.locator('#operator-status').textContent(), original);
        const downloaded = page.waitForEvent('download');
        await page.locator('#export-decisions').click();
        const artifact = await downloaded;
        assert.match(artifact.suggestedFilename(), /^operator-decisions-.+\.json$/);
        const parsed = JSON.parse(fs.readFileSync(await artifact.path(), 'utf8'));
        assert.equal(parsed.events.length, 6);
        assert.equal(parsed.events[0].accepted_kind, 'direct_write');
        // A download event alone cannot attest a saved file. Explicitly
        // approve discard after checking the downloaded artifact above.
        let discardConfirmed = false;
        page.once('dialog', async (dialog) => {
          assert.match(dialog.message(), /журнал|решени/i);
          discardConfirmed = true;
          await dialog.accept();
        });
        await page.locator('#report-file').setInputFiles(path.join(root, 'fixtures/link-check.json'));
        await page.locator('#decision-form').waitFor({ state: 'hidden' });
        assert.equal(discardConfirmed, true);
        await page.locator('#binding-status').filter({ hasText: 'SHA-256 совпал' }).waitFor();
        assert.ok(await page.locator('#decision-form').isHidden());
        assert.deepEqual(external, []);
        await page.close();
      }
    }
    console.log('Shell browser: 4 viewport/theme cases passed');
  } finally { await browser.close(); }
})().catch((error) => { console.error(error); process.exitCode = 1; });
