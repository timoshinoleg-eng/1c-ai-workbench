(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory(require('./review-core.js'));
  else root.WorkbenchDecisions = factory(root.WorkbenchReview);
}(typeof globalThis !== 'undefined' ? globalThis : this, function (Review) {
  'use strict';
  const SCHEMA = '1c-document-passport-operator-decisions';
  const HEAD_FIELDS = ['schema', 'schema_version', 'snapshot_id', 'findings_sha256', 'link_check_sha256', 'events'];
  const EVENT_FIELDS = ['sequence', 'previous_sequence', 'id', 'status', 'accepted_kind', 'note', 'at'];
  const contexts = new WeakMap();
  const qualifiedContexts = new WeakSet();
  const statuses = new Set(['accepted', 'rejected', 'unresolved']);
  const UTC = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?Z$/;

  const fail = (message) => { throw new Review.ReviewInputError(message); };
  const textValue = (value) => typeof value === 'string' && value.trim().length > 0;
  const object = (value) => value && typeof value === 'object' && !Array.isArray(value);
  const exactFields = (value, fields) => object(value) && Object.keys(value).length === fields.length &&
    fields.every((field) => Object.prototype.hasOwnProperty.call(value, field));

  function validUtc(value) {
    if (typeof value !== 'string') return false;
    const match = UTC.exec(value);
    if (!match) return false;
    const [year, month, day, hour, minute, second] = match.slice(1, 7).map(Number);
    if (year < 1) return false;
    const date = new Date(0);
    date.setUTCFullYear(year, month - 1, day);
    date.setUTCHours(hour, minute, second, 0);
    return date.getUTCFullYear() === year && date.getUTCMonth() === month - 1 &&
      date.getUTCDate() === day && date.getUTCHours() === hour &&
      date.getUTCMinutes() === minute && date.getUTCSeconds() === second;
  }

  async function digest(subtle, bytes) {
    if (!subtle || typeof subtle.digest !== 'function') fail('SHA-256 недоступен; решения не привязаны.');
    const result = await subtle.digest('SHA-256', bytes);
    return Array.from(new Uint8Array(result), (byte) => byte.toString(16).padStart(2, '0')).join('');
  }

  async function bind(findingsBytes, reportBytes, subtle) {
    // Own copies: caller mutations after a pending digest cannot change the verified pair.
    const findingsRaw = new Uint8Array(findingsBytes).slice();
    const reportRaw = new Uint8Array(reportBytes).slice();
    const decode = (bytes) => new TextDecoder('utf-8', { fatal: true }).decode(bytes);
    const findings = Review.parseFindings(decode(findingsRaw));
    const report = Review.parseLinkCheck(decode(reportRaw));
    const binding = await Review.findingsBinding(report, findingsRaw, subtle);
    if (binding.status !== 'matched') fail('SHA-256 привязка findings и link-check не подтверждена.');
    const joined = Review.joinReport(findings, report);
    const ctx = Object.freeze({
      snapshot_id: findings.snapshot.id,
      findings_sha256: binding.actual,
      link_check_sha256: await digest(subtle, reportRaw)
    });
    if (['preflight_sha256', 'snapshot_manifest_sha256', 'manifest_sha256', 'module_map_sha256'].every(
      (key) => typeof report.evidence_binding?.[key] === 'string' && /^[0-9a-f]{64}$/.test(report.evidence_binding[key]))) {
      qualifiedContexts.add(ctx);
    }
    contexts.set(ctx, new Map(Review.viewModel(findings, joined, binding).map((row) => [row.id, row])));
    return ctx;
  }

  function rowsFor(ctx) {
    const rows = contexts.get(ctx);
    if (!rows) fail('Нет проверенной пары файлов.');
    return rows;
  }

  // An imported report remains an assertion, not proof of BSL semantics. We allow an
  // explicit human decision only for already evidenced kinds the renderer understands.
  function evaluate(ctx, id) {
    const row = rowsFor(ctx).get(id);
    if (!row) return { kinds: [], blockers: ['Запись не найдена в проверенной паре файлов.'] };
    const f = row.finding;
    const blockers = [];
    if (!row.report) blockers.push('Отчёт проверки ссылок не применён или не связан с findings.json.');
    else {
      if (!row.quoteVerified || row.report.text.status !== 'match') {
        blockers.push('Цитата не подтверждена связанным отчётом (text=' + row.report.text.status + ').');
      }
      if (row.report.files.status !== 'match') {
        blockers.push('Файл цитаты не подтверждён связанным отчётом (files=' + row.report.files.status + ').');
      }
      if (row.report.owner.status !== 'match') {
        blockers.push(row.report.owner.status === 'ambiguous'
          ? 'Владелец неоднозначен (owner=ambiguous): принятие заблокировано до однозначного среза.'
          : 'Владелец не подтверждён связанным отчётом (owner=' + row.report.owner.status + ').');
      }
    }
    if (!row.link) blockers.push('Нет безопасной ссылки source:// (проверьте путь и диапазон строк).');
    if (!textValue(f.quote)) blockers.push('В findings.json отсутствует цитата.');
    if (!textValue(f.module)) blockers.push('Не указан модуль (module).');
    if (!textValue(f.register)) blockers.push('Не указан регистр (register).');
    if (!(f.owner === 'base' && (f.extension_name == null || f.extension_name === '') ||
        f.owner === 'extension' && textValue(f.extension_name))) {
      blockers.push('Некорректная комбинация полей владельца (owner / extension_name).');
    }

    let kinds = [];
    if ((f.kind === 'direct_write' || f.kind === 'direct_write_candidate')) {
      if (textValue(f.procedure)) kinds = ['direct_write'];
      else blockers.push('Для принятия как direct_write не указана процедура (procedure).');
    } else if (f.kind === 'register_declaration') {
      if (qualifiedContexts.has(ctx) && f.procedure == null && f.evidence_kind === 'designer_register_declaration_v1' &&
          f.module === 'ObjectMetadata' && typeof f.path === 'string' && f.path.endsWith('.xml')) {
        kinds = ['register_declaration'];
      } else blockers.push('Для принятия объявления регистра нужно квалифицированное XML-доказательство из среза.');
    } else {
      blockers.push('Вид записи «' + String(f.kind || 'не указан') + '» требует нового контракта доказательств: сейчас такие записи можно только отклонить или оставить неразрешёнными.');
    }
    const unique = Array.from(new Set(blockers));
    return unique.length ? { kinds: [], blockers: unique } : { kinds, blockers: [] };
  }

  function allowedKinds(ctx, id) {
    return evaluate(ctx, id).kinds.slice();
  }

  function acceptanceBlockers(ctx, id) {
    return evaluate(ctx, id).blockers.slice();
  }

  function summarize(ctx, journal) {
    const checked = validate(ctx, journal);
    const ids = [...rowsFor(ctx).keys()];
    const latest = new Map();
    for (const event of checked.events) latest.set(event.id, event);
    let accepted = 0, rejected = 0, unresolved = 0;
    for (const event of latest.values()) {
      if (event.status === 'accepted') accepted += 1;
      else if (event.status === 'rejected') rejected += 1;
      else unresolved += 1;
    }
    const undecidedIds = ids.filter((id) => !latest.has(id));
    return {
      totalFindings: ids.length,
      events: checked.events.length,
      covered: ids.length - undecidedIds.length,
      undecided: undecidedIds.length,
      accepted,
      rejected,
      unresolved,
      complete: undecidedIds.length === 0,
      undecidedIds
    };
  }

  function dispositionText(summary) {
    if (!summary.complete) {
      return 'Журнал неполный: без решения ' + summary.undecided + ' из ' + summary.totalFindings +
        ' находок — итоговый паспорт по такому журналу не соберётся (финализатор отклоняет неполный набор ID).';
    }
    if (summary.accepted === 0) {
      const review = summary.unresolved ? 'экспертная сверка не завершена'
        : (summary.rejected ? 'все находки отклонены экспертом' : 'нет находок для экспертной сверки');
      return 'Подтверждённых находок нет; ' + review + '; не разрешено: ' + summary.unresolved;
    }
    return 'Принято экспертом: ' + summary.accepted + ' (это решения журнала, не статус паспорта: итог зависит от локальной повторной проверки в CLI); отклонено: ' +
      summary.rejected + '; не разрешено: ' + summary.unresolved;
  }

  function empty(ctx) {
    rowsFor(ctx);
    return { schema: SCHEMA, schema_version: 1, ...ctx, events: [] };
  }

  function validateEvent(ctx, event, sequence, previous) {
    if (!exactFields(event, EVENT_FIELDS) || event.sequence !== sequence || event.previous_sequence !== previous) fail('Нарушена последовательность истории решений.');
    if (!rowsFor(ctx).has(event.id) || !statuses.has(event.status) || !textValue(event.note) || event.note.length > 4096) fail('Некорректный id, решение или комментарий.');
    if (!validUtc(event.at)) fail('Время решения должно быть ISO UTC.');
    if (event.status === 'accepted') {
      if (!allowedKinds(ctx, event.id).includes(event.accepted_kind)) fail('Недостаточно связанных доказательств или тип утверждения не поддержан.');
    } else if (event.accepted_kind !== null) fail('Принятый тип допустим только для accepted.');
    return { sequence: event.sequence, previous_sequence: event.previous_sequence, id: event.id, status: event.status,
      accepted_kind: event.accepted_kind, note: event.note, at: event.at };
  }

  function validate(ctx, journal) {
    rowsFor(ctx);
    if (!exactFields(journal, HEAD_FIELDS) || journal.schema !== SCHEMA || journal.schema_version !== 1 ||
      journal.snapshot_id !== ctx.snapshot_id || journal.findings_sha256 !== ctx.findings_sha256 ||
      journal.link_check_sha256 !== ctx.link_check_sha256) fail('Файл решений не связан с текущей парой артефактов по SHA-256.');
    if (!Array.isArray(journal.events) || journal.events.length > 10000) fail('Некорректная история решений.');
    const last = new Map();
    const events = journal.events.map((event, index) => {
      const checked = validateEvent(ctx, event, index + 1, last.get(event && event.id) ?? null);
      last.set(checked.id, checked.sequence);
      return checked;
    });
    return { ...empty(ctx), events };
  }

  function parse(ctx, value) {
    let data;
    try { data = JSON.parse(value); } catch (error) { fail('Некорректный JSON решений.'); }
    return validate(ctx, data);
  }

  function append(ctx, journal, event) {
    const current = validate(ctx, journal);
    if (current.events.length >= 10000) fail('Достигнут предел записей истории.');
    const previous = current.events.filter((item) => item.id === event.id).at(-1);
    const checked = validateEvent(ctx, { ...event, sequence: current.events.length + 1, previous_sequence: previous?.sequence ?? null },
      current.events.length + 1, previous?.sequence ?? null);
    return { ...current, events: [...current.events, checked] };
  }

  return { bind, empty, parse, append, allowedKinds, acceptanceBlockers, summarize, dispositionText };
}));
