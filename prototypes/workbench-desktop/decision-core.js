(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory(require('./review-core.js'));
  else root.WorkbenchDecisions = factory(root.WorkbenchReview);
}(typeof globalThis !== 'undefined' ? globalThis : this, function (Review) {
  'use strict';
  const SCHEMA = '1c-document-passport-operator-decisions';
  const HEAD_FIELDS = ['schema', 'schema_version', 'snapshot_id', 'findings_sha256', 'link_check_sha256', 'events'];
  const EVENT_FIELDS = ['sequence', 'previous_sequence', 'id', 'status', 'accepted_kind', 'note', 'at'];
  const contexts = new WeakMap();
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
  function allowedKinds(ctx, id) {
    const row = rowsFor(ctx).get(id);
    if (!row) return [];
    const f = row.finding;
    if (!row.link || !row.quoteVerified || !row.report || !['text', 'files', 'owner'].every((area) => row.report[area].status === 'match') ||
      !textValue(f.quote) || !textValue(f.module) || !textValue(f.register) ||
      !(f.owner === 'base' && (f.extension_name == null || f.extension_name === '') ||
        f.owner === 'extension' && textValue(f.extension_name))) return [];
    if ((f.kind === 'direct_write' || f.kind === 'direct_write_candidate') && textValue(f.procedure)) return ['direct_write'];
    if (f.kind === 'register_declaration') return ['register_declaration'];
    return [];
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

  return { bind, empty, parse, append, allowedKinds };
}));
