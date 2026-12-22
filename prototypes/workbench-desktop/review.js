(function () {
  'use strict';

  const Review = window.WorkbenchReview;
  const $ = (id) => document.getElementById(id);
  const state = {
    findings: null,
    findingsBytes: null,
    report: null,
    binding: { status: 'no-report', expected: null, actual: null },
    joined: null,
    rows: [],
    selectedId: null,
    filter: 'all'
  };
  const MAX_FILE_BYTES = 5 * 1024 * 1024;
  let importGeneration = 0;

  function text(id, value) {
    $(id).textContent = value;
  }

  function setStatus(id, label, kind) {
    const element = $(id);
    element.textContent = label;
    element.className = 'status ' + kind;
  }

  function showError(message) {
    text('error', message);
    $('error').hidden = false;
    $('error').focus();
  }

  function clearError() {
    $('error').hidden = true;
    $('error').textContent = '';
  }

  function reset() {
    state.findings = null;
    state.findingsBytes = null;
    state.report = null;
    state.binding = { status: 'no-report', expected: null, actual: null };
    state.joined = null;
    state.rows = [];
    state.selectedId = null;
    $('review-screen').hidden = true;
    $('empty-state').hidden = false;
    text('findings-state', 'Обязательный файл');
    $('findings-state').className = 'file-state';
    text('report-state', 'Необязательно · версия 1 + SHA-256');
    $('report-state').className = 'file-state';
    text('live-status', 'Выберите локальный findings.json.');
  }

  async function readLocal(file) {
    if (!file) throw new Review.ReviewInputError('Файл не выбран.');
    if (file.size > MAX_FILE_BYTES) {
      throw new Review.ReviewInputError('Файл больше 5 МБ и не открыт. Выберите отдельный findings.json или link-check.json.');
    }
    const bytes = new Uint8Array(await file.arrayBuffer());
    let decoded;
    try {
      decoded = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
    } catch (error) {
      throw new Review.ReviewInputError('Файл не является корректным UTF-8; содержимое не импортировано.');
    }
    return { bytes, text: decoded };
  }

  function fileName(file) {
    return file.name.replace(/[\r\n]/g, ' ');
  }

  function selectRow(id, focus) {
    state.selectedId = id;
    renderList();
    renderDetail();
    text('live-status', 'Выбрана запись ' + id + '.');
    if (focus) {
      const selected = $('findings-list').querySelector('[aria-selected="true"]');
      if (selected) selected.focus();
    }
  }

  function visibleRows() {
    return state.filter === 'review' ? state.rows.filter((row) => row.needsReview) : state.rows;
  }

  function flag(label, kind) {
    const span = document.createElement('span');
    span.textContent = label;
    if (kind) span.className = kind;
    return span;
  }

  function renderList() {
    const list = $('findings-list');
    list.replaceChildren();
    const rows = visibleRows();
    if (rows.length && !rows.some((row) => row.id === state.selectedId)) state.selectedId = rows[0].id;
    rows.forEach((row) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'finding' + (row.needsReview ? ' needs' : '');
      button.setAttribute('role', 'option');
      button.setAttribute('aria-selected', String(row.id === state.selectedId));
      button.tabIndex = row.id === state.selectedId ? 0 : -1;
      button.dataset.id = row.id;

      const id = document.createElement('span');
      id.className = 'row-id';
      id.textContent = row.id;
      const path = document.createElement('span');
      path.className = 'row-path';
      path.textContent = row.path;
      const flags = document.createElement('span');
      flags.className = 'row-flags';
      const quoteLabel = row.quoteVerified
        ? 'Связанный отчёт: совпадение'
        : (row.quoteMatched ? 'Отчёт: утверждает совпадение' : (row.report ? 'Отчёт: совпадение не указано' : 'Текст не проверен'));
      flags.append(
        flag(quoteLabel, row.quoteVerified ? 'matched' : 'needs'),
        flag(row.operatorReviewed ? 'Исходник: оператор подтвердил' : 'Исходник: не подтверждено', row.operatorReviewed ? 'matched' : 'needs'),
        flag(row.needsReview ? 'Требует сверки' : 'Сверка завершена', row.needsReview ? 'needs' : 'matched')
      );
      button.append(id, path, flags);
      button.addEventListener('click', () => selectRow(row.id, false));
      button.addEventListener('keydown', (event) => {
        const current = rows.findIndex((item) => item.id === row.id);
        let next = null;
        if (event.key === 'ArrowDown') next = Math.min(rows.length - 1, current + 1);
        if (event.key === 'ArrowUp') next = Math.max(0, current - 1);
        if (event.key === 'Home') next = 0;
        if (event.key === 'End') next = rows.length - 1;
        if (next !== null) {
          event.preventDefault();
          selectRow(rows[next].id, true);
        }
      });
      list.append(button);
    });
    if (!rows.length) {
      const empty = document.createElement('p');
      empty.textContent = 'В этом фильтре записей нет.';
      list.append(empty);
    }
  }

  function renderSummary() {
    const counts = Review.summary(state.rows);
    const summary = $('summary');
    summary.replaceChildren();
    for (const [key, label] of [['quoteMatched', 'В отчёте указано совпадение'], ['operatorReviewed', 'Исходник: оператор подтвердил'], ['needsReview', 'Требует сверки']]) {
      const item = document.createElement('div');
      item.className = 'summary-item';
      const number = document.createElement('strong');
      number.textContent = String(counts[key]);
      const caption = document.createElement('span');
      caption.textContent = label;
      item.append(number, caption);
      summary.append(item);
    }
    text('filter-all', 'Все записи · ' + state.rows.length);
    text('filter-review', 'Требует сверки · ' + counts.needsReview);
  }

  function renderBinding() {
    const binding = state.binding || { status: 'no-report' };
    const labels = {
      'no-report': 'Привязка артефактов: отчёт не загружен',
      pending: 'Привязка артефактов: проверка SHA-256',
      matched: 'Привязка артефактов: SHA-256 совпал',
      mismatch: 'Привязка артефактов: SHA-256 не совпал',
      legacy: 'Привязка артефактов: не проверена (старый формат)',
      unavailable: 'Привязка артефактов: SHA-256 недоступен',
      invalid: 'Привязка артефактов: невалидный хеш',
      'not-applied': 'Привязка артефактов: отчёт не применён'
    };
    const label = labels[binding.status] || labels['not-applied'];
    setStatus('binding-status', label, binding.status === 'matched' ? 'ok' : (binding.status === 'mismatch' || binding.status === 'invalid' ? 'bad' : 'warn'));
    let detail = 'Добавьте link-check.json из того же запуска.';
    if (binding.status === 'pending') detail = 'Прежний отчёт снят. До завершения проверки его положительные статусы не применяются.';
    if (binding.status === 'matched') detail = 'findings_sha256: ' + binding.actual;
    if (binding.status === 'mismatch') detail = 'Ожидался ' + binding.expected + '; фактический ' + binding.actual + '. Отчёт не применён.';
    if (binding.status === 'legacy') detail = 'Поле findings_sha256 отсутствует. Хеш не восстанавливается; отчёт показан только как непроверенные утверждения.';
    if (binding.status === 'unavailable') detail = 'Локальная реализация SHA-256 недоступна. Совпадение не засчитано; отчёт показан только как непроверенные утверждения.';
    if (binding.status === 'invalid' || binding.status === 'not-applied') detail = 'Положительные статусы отчёта скрыты. Выберите корректный отчёт из того же запуска.';
    text('binding-detail', detail);
  }

  function evidenceStatus(id, label, area, row) {
    if (!row.report) {
      setStatus(id, label + ': отчёт не применён', 'warn');
      return;
    }
    const status = row.report[area].status;
    const matched = status === 'match';
    const bound = state.binding.status === 'matched';
    let message;
    if (bound) message = label + ': ' + (matched ? 'совпадение' : status) + ' в связанном отчёте';
    else message = label + ': ' + (matched ? 'отчёт утверждает совпадение' : 'отчёт утверждает ' + status);
    setStatus(id, message, bound && matched ? 'ok' : 'warn');
  }

  function subscriptionValue(value) {
    return typeof value === 'string' && value.trim() ? value : 'Не указано — ручная сверка';
  }

  function renderSubscription(finding) {
    const visible = finding.kind === 'subscription_handler_candidate';
    $('subscription-details').hidden = !visible;
    if (!visible) return;
    text('subscription-name', subscriptionValue(finding.subscription));
    text('subscription-event', subscriptionValue(finding.event));
    text('subscription-source', subscriptionValue(finding.source));
    text('subscription-matched-source', subscriptionValue(finding.matched_source));
    text('subscription-handler-module', subscriptionValue(finding.handler_module));
    text('subscription-handler-proc', subscriptionValue(finding.handler_proc));
    text('subscription-review-note', subscriptionValue(finding.review_note));
  }

  function renderDetail() {
    const row = state.rows.find((item) => item.id === state.selectedId);
    if (!row) return;
    const finding = row.finding;
    text('finding-title', finding.register || finding.subscription || finding.procedure || finding.module || 'Находка без названия');
    text('finding-id', finding.id + (finding.procedure ? ' · ' + finding.procedure : ''));
    text('finding-kind', finding.kind || 'kind не указан');
    const range = Number.isInteger(finding.line_start) ? ' · строки ' + finding.line_start + '–' + String(finding.line_end) : '';
    text('finding-path', row.path + range);
    const owner = finding.owner === 'base'
      ? 'база'
      : (finding.owner === 'extension' ? 'расширение ' + subscriptionValue(finding.extension_name) : 'не указан — ручная сверка');
    text('finding-owner', 'Владелец в findings.json: ' + owner);
    text('quote', typeof finding.quote === 'string' && finding.quote ? finding.quote : 'Цитата отсутствует; требуется ручная сверка.');

    evidenceStatus('quote-status', 'Текст', 'text', row);
    evidenceStatus('files-status', 'Файл', 'files', row);
    evidenceStatus('owner-status', 'Владелец', 'owner', row);
    setStatus('operator-status', row.operatorReviewed ? 'Исходный файл: оператор подтвердил вывод' : 'Исходный файл: оператор не подтвердил вывод', row.operatorReviewed ? 'ok' : 'warn');
    setStatus('review-status', row.needsReview ? 'Требует сверки' : 'Сверка завершена', row.needsReview ? 'warn' : 'ok');

    $('owner-warning').hidden = !row.ownerAmbiguous;
    if (row.ownerAmbiguous) text('owner-warning', 'Неоднозначный владелец. ' + row.report.owner.message);
    const attention = $('attention');
    attention.replaceChildren();
    row.attention.forEach((message) => {
      if (row.ownerAmbiguous && message === row.report.owner.message) return;
      const item = document.createElement('li');
      item.textContent = message;
      attention.append(item);
    });

    renderSubscription(finding);
    $('source-link').value = row.link || '';
    $('source-link').placeholder = row.link ? '' : 'Ссылка недоступна: проверьте путь и диапазон строк';
    $('copy-link').disabled = !row.link;
    text('link-hint', row.link ? 'Схема фиксирована: source://. Путь не открывается.' : 'Небезопасный или отсутствующий путь не превращается в ссылку.');
  }

  function renderAll() {
    clearError();
    state.rows = Review.viewModel(state.findings, state.joined, state.binding);
    if (!state.selectedId && state.rows.length) state.selectedId = state.rows[0].id;
    $('empty-state').hidden = true;
    $('review-screen').hidden = false;
    text('document-title', state.findings.object.synonym ? state.findings.object.full_name + ' · ' + state.findings.object.synonym : state.findings.object.full_name);
    const reportLabels = {
      matched: 'отчёт связан по SHA-256',
      mismatch: 'отчёт не применён: другой SHA-256',
      legacy: 'старый отчёт без SHA-256',
      unavailable: 'SHA-256 недоступен',
      invalid: 'отчёт не применён',
      'not-applied': 'отчёт не применён'
    };
    text('snapshot-title', 'Снимок: ' + state.findings.snapshot.id + ' · записей: ' + state.rows.length + (state.report ? ' · ' + reportLabels[state.binding.status] : ' · без отчёта ссылок'));
    renderBinding();
    renderSummary();
    renderList();
    renderDetail();
  }

  async function importFindings(file) {
    const generation = ++importGeneration;
    reset();
    clearError();
    try {
      const local = await readLocal(file);
      if (generation !== importGeneration) return;
      const data = Review.parseFindings(local.text);
      state.findings = data;
      state.findingsBytes = local.bytes;
      text('findings-state', fileName(file) + ' · открыт локально');
      $('findings-state').className = 'file-state ok';
      renderAll();
      text('live-status', 'Открыто записей: ' + state.rows.length + '. Добавьте отчёт ссылок или выберите запись.');
    } catch (error) {
      if (generation !== importGeneration) return;
      reset();
      showError('findings.json не открыт. ' + error.message);
    }
  }

  async function importReport(file) {
    clearError();
    if (!state.findings) {
      showError('Сначала откройте findings.json, затем добавьте link-check.json.');
      return;
    }
    const generation = ++importGeneration;
    const findings = state.findings;
    const findingsBytes = state.findingsBytes;
    state.report = null;
    state.joined = null;
    state.binding = { status: 'pending', expected: null, actual: null };
    text('report-state', fileName(file) + ' · проверка SHA-256');
    $('report-state').className = 'file-state';
    renderAll();
    try {
      const local = await readLocal(file);
      if (generation !== importGeneration) return;
      const report = Review.parseLinkCheck(local.text);
      const subtle = window.crypto && window.crypto.subtle;
      const binding = await Review.findingsBinding(report, findingsBytes, subtle);
      if (generation !== importGeneration) return;
      state.report = report;
      state.binding = binding;
      if (binding.status === 'mismatch') {
        state.joined = null;
        text('report-state', fileName(file) + ' · SHA-256 не совпал; отчёт не применён');
        $('report-state').className = 'file-state bad';
        renderAll();
        showError('link-check.json не применён: SHA-256 фактических байтов findings.json не совпал. Прежние положительные статусы скрыты.');
        text('live-status', 'Файлы не относятся к одной паре по SHA-256. Проверьте, не смешаны ли запуски.');
        return;
      }
      const joined = Review.joinReport(findings, report);
      state.joined = joined;
      if (binding.status === 'matched') {
        text('report-state', fileName(file) + ' · SHA-256 совпал');
        $('report-state').className = 'file-state ok';
      } else if (binding.status === 'legacy') {
        text('report-state', fileName(file) + ' · старый формат; утверждения не проверены');
        $('report-state').className = 'file-state';
      } else {
        text('report-state', fileName(file) + ' · SHA-256 недоступен; совпадение не засчитано');
        $('report-state').className = 'file-state';
      }
      renderAll();
      text('live-status', binding.status === 'matched'
        ? 'Привязка двух артефактов совпала. Смысл находок автоматически не подтверждён.'
        : 'Отчёт импортирован только как непроверенные утверждения; требуется ручная сверка.');
    } catch (error) {
      if (generation !== importGeneration) return;
      state.report = null;
      state.joined = null;
      state.binding = { status: 'invalid', expected: null, actual: null };
      text('report-state', 'Отчёт не применён');
      $('report-state').className = 'file-state bad';
      renderAll();
      showError('link-check.json не применён. ' + error.message);
    }
  }

  async function copyLink() {
    const input = $('source-link');
    if (!input.value) return;
    try {
      if (!navigator.clipboard || !navigator.clipboard.writeText) throw new Error('Clipboard API недоступен');
      await navigator.clipboard.writeText(input.value);
      text('live-status', 'Скопировано: ' + input.value);
      return;
    } catch (error) {
      input.focus();
      input.select();
      try {
        if (document.execCommand && document.execCommand('copy')) {
          text('live-status', 'Скопировано: ' + input.value);
          return;
        }
      } catch (ignored) { /* остаётся ручное копирование */ }
      input.focus();
      input.select();
      text('live-status', 'Не удалось скопировать. Скопируйте ссылку вручную: текст выделен.');
    }
  }

  $('import-findings').addEventListener('click', () => $('findings-file').click());
  $('import-report').addEventListener('click', () => $('report-file').click());
  $('findings-file').addEventListener('change', async (event) => {
    const file = event.target.files[0];
    event.target.value = '';
    if (file) await importFindings(file);
  });
  $('report-file').addEventListener('change', async (event) => {
    const file = event.target.files[0];
    event.target.value = '';
    if (file) await importReport(file);
  });
  $('filter-all').addEventListener('click', () => {
    state.filter = 'all';
    $('filter-all').setAttribute('aria-pressed', 'true');
    $('filter-review').setAttribute('aria-pressed', 'false');
    renderList();
    renderDetail();
  });
  $('filter-review').addEventListener('click', () => {
    state.filter = 'review';
    $('filter-all').setAttribute('aria-pressed', 'false');
    $('filter-review').setAttribute('aria-pressed', 'true');
    renderList();
    renderDetail();
  });
  $('copy-link').addEventListener('click', copyLink);
  $('source-link').addEventListener('focus', (event) => event.target.select());
}());
