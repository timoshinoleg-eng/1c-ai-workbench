(function () {
  'use strict';

  const Review = window.WorkbenchReview;
  const Decisions = window.WorkbenchDecisions;
  const $ = (id) => document.getElementById(id);
  const state = {
    findings: null,
    findingsBytes: null,
    report: null,
    reportBytes: null,
    decisionContext: null,
    decisionJournal: null,
    decisionBusy: false,
    decisionRenderedId: null,
    decisionDirty: false,
    decisionResetNotice: '',
    binding: { status: 'no-report', expected: null, actual: null },
    joined: null,
    rows: [],
    limits: null,
    selectedId: null,
    filter: 'all'
  };
  const MAX_FILE_BYTES = 5 * 1024 * 1024;
  // Bounds untrusted findings.limits growth in #attention; the full list stays in the block above.
  const LIMIT_WARNING_MAX = 5;
  let importGeneration = 0;

  function text(id, value) {
    $(id).textContent = value;
  }

  function setStatus(id, label, kind) {
    const element = $(id);
    element.textContent = label;
    element.className = 'status ' + kind;
  }

  function showError(message, recovery) {
    text('error', message);
    $('error').hidden = false;
    const box = $('error-actions');
    const reportBtn = $('error-pick-report');
    const findingsBtn = $('error-pick-findings');
    if (box && reportBtn && findingsBtn) {
      reportBtn.hidden = recovery !== 'report';
      findingsBtn.hidden = recovery !== 'findings' && recovery !== 'report';
      box.hidden = recovery !== 'report' && recovery !== 'findings';
    }
    $('error').focus();
  }

  function clearError() {
    $('error').hidden = true;
    $('error').textContent = '';
    const box = $('error-actions');
    if (box) box.hidden = true;
  }

  function setResetNotice(priorCount) {
    state.decisionResetNotice = priorCount > 0
      ? 'Прежний журнал решений (' + priorCount + ' записей истории) сброшен при повторном или новом импорте входных файлов. Чтобы продолжить, откройте ту же пару файлов и импортируйте ранее скачанный JSON решений.'
      : '';
    const box = $('journal-reset-notice');
    if (box) {
      box.hidden = !state.decisionResetNotice;
      box.textContent = state.decisionResetNotice;
    }
  }

  function confirmDiscardUnsavedJournal(actionLabel) {
    const journal = state.decisionJournal;
    if (!state.decisionDirty || !journal || !journal.events.length) return true;
    const message = 'В журнале решений есть несохранённые изменения (' + journal.events.length +
      ' записей истории). ' + actionLabel + ' сбросит этот журнал. Сначала скачайте журнал, если он нужен. Продолжить без сохранения?';
    if (typeof window.confirm === 'function' && !window.confirm(message)) {
      text('live-status', actionLabel + ' отменён: несохранённый журнал решений сохранён.');
      return false;
    }
    return true;
  }

  function clearLimits() {
    state.limits = null;
    $('limits-panel').hidden = true;
    $('limits-details').open = false;
    $('limits-status').textContent = 'Границы проверки: нет данных';
    $('limits-note').textContent = '';
    $('limits-list').replaceChildren();
  }

  function limitsStatusText(model) {
    if (model.state === 'absent') return 'Границы проверки: в findings.json не указаны';
    if (model.state === 'unreadable') return 'Границы проверки: поле limits не разобрано';
    if (model.state === 'empty') return 'Границы проверки: 0 записей';
    return 'Границы проверки: ' + model.counts.total + ' записей (пробелы источника: ' +
      model.counts.sourceGaps + ' · закрытые модули: ' + model.counts.closedModules + ')';
  }

  function limitsNoteText(model) {
    const parts = [model.reportBound
      ? 'Записи ниже — утверждения findings.json. Совпадение SHA-256 связывает только байты двух файлов и не подтверждает полноту обхода.'
      : 'Записи ниже — утверждения findings.json. Пара файлов не связана по SHA-256, поэтому отчётом эти границы не подтверждены.'];
    if (model.state === 'absent') parts.push('Отсутствие списка не является доказательством полноты.');
    if (model.state === 'unreadable') parts.push('Поле limits не является объектом; полнота не подтверждена.');
    if (model.state === 'empty') parts.push('Пустой список не является доказательством полноты.');
    if (model.unusable > 0) parts.push('Не разобрано записей: ' + model.unusable + '.');
    parts.push('Статус паспорта, включая ИТОГОВЫЙ, не является доказательством полного охвата.');
    return parts.join(' ');
  }

  function limitsItemText(entry) {
    if (entry.kind === 'source_gaps') {
      return 'Пробел источника: ' + (entry.what || 'описание не указано') +
        (entry.path ? ' · путь: ' + entry.path : '') + (entry.note ? ' — ' + entry.note : '');
    }
    return 'Закрытый модуль: ' + (entry.module || 'имя не указано') +
      (entry.path ? ' · ' + entry.path : '') + (entry.note ? ' — ' + entry.note : '');
  }

  function limitWarningText(warning, model) {
    const tail = model && model.reportBound ? '' : ' Отчётом не подтверждено.';
    if (warning.kind === 'source_gap') {
      return 'Границы проверки (findings.json): пробел источника «' + (warning.what || 'описание не указано') + '»' +
        (warning.note ? ' — ' + warning.note : '') + '.' + tail;
    }
    return 'Границы проверки (findings.json): закрытый модуль «' + (warning.module || 'имя не указано') + '»' +
      (warning.path ? ' (' + warning.path + ')' : '') + (warning.note ? ' — ' + warning.note : '') + '.' + tail;
  }

  // Boundaries always derive from the current findings and the current binding:
  // nothing is cached across a new import or a failed asynchronous binding.
  function renderLimits() {
    if (!state.findings) { clearLimits(); return; }
    const model = Review.limitsModel(state.findings, state.binding);
    state.limits = model;
    $('limits-panel').hidden = false;
    $('limits-status').textContent = limitsStatusText(model);
    $('limits-note').textContent = limitsNoteText(model);
    const list = $('limits-list');
    list.replaceChildren();
    for (const entry of model.sourceGaps.concat(model.closedModules)) {
      const item = document.createElement('li');
      item.textContent = limitsItemText(entry);
      list.append(item);
    }
  }

  function reset() {
    state.findings = null;
    state.findingsBytes = null;
    state.report = null;
    clearDecisions();
    state.decisionResetNotice = '';
    setResetNotice(0);
    state.binding = { status: 'no-report', expected: null, actual: null };
    state.joined = null;
    state.rows = [];
    state.selectedId = null;
    $('review-screen').hidden = true;
    $('empty-state').hidden = false;
    clearLimits();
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
    if (state.selectedId !== id) {
      $('decision-note').value = '';
      $('decision-status').value = 'unresolved';
      $('decision-kind').value = '';
    }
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
    const decisionsById = new Map();
    if (state.decisionJournal) {
      for (const event of state.decisionJournal.events) decisionsById.set(event.id, event);
    }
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
        flag(quoteLabel, row.quoteVerified ? 'info' : 'needs'),
        flag(row.operatorReviewed ? 'Исходник: оператор подтвердил' : 'Исходник: не подтверждено', row.operatorReviewed ? 'info' : 'needs'),
        flag(row.needsReview ? 'Требует сверки' : 'Сверка завершена', row.needsReview ? 'needs' : 'info')
      );
      if (state.decisionJournal) {
        const decided = decisionsById.get(row.id);
        flags.append(decided
          ? flag('Журнал: ' + decisionStatusRu(decided.status), 'info')
          : flag('Нет решения в журнале', 'needs'));
      }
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

  const AREA_STATUS_RU = {
    text: {
      invalid_reference: 'ссылка на цитату не подтверждена', lines_mismatch: 'диапазон строк не совпал',
      ambiguous_quote: 'несколько совпадений цитаты', not_checked: 'не проверено', not_found: 'цитата не найдена'
    },
    files: {
      invalid_reference: 'файл не найден по ссылке', not_checked: 'не проверено', not_listed: 'файла нет в манифесте',
      mismatch: 'не совпадает с манифестом', not_found: 'файл не найден'
    },
    owner: {
      ambiguous: 'несколько кандидатов', not_found: 'не найден', invalid_reference: 'ссылка не подтверждена',
      not_checked: 'не проверен'
    }
  };
  const DECISION_STATUS_RU = { accepted: 'принято', rejected: 'отклонено', unresolved: 'не разрешено' };
  const KIND_LABELS = { direct_write: 'Прямая запись в регистр (direct_write)', register_declaration: 'Декларация регистра (register_declaration)' };

  function decisionStatusRu(status) {
    return DECISION_STATUS_RU[status] || String(status);
  }

  function areaStatusRu(area, status) {
    return (AREA_STATUS_RU[area] && AREA_STATUS_RU[area][status]) || String(status);
  }

  function evidenceStatus(id, label, area, row) {
    if (!row.report) {
      setStatus(id, label + ': отчёт не применён', 'warn');
      return;
    }
    const status = row.report[area].status;
    const matched = status === 'match';
    const bound = state.binding.status === 'matched';
    const human = matched ? 'совпадение' : areaStatusRu(area, status);
    const message = bound
      ? label + ': ' + human + ' в связанном отчёте'
      : label + ': ' + (matched ? 'отчёт утверждает совпадение' : 'отчёт утверждает ' + human);
    setStatus(id, message, bound && matched ? 'neutral' : 'warn');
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

  function renderDecisionEvidence(row, finding) {
    text('de-id', finding.id + (finding.procedure ? ' · ' + finding.procedure : ''));
    text('de-kind', finding.kind || 'kind не указан');
    const range = Number.isInteger(finding.line_start) ? ' · строки ' + finding.line_start + '–' + String(finding.line_end) : '';
    text('de-path', row.path + range);
    const owner = finding.owner === 'base'
      ? 'база'
      : (finding.owner === 'extension' ? 'расширение ' + subscriptionValue(finding.extension_name) : 'не указан — ручная сверка');
    text('de-owner', 'Владелец в findings.json: ' + owner);
    text('de-quote', typeof finding.quote === 'string' && finding.quote ? finding.quote : 'Цитата отсутствует; требуется ручная сверка.');
    evidenceStatus('de-text-status', 'Текст', 'text', row);
    evidenceStatus('de-files-status', 'Файл', 'files', row);
    evidenceStatus('de-owner-status', 'Владелец', 'owner', row);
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
    setStatus('operator-status', row.operatorReviewed ? 'Исходный файл: оператор подтвердил вывод' : 'Исходный файл: оператор не подтвердил вывод', row.operatorReviewed ? 'neutral' : 'warn');
    setStatus('review-status', row.needsReview ? 'Требует сверки' : 'Сверка завершена', row.needsReview ? 'warn' : 'neutral');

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
    if (state.limits) {
      const warnings = Review.limitWarnings(state.limits, finding);
      for (const warning of warnings.slice(0, LIMIT_WARNING_MAX)) {
        const item = document.createElement('li');
        item.textContent = limitWarningText(warning, state.limits);
        attention.append(item);
      }
      if (warnings.length > LIMIT_WARNING_MAX) {
        const item = document.createElement('li');
        item.textContent = 'Границы проверки: ещё ' + (warnings.length - LIMIT_WARNING_MAX) +
          ' записей — см. блок «Границы проверки» выше.';
        attention.append(item);
      }
    }

    renderDecisionEvidence(row, finding);
    renderSubscription(finding);
    $('source-link').value = row.link || '';
    $('source-link').placeholder = row.link ? '' : 'Ссылка недоступна: проверьте путь и диапазон строк';
    $('copy-link').disabled = !row.link;
    text('link-hint', row.link ? 'Схема фиксирована: source://. Путь не открывается.' : 'Небезопасный или отсутствующий путь не превращается в ссылку.');
    renderDecisions();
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
    renderLimits();
    renderSummary();
    renderList();
    renderDetail();
  }

  async function importFindings(file) {
    if (!confirmDiscardUnsavedJournal('Открытие findings.json')) return;
    const priorJournalCount = state.decisionJournal ? state.decisionJournal.events.length : 0;
    const generation = ++importGeneration;
    reset();
    setResetNotice(priorJournalCount);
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
      setResetNotice(priorJournalCount);
      text('live-status', 'Открыто записей: ' + state.rows.length + '. Добавьте отчёт ссылок или выберите запись.' +
        (priorJournalCount ? ' Прежний журнал решений сброшен (' + priorJournalCount + ' записей).' : ''));
    } catch (error) {
      if (generation !== importGeneration) return;
      reset();
      setResetNotice(priorJournalCount);
      showError('findings.json не открыт. ' + error.message, 'findings');
    }
  }

  async function importReport(file) {
    clearError();
    if (!state.findings) {
      showError('Сначала откройте findings.json, затем добавьте link-check.json.', 'findings');
      return;
    }
    if (!confirmDiscardUnsavedJournal('Добавление link-check.json')) return;
    const priorJournalCount = state.decisionJournal ? state.decisionJournal.events.length : 0;
    const generation = ++importGeneration;
    const findings = state.findings;
    const findingsBytes = state.findingsBytes;
    state.report = null;
    clearDecisions();
    setResetNotice(priorJournalCount);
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
        showError('link-check.json не применён: SHA-256 фактических байтов findings.json не совпал. Прежние положительные статусы скрыты.', 'report');
        text('live-status', 'Файлы не относятся к одной паре по SHA-256. Проверьте, не смешаны ли запуски.' +
          (priorJournalCount ? ' Журнал решений сброшен (' + priorJournalCount + ' записей).' : ''));
        return;
      }
      const joined = Review.joinReport(findings, report);
      state.joined = joined;
      if (binding.status === 'matched') {
        state.reportBytes = local.bytes;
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
      text('live-status', (binding.status === 'matched'
        ? 'Привязка двух артефактов совпала. Смысл находок автоматически не подтверждён.'
        : 'Отчёт импортирован только как непроверенные утверждения; требуется ручная сверка.') +
        (priorJournalCount ? ' Прежний журнал решений сброшен (' + priorJournalCount + ' записей).' : ''));
    } catch (error) {
      if (generation !== importGeneration) return;
      state.report = null;
      state.joined = null;
      state.binding = { status: 'invalid', expected: null, actual: null };
      text('report-state', 'Отчёт не применён');
      $('report-state').className = 'file-state bad';
      renderAll();
      showError('link-check.json не применён. ' + error.message, 'report');
      setResetNotice(priorJournalCount);
    }
  }

  function clearDecisions() {
    state.reportBytes = null;
    state.decisionContext = null;
    state.decisionJournal = null;
    state.decisionBusy = false;
    state.decisionRenderedId = null;
    state.decisionDirty = false;
    $('decision-form').hidden = true;
    $('decision-note').value = '';
    $('decision-status').value = 'unresolved';
    $('decision-kind').value = '';
  }

  function passportCommandTemplate() {
    return 'python scripts/35_finalize_operator_passport.py' +
      ' --findings "<путь>/findings.json"' +
      ' --link-check "<путь>/link-check.json"' +
      ' --journal "<путь>/operator-decisions.json"' +
      ' --export-root "<путь>/выгрузка"' +
      ' --manifest "<путь>/citation-files.json"' +
      ' --module-map "<путь>/module-map.json"' +
      ' --preflight "<путь>/capture.json"' +
      ' --output-passport "<новый путь>/passport.md"' +
      ' --output-journal "<новый путь>/application-journal.md"';
  }

  function renderDecisions() {
    const resetBox = $('journal-reset-notice');
    if (resetBox) {
      resetBox.hidden = !state.decisionResetNotice;
      resetBox.textContent = state.decisionResetNotice || '';
    }
    const ready = Boolean(Decisions && state.binding.status === 'matched' && state.reportBytes);
    $('prepare-decisions').disabled = !ready || state.decisionBusy || Boolean(state.decisionContext);
    $('prepare-decisions').hidden = Boolean(state.decisionContext);
    $('decision-form').hidden = !state.decisionContext;
    if (!state.decisionContext) {
      text('decision-state', ready ? 'Связанная пара готова. Начните отдельный журнал.' : 'Требуется связанная по SHA-256 пара файлов.');
      return;
    }
    const sum = Decisions.summarize(state.decisionContext, state.decisionJournal);
    text('decision-summary', 'Текущие решения — Принято: ' + sum.accepted + ' · Отклонено: ' + sum.rejected +
      ' · Не разрешено: ' + sum.unresolved + ' · Без решения: ' + sum.undecided +
      ' (событий истории: ' + sum.events + '; покрыто находок: ' + sum.covered + ' из ' + sum.totalFindings + ').');

    const kind = $('decision-kind');
    if (state.decisionRenderedId !== state.selectedId) {
      state.decisionRenderedId = state.selectedId;
      $('decision-note').value = '';
      $('decision-status').value = 'unresolved';
      kind.value = '';
    }
    const priorChoice = kind.value;
    kind.replaceChildren();
    const placeholder = document.createElement('option');
    placeholder.value = '';
    placeholder.textContent = 'Выберите тип';
    kind.append(placeholder);
    const kinds = Decisions.allowedKinds(state.decisionContext, state.selectedId);
    for (const value of kinds) {
      const option = document.createElement('option');
      option.value = value;
      option.textContent = KIND_LABELS[value] || value;
      kind.append(option);
    }
    kind.value = kinds.includes(priorChoice) ? priorChoice : '';
    kind.disabled = state.decisionBusy || $('decision-status').value !== 'accepted';
    const accepted = $('decision-status').querySelector && $('decision-status').querySelector('[value="accepted"]');
    if (accepted) accepted.disabled = !kinds.length;
    if (!kinds.length && $('decision-status').value === 'accepted') {
      $('decision-status').value = 'unresolved';
      kind.disabled = true;
    }
    if (kinds.length) {
      text('decision-accept-hint', 'Принятие фиксирует только ваше решение после ручной проверки смысла: выберите тип и напишите комментарий. Окно не проверяет смысл BSL за вас.');
    } else {
      const reasons = Decisions.acceptanceBlockers(state.decisionContext, state.selectedId);
      text('decision-accept-hint', 'Принятие для этой записи недоступно. ' + reasons.join(' ') +
        ' Можно выбрать «Отклонить» или «Оставить неразрешённым».');
    }
    $('record-decision').disabled = state.decisionBusy || !state.selectedId || state.binding.status !== 'matched';
    $('import-decisions').disabled = state.decisionBusy || sum.events > 0;
    $('export-decisions').disabled = state.decisionBusy || !sum.complete;
    $('export-draft-decisions').disabled = state.decisionBusy || sum.complete || sum.events === 0;
    const previous = state.decisionJournal.events.filter((item) => item.id === state.selectedId).at(-1);
    text('decision-latest', previous
      ? 'Последнее решение: ' + decisionStatusRu(previous.status) + ' (' + previous.status + ') · ' + previous.note
      : 'Решений по этой записи ещё нет — находка не входит в покрытие журнала, пока вы не добавите решение.');
    text('decision-state', 'Покрытие: решения записаны для ' + sum.covered + ' из ' + sum.totalFindings +
      ' находок. Исходные статусы findings.json не изменены.');
    text('decision-disposition', 'Распределение решений журнала (это не статус паспорта): ' +
      Decisions.dispositionText(sum));
    text('decision-export-hint', sum.complete
      ? 'Журнал покрывает все ' + sum.totalFindings + ' находок и готов к скачиванию. Исходные JSON не меняются.'
      : 'Итоговая выгрузка заблокирована: журнал неполный, без решения ' + sum.undecided + ' из ' + sum.totalFindings +
        ' находок (например: ' + sum.undecidedIds.slice(0, 5).join(', ') +
        '). Повторное решение по одной и той же записи не увеличивает покрытие. Финализатор отклоняет неполный журнал с кодом 1. Непустой черновик можно скачать отдельно и импортировать позже.');
    const cmdInput = $('passport-command');
    if (cmdInput) cmdInput.value = passportCommandTemplate();
  }

  async function prepareDecisions() {
    if (!state.reportBytes || state.binding.status !== 'matched' || state.decisionBusy || state.decisionContext) return;
    const generation = importGeneration;
    const findingsBytes = state.findingsBytes;
    const reportBytes = state.reportBytes;
    state.decisionBusy = true;
    renderDecisions();
    try {
      const context = await Decisions.bind(findingsBytes, reportBytes, window.crypto && window.crypto.subtle);
      if (generation !== importGeneration) return;
      state.decisionContext = context;
      state.decisionJournal = Decisions.empty(context);
      state.decisionDirty = false;
      setResetNotice(0);
    } catch (error) {
      if (generation === importGeneration) showError('Журнал решений не открыт. ' + error.message);
    } finally {
      if (generation === importGeneration) {
        state.decisionBusy = false;
        renderDecisions();
      }
    }
  }

  function recordDecision() {
    if (!state.decisionContext || state.decisionBusy || state.binding.status !== 'matched') return;
    const status = $('decision-status').value;
    try {
      state.decisionJournal = Decisions.append(state.decisionContext, state.decisionJournal, {
        id: state.selectedId, status, accepted_kind: status === 'accepted' ? $('decision-kind').value : null,
        note: $('decision-note').value, at: new Date().toISOString()
      });
      state.decisionDirty = true;
      $('decision-note').value = '';
      $('decision-status').value = 'unresolved';
      $('decision-kind').value = '';
      clearError();
      renderList();
      renderDecisions();
    } catch (error) { showError('Решение не добавлено. ' + error.message); }
  }

  async function importDecisions(file) {
    // Never replace an already populated in-memory history.
    if (!state.decisionContext || state.decisionBusy || state.decisionJournal.events.length) return;
    const generation = importGeneration;
    const context = state.decisionContext;
    state.decisionBusy = true;
    renderDecisions();
    try {
      const local = await readLocal(file);
      if (generation !== importGeneration || context !== state.decisionContext) return;
      state.decisionJournal = Decisions.parse(context, local.text);
      state.decisionDirty = false;
      setResetNotice(0);
      clearError();
      renderList();
    } catch (error) {
      if (generation === importGeneration) showError('Журнал решений не импортирован. ' + error.message);
    } finally {
      if (generation === importGeneration) {
        state.decisionBusy = false;
        renderDecisions();
      }
    }
  }

  function exportDecisions(draft = false) {
    if (!state.decisionContext || state.decisionBusy) return;
    const sum = Decisions.summarize(state.decisionContext, state.decisionJournal);
    if (draft && (sum.complete || sum.events === 0)) return;
    if (!draft && !sum.complete) {
      showError('Журнал решений не выгружен: журнал неполный, без решения ' + sum.undecided + ' из ' +
        sum.totalFindings + ' находок (' + sum.undecidedIds.join(', ') +
        '). Добавьте решение accepted, rejected или unresolved по каждой находке.');
      renderDecisions();
      return;
    }
    try {
      const journal = Decisions.parse(state.decisionContext, JSON.stringify(state.decisionJournal));
      const blob = new Blob([JSON.stringify(journal, null, 2) + '\n'], { type: 'application/json' });
      if (blob.size > MAX_FILE_BYTES) throw new Review.ReviewInputError('Журнал превышает 5 МБ.');
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = (draft ? 'operator-decisions-draft-' : 'operator-decisions-') + window.crypto.randomUUID() + '.json';
      document.body.append(anchor);
      anchor.click();
      anchor.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      // Requesting download does not prove the browser saved it to disk.
      // Retain the discard guard for unpersisted edits until actual import.
      renderDecisions();
      text('live-status', (draft ? 'Запрошено скачивание черновика журнала' : 'Запрошено скачивание отдельного файла решений') +
        ' (покрытие ' + sum.covered + ' из ' + sum.totalFindings + '); исходные файлы не менялись. ' +
        'Проверьте сохранение файла в браузере.' +
        (draft ? ' Этот черновик предназначен для продолжения сверки; финализатор его отклонит.' : ''));
    } catch (error) { showError('Журнал решений не выгружен. ' + error.message); }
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
  $('prepare-decisions').addEventListener('click', prepareDecisions);
  $('record-decision').addEventListener('click', recordDecision);
  $('decision-status').addEventListener('change', renderDecisions);
  $('import-decisions').addEventListener('click', () => $('decisions-file').click());
  $('decisions-file').addEventListener('change', async (event) => {
    const file = event.target.files[0];
    event.target.value = '';
    if (file) await importDecisions(file);
  });
  $('export-decisions').addEventListener('click', () => exportDecisions());
  $('export-draft-decisions').addEventListener('click', () => exportDecisions(true));
  $('copy-link').addEventListener('click', copyLink);
  $('source-link').addEventListener('focus', (event) => event.target.select());
  $('error-pick-report').addEventListener('click', () => $('report-file').click());
  $('error-pick-findings').addEventListener('click', () => $('findings-file').click());
  $('passport-command').addEventListener('focus', (event) => event.target.select());
  $('copy-passport-command').addEventListener('click', async () => {
    const input = $('passport-command');
    const value = input.value;
    try {
      if (!navigator.clipboard || !navigator.clipboard.writeText) throw new Error('Clipboard API недоступен');
      await navigator.clipboard.writeText(value);
      text('live-status', 'Шаблон команды итогового паспорта скопирован. Команда не выполнялась.');
    } catch (error) {
      input.focus();
      input.select();
      text('live-status', 'Буфер недоступен: шаблон команды выделен, скопируйте его через Ctrl+C.');
    }
  });
}());
