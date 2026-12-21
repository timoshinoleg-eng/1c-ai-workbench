(function () {
  'use strict';

  const Review = window.WorkbenchReview;
  const $ = (id) => document.getElementById(id);
  const state = {
    findings: null,
    report: null,
    joined: null,
    rows: [],
    selectedId: null,
    filter: 'all'
  };
  const MAX_FILE_BYTES = 5 * 1024 * 1024;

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
    state.report = null;
    state.joined = null;
    state.rows = [];
    state.selectedId = null;
    $('review-screen').hidden = true;
    $('empty-state').hidden = false;
    text('findings-state', 'Обязательный файл');
    $('findings-state').className = 'file-state';
    text('report-state', 'Необязательно · только версия 1');
    $('report-state').className = 'file-state';
    text('live-status', 'Выберите локальный findings.json.');
  }

  async function readLocal(file) {
    if (!file) throw new Review.ReviewInputError('Файл не выбран.');
    if (file.size > MAX_FILE_BYTES) {
      throw new Review.ReviewInputError('Файл больше 5 МБ и не открыт. Выберите отдельный findings.json или link-check.json.');
    }
    return file.text();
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
      flags.append(
        flag(row.quoteMatched ? 'Цитата совпала' : 'Цитата не проверена', row.quoteMatched ? 'matched' : 'needs'),
        flag(row.operatorReviewed ? 'Оператор проверил' : 'Вывод не подтверждён', row.operatorReviewed ? 'matched' : 'needs')
      );
      if (row.needsReview) flags.append(flag('Требует сверки', 'needs'));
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
    for (const [key, label] of [['quoteMatched', 'Совпала цитата'], ['operatorReviewed', 'Проверил оператор'], ['needsReview', 'Требует сверки']]) {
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

  function renderDetail() {
    const row = state.rows.find((item) => item.id === state.selectedId);
    if (!row) return;
    const finding = row.finding;
    text('finding-title', finding.register || finding.procedure || finding.module || 'Находка без названия');
    text('finding-id', finding.id + (finding.procedure ? ' · ' + finding.procedure : ''));
    text('finding-kind', finding.kind || 'kind не указан');
    const range = Number.isInteger(finding.line_start) ? ' · строки ' + finding.line_start + '–' + String(finding.line_end) : '';
    text('finding-path', row.path + range);
    text('quote', typeof finding.quote === 'string' && finding.quote ? finding.quote : 'Цитата отсутствует; требуется ручная сверка.');

    setStatus('quote-status', row.quoteMatched ? 'Совпала цитата' : (row.report ? 'Цитата требует сверки' : 'Цитата не проверена'), row.quoteMatched ? 'ok' : 'warn');
    setStatus('operator-status', row.operatorReviewed ? 'Вывод проверил оператор' : 'Вывод не подтверждён оператором', row.operatorReviewed ? 'ok' : 'warn');
    setStatus('review-status', row.needsReview ? 'Требует сверки' : 'Сверка завершена', row.needsReview ? 'warn' : 'ok');

    $('owner-warning').hidden = !row.ownerAmbiguous;
    if (row.ownerAmbiguous) text('owner-warning', 'Неоднозначный владелец. ' + row.report.owner.message);
    const attention = $('attention');
    attention.replaceChildren();
    row.attention.forEach((message) => {
      const item = document.createElement('li');
      item.textContent = message;
      attention.append(item);
    });

    $('source-link').value = row.link || '';
    $('source-link').placeholder = row.link ? '' : 'Ссылка недоступна: проверьте путь и диапазон строк';
    $('copy-link').disabled = !row.link;
    text('link-hint', row.link ? 'Схема фиксирована: source://. Путь не открывается.' : 'Небезопасный или отсутствующий путь не превращается в ссылку.');
  }

  function renderAll() {
    clearError();
    state.rows = Review.viewModel(state.findings, state.joined);
    if (!state.selectedId && state.rows.length) state.selectedId = state.rows[0].id;
    $('empty-state').hidden = true;
    $('review-screen').hidden = false;
    text('document-title', state.findings.object.synonym ? state.findings.object.full_name + ' · ' + state.findings.object.synonym : state.findings.object.full_name);
    text('snapshot-title', 'Снимок: ' + state.findings.snapshot.id + ' · записей: ' + state.rows.length + (state.report ? ' · отчёт сопоставлен' : ' · без отчёта ссылок'));
    renderSummary();
    renderList();
    renderDetail();
  }

  async function importFindings(file) {
    reset();
    clearError();
    try {
      const data = Review.parseFindings(await readLocal(file));
      state.findings = data;
      text('findings-state', fileName(file) + ' · открыт локально');
      $('findings-state').className = 'file-state ok';
      renderAll();
      text('live-status', 'Открыто записей: ' + state.rows.length + '. Добавьте отчёт ссылок или выберите запись.');
    } catch (error) {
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
    try {
      const report = Review.parseLinkCheck(await readLocal(file));
      const joined = Review.joinReport(state.findings, report);
      state.report = report;
      state.joined = joined;
      text('report-state', fileName(file) + ' · сопоставлен полностью');
      $('report-state').className = 'file-state ok';
      renderAll();
      text('live-status', 'Отчёт сопоставлен. Совпадение цитаты не меняет статус оператора.');
    } catch (error) {
      state.report = null;
      state.joined = null;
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
