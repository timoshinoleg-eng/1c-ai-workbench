# Passport Evidence Binding Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Воспроизводимо связать свежие `findings.json` и `link-check.json` по SHA-256 точных исходных байтов и безопасно показать результат в автономном экране `file://`.

**Architecture:** В Python один буфер `bytes` используется и для SHA-256, и для декодирования JSON; поле `findings_sha256` добавляется в существующую схему v1 как необязательное. В браузере тот же файл читается через `arrayBuffer()`, декодируется через `TextDecoder` и хешируется через локальный `crypto.subtle`; при mismatch отчёт не применяется, при legacy/unavailable он остаётся только непроверенным утверждением. Индексатор, схемы находок и автоматические статусы не меняются.

**Tech Stack:** Python 3.12, pytest, dependency-free HTML/CSS/JavaScript UMD, Node.js `node:test`, Playwright Chromium через `file://`.

## Global Constraints

- База: PR #39, SHA `624ad1a66e130f9ae9459529760e1316f01682c5`; прототип: PR #40, SHA `01619bf53ae5bd1045f27eba05e8c66fdc181ca7`, включая необходимую базу #22.
- Не менять исходные PR и `main`; работать только в `integration/passport-evidence-offline-2026-12-22`.
- Не устанавливать Rust, не менять Defender, не обращаться к HP, клиентским выгрузкам, LLM или внешним API.
- Не строить новый индексатор; replay использует только публичные фикстуры и существующий `scripts/33_collect_passport_review.py`.
- Не менять `status`, `provenance` и `kind` находок; автоматическая confirmation запрещена.
- Хеш доказывает только связь двух наборов байтов, не подлинность, свежесть индекса или смысл BSL.
- Экран сохраняет CSP, запрет произвольных путей/гиперссылок, клавиатуру и размер 900×640.
- Live Windows и живая 1С без фактического выполнения записываются как `NOT_RUN`.

---

### Task 1: Python SHA-256 contract

**Files:**

- Modify: `scripts/31_check_passport_links.py`
- Modify: `tests/test_passport_links.py`
- Modify: `tests/test_passport_review_materials.py`
- Modify: `tests/fixtures/document-passport/prihod-tovara.link-check.json`
- Modify: `docs/PASSPORT_REVIEW.md`

**Interfaces:**

- Produces: обязательное для новых отчётов верхнеуровневое поле `findings_sha256: str` из 64 строчных hex-символов; `schema_version` остаётся `1`.
- Preserves: `check_links(findings_path, export_root, manifest_path=None, module_map_path=None) -> dict`.

- [ ] **Step 1: Write failing tests**

Добавить тест, который считает обращения к `findings_path.read_bytes()`, проверяет ровно одно чтение, сравнивает хеш с `hashlib.sha256(исходные_байты)` и затем заменяет LF на CRLF без смены JSON-семантики:

```python
def test_findings_sha256_uses_the_same_exact_bytes_that_are_decoded(tmp_path: Path, monkeypatch: Any) -> None:
    findings, export, _ = _inputs(tmp_path)
    original = findings.read_bytes()
    reads = 0
    real_read_bytes = Path.read_bytes

    def observing_read_bytes(path: Path) -> bytes:
        nonlocal reads
        if path == findings:
            reads += 1
        return real_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", observing_read_bytes)
    first = checker.check_links(findings, export)
    assert reads == 1
    assert first["schema_version"] == 1
    assert first["findings_sha256"] == hashlib.sha256(original).hexdigest()

    findings.write_bytes(original.replace(b"\n", b"\r\n"))
    second = checker.check_links(findings, export)
    assert second["findings_sha256"] == hashlib.sha256(findings.read_bytes()).hexdigest()
    assert second["findings_sha256"] != first["findings_sha256"]
    assert second["results"] == first["results"]
```

Добавить в replay-тест сборщика:

```python
assert link_check["findings_sha256"] == hashlib.sha256((output / "findings.json").read_bytes()).hexdigest()
```

- [ ] **Step 2: Run tests on the old code and save RED output**

Run: `.venv/Scripts/python -m pytest tests/test_passport_links.py tests/test_passport_review_materials.py -q`
Expected: FAIL с `KeyError: 'findings_sha256'`; вывод сохранить в новом каталоге `demo-showcase/passport-review/evidence-binding-2026-12-22/logs/python-contract-red.txt`.

- [ ] **Step 3: Implement the minimal byte-identity contract**

В `check_links` использовать один буфер:

```python
findings_bytes = findings_path.read_bytes()
payload = json.loads(findings_bytes.decode("utf-8"))
if not isinstance(payload, dict):
    raise LinkCheckError(f"{findings_path}: корень JSON должен быть объектом.")
findings_sha256 = hashlib.sha256(findings_bytes).hexdigest()
```

Вернуть в отчёте рядом с `provenance`:

```python
"findings_sha256": findings_sha256,
```

Обновить опубликованный ожидаемый отчёт значением SHA-256 точных байтов его `prihod-tovara.findings.json`. В документации указать, что необязательное поле v1 обратно совместимо, а отсутствие поля означает только непроверенную привязку.

- [ ] **Step 4: Run focused and existing passport tests**

Run: `.venv/Scripts/python -m pytest tests/test_passport_links.py tests/test_passport_import.py tests/test_document_passport.py tests/test_passport_review_materials.py -q`
Expected: все тесты PASS; вывод сохранить в `logs/python-contract-green.txt`.

- [ ] **Step 5: Commit the working contract separately**

```bash
git add scripts/31_check_passport_links.py tests/test_passport_links.py tests/test_passport_review_materials.py tests/fixtures/document-passport/prihod-tovara.link-check.json docs/PASSPORT_REVIEW.md docs/superpowers/plans/2026-12-22-passport-evidence-binding.md demo-showcase/passport-review/evidence-binding-2026-12-22/logs
git commit -m "feat: bind link checks to exact findings bytes"
```

### Task 2: Offline core binding and legacy protection

**Files:**

- Create from #40/#22: `prototypes/workbench-desktop/**`
- Modify: `prototypes/workbench-desktop/review-core.js`
- Modify: `prototypes/workbench-desktop/review.js`
- Modify: `prototypes/workbench-desktop/review.html`
- Modify: `prototypes/workbench-desktop/review.css`
- Modify: `prototypes/workbench-desktop/tests/review-core.test.js`
- Modify: `prototypes/workbench-desktop/fixtures/link-check.json`

**Interfaces:**

- Produces: `async findingsBinding(report, bytes, subtle) -> {status, expected, actual}` где `status` — `legacy`, `matched`, `mismatch` или `unavailable`.
- Preserves: `parseFindings`, `parseLinkCheck`, `joinReport`, `sourceLink`; `viewModel(findings, joined, binding)` принимает необязательный binding, поэтому старые вызовы остаются непроверенными.

- [ ] **Step 1: Port only the prototype directory**

```bash
git checkout 01619bf53ae5bd1045f27eba05e8c66fdc181ca7 -- prototypes/workbench-desktop
git diff --cached --name-only
```

Expected: только `prototypes/workbench-desktop/`; исходные PR не меняются.

- [ ] **Step 2: Write failing JS regressions**

Добавить async-тесты для matched, legacy, mismatch при подмене quote/lines/owner, перестановке записей, смешении запусков, невалидном хеше, unavailable SHA-256, CRLF/LF и UTF-8. Ключевые проверки:

```js
const binding = await Review.findingsBinding(report, new TextEncoder().encode(findingsText), webcrypto.subtle);
assert.equal(binding.status, 'matched');
const rows = Review.viewModel(findings, joined, binding);
assert.equal(rows[0].quoteVerified, true);
assert.equal(rows[0].needsReview, false);
```

При mismatch передать даже ранее собранный `joined` и потребовать подавление положительных статусов:

```js
const row = Review.viewModel(altered, joined, { status: 'mismatch' })[0];
assert.equal(row.quoteMatched, false);
assert.equal(row.quoteVerified, false);
assert.equal(row.needsReview, true);
```

- [ ] **Step 3: Run JS tests against original #40 and save RED output**

Run: `npm test` в `prototypes/workbench-desktop/`.
Expected: FAIL из-за отсутствия `Review.findingsBinding`; сохранить `logs/javascript-binding-red.txt`.

- [ ] **Step 4: Implement hashing and conservative view states**

`parseLinkCheck` принимает отсутствующий хеш как legacy, но отклоняет присутствующий невалидный. `findingsBinding` не вызывает сеть и возвращает `unavailable`, если `subtle.digest` отсутствует. `viewModel` игнорирует `joined` при `mismatch`, вычисляет `quoteVerified` только для `matched`, а `needsReview` оставляет для draft, ambiguous, отсутствующей цитаты и любого не-`match` в text/files/owner.

- [ ] **Step 5: Import bytes in the browser and render separate evidence**

`readLocal(file)` возвращает `{bytes, text}` из одного `ArrayBuffer`. `importReport` сначала вычисляет binding; mismatch/invalid не применяет отчёт. Добавить отдельные подписи привязки, text/files/owner, статуса оператора и ручной сверки. Для `subscription_handler_candidate` выводить текстом `subscription`, `event`, `handler_module`, `handler_proc`, `source`, `matched_source`, `review_note`; отсутствующие поля не выдумывать.

- [ ] **Step 6: Run unit tests and commit the UI integration**

Run: `npm test`
Expected: PASS; сохранить `logs/javascript-binding-green.txt`.

```bash
git add prototypes/workbench-desktop demo-showcase/passport-review/evidence-binding-2026-12-22/logs
git commit -m "feat: verify artifact binding in offline review"
```

### Task 3: Browser file:// regressions and operator guide

**Files:**

- Modify: `prototypes/workbench-desktop/tests/review-browser.js`
- Modify: `prototypes/workbench-desktop/README.md`
- Create: `demo-showcase/passport-review/evidence-binding-2026-12-22/README.md`
- Create from browser: `demo-showcase/passport-review/evidence-binding-2026-12-22/review-normal.png`
- Create from browser: `demo-showcase/passport-review/evidence-binding-2026-12-22/review-mismatch.png`

**Interfaces:**

- Consumes: `findingsBinding`, импорт `{bytes, text}`, модель `quoteVerified/needsReview`.
- Produces: воспроизводимый браузерный сценарий без HTTP(S) и два изображения 900×640.

- [ ] **Step 1: Extend file:// browser scenarios**

Проверить нормальную связанную пару, legacy, подмену содержимого, перестановку/замену JSON-строк, смешение запусков, invalid hash, unavailable crypto, ambiguous owner, draft subscription без цитаты, UTF-8 и CRLF/LF. После mismatch проверить отсутствие прежних положительных подписей. Сохранить прежние keyboard, clipboard fallback, safe links, CSP/offline и viewport assertions.

- [ ] **Step 2: Install only development browser dependencies and run**

```bash
npm install
npx playwright install chromium
npm run test:browser
```

Expected: один итоговый `PASS browser: ...`; вывод сохранить в `logs/browser-green.txt`. Просмотр не требует Node или установки.

- [ ] **Step 3: Document two operator scenarios and evidence limits**

README показывает корректную пару и ошибочно смешанные файлы, команды replay/тестов, точные SHA и явно разграничивает связь байтов, утверждения проверки, статус оператора и ручную сверку. Live Windows, физическое окно, системный буфер и живая 1С отмечаются по факту.

### Task 4: Fresh replay and final acceptance

**Files:**

- Create: `demo-showcase/passport-review/evidence-binding-2026-12-22/replay-input/**`
- Create: `demo-showcase/passport-review/evidence-binding-2026-12-22/replay/**`
- Create: `demo-showcase/passport-review/evidence-binding-2026-12-22/logs/commands.txt`
- Create: `demo-showcase/passport-review/evidence-binding-2026-12-22/logs/final-tests.txt`

**Interfaces:**

- Consumes: только `tests/fixtures/passport-review-mcp`, `tests/fixtures/passport-review-subscription-source`, `tests/fixtures/passport-demo-dump`.
- Produces: свежие `findings.json` и `link-check.json` без ручного редактирования между сборкой и импортом.

- [ ] **Step 1: Build public replay input and run collector**

Скопировать сохранённые MCP-ответы в новый `replay-input`, заменить только ответ подписки публичной фикстурой #39 и выполнить:

```bash
.venv/Scripts/python scripts/33_collect_passport_review.py --document Document.ПеремещениеПроб --export-root tests/fixtures/passport-demo-dump --saved-responses demo-showcase/passport-review/evidence-binding-2026-12-22/replay-input --snapshot-id evidence-binding-2026-12-22 --snapshot-date 2026-12-22 --output demo-showcase/passport-review/evidence-binding-2026-12-22/replay
```

Expected: exit 0, `mode=saved-mcp`, все находки draft, подписка без path/quote/lines, `findings_sha256` равен SHA-256 файла.

- [ ] **Step 2: Import the fresh pair directly in file:// browser**

Браузерный тест использует пути `replay/findings.json` и `replay/link-check.json` без промежуточной правки, проверяет `matched`, отображение подписки и обязательную ручную сверку.

- [ ] **Step 3: Run final tests and inspect the diff**

```bash
.venv/Scripts/python -m pytest tests/test_passport_links.py tests/test_passport_import.py tests/test_document_passport.py tests/test_passport_review_materials.py -q
npm test
npm run test:browser
git diff --check 624ad1a66e130f9ae9459529760e1316f01682c5..HEAD
git diff --stat 624ad1a66e130f9ae9459529760e1316f01682c5..HEAD
git status --short
```

Expected: тесты PASS, diff ограничен контрактом, прототипом, документацией и новыми доказательствами; существующие функции не удалены.

- [ ] **Step 4: Commit evidence, push the integration branch and open a draft PR**

```bash
git add demo-showcase/passport-review/evidence-binding-2026-12-22 prototypes/workbench-desktop/README.md prototypes/workbench-desktop/tests/review-browser.js
git commit -m "test: publish passport evidence replay acceptance"
git push -u origin integration/passport-evidence-offline-2026-12-22
```

Draft PR направить в базу #39 `verify/windows-subscriptions-30-34`, не в `main`; в описании указать коммиты, команды, фактический вывод, SHA и `NOT_RUN` для невыполненных LIVE-проверок.
