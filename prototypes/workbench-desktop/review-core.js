(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.WorkbenchReview = api;
}(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const FINDINGS_SCHEMA = '1c-document-passport-findings';
  const REPORT_SCHEMA = '1c-document-passport-link-check';
  const PROVENANCE = new Set(['operator-reviewed-findings', 'imported-unreviewed']);
  const SHA256 = /^[0-9a-f]{64}$/;

  class ReviewInputError extends Error {
    constructor(message) {
      super(message);
      this.name = 'ReviewInputError';
    }
  }

  function isObject(value) {
    return value !== null && typeof value === 'object' && !Array.isArray(value);
  }

  function parseJson(text, label) {
    if (typeof text !== 'string' || !text.trim()) {
      throw new ReviewInputError(label + ': файл пуст. Выберите JSON с данными.');
    }
    let value;
    try {
      value = JSON.parse(text);
    } catch (error) {
      throw new ReviewInputError(label + ': не удалось разобрать JSON. ' + error.message);
    }
    if (!isObject(value)) {
      throw new ReviewInputError(label + ': корень JSON должен быть объектом.');
    }
    return value;
  }

  function checkHeader(value, schema, label) {
    if (value.schema !== schema) {
      throw new ReviewInputError(label + ': неподдерживаемое поле schema; ожидается ' + schema + '.');
    }
    if (value.schema_version !== 1) {
      throw new ReviewInputError(label + ': неподдерживаемая версия ' + String(value.schema_version) + '; поддерживается только версия 1.');
    }
  }

  function parseFindings(text) {
    const value = parseJson(text, 'findings.json');
    checkHeader(value, FINDINGS_SCHEMA, 'findings.json');
    if (!PROVENANCE.has(value.provenance)) {
      throw new ReviewInputError('findings.json: неизвестное provenance.');
    }
    if (!isObject(value.snapshot) || typeof value.snapshot.id !== 'string' || !value.snapshot.id.trim()) {
      throw new ReviewInputError('findings.json: snapshot.id должен быть непустой строкой.');
    }
    if (!isObject(value.object) || typeof value.object.full_name !== 'string' || !value.object.full_name.trim()) {
      throw new ReviewInputError('findings.json: object.full_name должен быть непустой строкой.');
    }
    if (!Array.isArray(value.findings)) {
      throw new ReviewInputError('findings.json: findings должен быть массивом.');
    }
    const ids = new Set();
    value.findings.forEach((item) => {
      if (!isObject(item) || typeof item.id !== 'string' || !item.id.trim()) {
        throw new ReviewInputError('findings.json: каждая находка должна быть объектом с непустым id.');
      }
      if (ids.has(item.id)) {
        throw new ReviewInputError('findings.json: идентификатор находки повторяется: ' + item.id + '.');
      }
      ids.add(item.id);
    });
    return value;
  }

  function parseLinkCheck(text) {
    const value = parseJson(text, 'link-check.json');
    checkHeader(value, REPORT_SCHEMA, 'link-check.json');
    if (typeof value.snapshot_id !== 'string' || !value.snapshot_id.trim() || !PROVENANCE.has(value.provenance)) {
      throw new ReviewInputError('link-check.json: нужны snapshot_id и известное provenance.');
    }
    if (Object.prototype.hasOwnProperty.call(value, 'findings_sha256') &&
        (typeof value.findings_sha256 !== 'string' || !SHA256.test(value.findings_sha256))) {
      throw new ReviewInputError('link-check.json: findings_sha256 должен содержать 64 строчных hex-символа SHA-256.');
    }
    if (!Array.isArray(value.results)) {
      throw new ReviewInputError('link-check.json: results должен быть массивом.');
    }
    const ids = new Set();
    value.results.forEach((item) => {
      if (!isObject(item) || typeof item.id !== 'string' || !item.id.trim()) {
        throw new ReviewInputError('link-check.json: каждый результат должен быть объектом с непустым id.');
      }
      if (ids.has(item.id)) {
        throw new ReviewInputError('link-check.json: идентификатор результата повторяется: ' + item.id + '.');
      }
      ids.add(item.id);
      for (const area of ['text', 'files', 'owner']) {
        if (!isObject(item[area]) || typeof item[area].status !== 'string') {
          throw new ReviewInputError('link-check.json: у результата ' + item.id + ' отсутствует статус ' + area + '.');
        }
      }
    });
    return value;
  }

  async function findingsBinding(report, bytes, subtle) {
    const expected = report.findings_sha256;
    if (typeof expected === 'undefined') return { status: 'legacy', expected: null, actual: null };
    if (typeof expected !== 'string' || !SHA256.test(expected)) {
      throw new ReviewInputError('link-check.json: findings_sha256 должен содержать 64 строчных hex-символа SHA-256.');
    }
    if (!subtle || typeof subtle.digest !== 'function') {
      return { status: 'unavailable', expected, actual: null };
    }
    const digest = await subtle.digest('SHA-256', bytes);
    const actual = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('');
    return { status: actual === expected ? 'matched' : 'mismatch', expected, actual };
  }

  function normalizedPath(value) {
    if (typeof value !== 'string') return null;
    const text = value.trim().replace(/\\/g, '/');
    if (!text || /[\u0000-\u001f\u007f`]/.test(text) || text.startsWith('/') || /^[A-Za-z]:/.test(text)) return null;
    if (text.includes(':') || text.includes('?') || text.includes('#')) return null;
    const parts = text.split('/');
    if (parts.some((part) => !part || part === '.' || part === '..')) return null;
    return text;
  }

  function joinReport(findings, report) {
    if (report === null || typeof report === 'undefined') return null;
    if (findings.snapshot.id !== report.snapshot_id) {
      throw new ReviewInputError('link-check.json: snapshot_id не совпадает со снимком findings.json. Отчёт не применён.');
    }
    if (findings.provenance !== report.provenance) {
      throw new ReviewInputError('link-check.json: provenance не совпадает с findings.json. Отчёт не применён.');
    }
    const expected = new Set(findings.findings.map((item) => item.id));
    const actual = new Set(report.results.map((item) => item.id));
    if (expected.size !== actual.size || [...expected].some((id) => !actual.has(id))) {
      throw new ReviewInputError('link-check.json: набор id не совпадает с findings.json; есть отсутствующие, лишние или неизвестные записи. Отчёт не применён.');
    }
    const findingById = new Map(findings.findings.map((item) => [item.id, item]));
    const joined = new Map();
    report.results.forEach((result) => {
      const finding = findingById.get(result.id);
      const findingPath = normalizedPath(finding.path);
      const resultPath = normalizedPath(result.path);
      const bothPathsAbsent = (finding.path === null || typeof finding.path === 'undefined') && result.path === null;
      if (!bothPathsAbsent && (findingPath === null || resultPath === null || findingPath !== resultPath)) {
        throw new ReviewInputError('link-check.json: path результата ' + result.id + ' не совпадает с безопасным путём находки. Отчёт не применён.');
      }
      joined.set(result.id, result);
    });
    return joined;
  }

  function validRange(item) {
    return Number.isInteger(item.line_start) && Number.isInteger(item.line_end) && item.line_start >= 1 && item.line_end >= item.line_start;
  }

  function sourceLink(snapshot, item) {
    const path = normalizedPath(item.path);
    const snapshotId = snapshot && typeof snapshot.id === 'string' ? snapshot.id.trim() : '';
    if (!path || !validRange(item) || !snapshotId || /[\\/?#\u0000-\u001f\u007f]/.test(snapshotId)) return null;
    return 'source://' + snapshotId + '/' + path + '#L' + item.line_start + '-L' + item.line_end;
  }

  function viewModel(findings, joined, binding) {
    const bindingStatus = binding && binding.status ? binding.status : 'legacy';
    const reportAllowed = bindingStatus !== 'mismatch' && bindingStatus !== 'invalid';
    const contentBindingVerified = bindingStatus === 'matched';
    return findings.findings.map((finding) => {
      const report = joined && reportAllowed ? joined.get(finding.id) : null;
      const quoteMatched = Boolean(report && report.text.status === 'match');
      const quoteVerified = contentBindingVerified && quoteMatched;
      const operatorReviewed = finding.status === 'confirmed' && findings.provenance === 'operator-reviewed-findings';
      const ownerAmbiguous = Boolean(report && report.owner.status === 'ambiguous');
      const allLinksMatch = Boolean(report && ['text', 'files', 'owner'].every((area) => report[area].status === 'match'));
      const needsReview = !quoteVerified || !operatorReviewed || !allLinksMatch;
      const attention = [];
      if (!report) attention.push('Отчёт проверки ссылок не применён: цитата, файл и владелец не проверены.');
      if (bindingStatus === 'mismatch') attention.push('SHA-256 фактических байтов findings.json не совпал с отчётом; положительные статусы отчёта скрыты.');
      if (bindingStatus === 'unavailable') attention.push('Локальная реализация SHA-256 недоступна: привязка содержимого не проверена и совпадение не засчитано.');
      if (report && bindingStatus === 'legacy') attention.push('Формат отчёта версии 1 не содержит SHA-256 исходных байтов findings.json: совпадение id/path не подтверждает текущее содержимое находок.');
      if (!operatorReviewed) attention.push('Оператор вывод не подтвердил; статус исходной находки: ' + String(finding.status || 'не указан') + '.');
      if (report) {
        for (const area of ['text', 'owner', 'files']) {
          if (report[area].status !== 'match') {
            attention.push((typeof report[area].message === 'string' ? report[area].message : 'Требуется сверка: ' + area + '.'));
          }
        }
      }
      return {
        id: finding.id,
        finding,
        report,
        path: normalizedPath(finding.path) || (typeof finding.path === 'string' ? finding.path : 'Путь не указан'),
        quoteMatched,
        quoteVerified,
        operatorReviewed,
        ownerAmbiguous,
        needsReview,
        attention,
        link: sourceLink(findings.snapshot, finding)
      };
    });
  }

  // Review boundaries are statements of findings.json only. Nothing here may be
  // presented as confirmed by link-check.json, and an empty or absent list is
  // never evidence of completeness.
  const LIMIT_TEXT_MAX = 4000;

  function limitText(value) {
    if (typeof value !== 'string') return null;
    const text = value.trim();
    return text ? text.slice(0, LIMIT_TEXT_MAX) : null;
  }

  function limitEntry(raw, kind) {
    if (!isObject(raw)) return null;
    const path = typeof raw.path === 'string' ? raw.path : null;
    if (kind === 'source_gaps') {
      return { kind, what: limitText(raw.what), note: limitText(raw.note), path };
    }
    return { kind, module: limitText(raw.module), path, note: limitText(raw.note) };
  }

  function limitsModel(findings, binding) {
    const bindingStatus = binding && typeof binding.status === 'string' ? binding.status : 'no-report';
    const source = isObject(findings) ? findings : null;
    const declared = Boolean(source) && Object.prototype.hasOwnProperty.call(source, 'limits');
    const limits = declared && isObject(source.limits) ? source.limits : null;
    const sourceGaps = [];
    const closedModules = [];
    let unusable = 0;
    let malformed = false;
    if (limits) {
      for (const [key, target] of [['source_gaps', sourceGaps], ['closed_modules', closedModules]]) {
        if (!Object.prototype.hasOwnProperty.call(limits, key)) continue;
        const raw = limits[key];
        if (!Array.isArray(raw)) { malformed = true; unusable += 1; continue; }
        for (const item of raw) {
          const entry = limitEntry(item, key);
          if (entry) target.push(entry);
          else unusable += 1;
        }
      }
    } else if (declared) {
      malformed = true;
    }
    const total = sourceGaps.length + closedModules.length;
    let state = 'absent';
    if (declared && !limits) state = 'unreadable';
    else if (limits && total > 0) state = 'listed';
    else if (limits) state = 'empty';
    return {
      state,
      declared,
      present: Boolean(limits),
      malformed,
      sourceGaps,
      closedModules,
      counts: { sourceGaps: sourceGaps.length, closedModules: closedModules.length, total },
      unusable,
      bindingStatus,
      reportBound: bindingStatus === 'matched'
    };
  }

  // Only exact path/name equality: no fuzzy matching, no guessing of intent.
  function limitWarnings(model, finding) {
    if (!model || model.state !== 'listed' || !isObject(finding)) return [];
    const findingPath = normalizedPath(finding.path);
    const register = typeof finding.register === 'string' ? finding.register.trim() : '';
    const moduleName = typeof finding.module === 'string' ? finding.module.trim() : '';
    const warnings = [];
    for (const gap of model.sourceGaps) {
      const gapPath = normalizedPath(gap.path);
      const what = gap.what ? gap.what.trim() : '';
      const whatPath = what ? normalizedPath(what) : null;
      const byPath = Boolean(gapPath && findingPath && gapPath === findingPath) ||
        Boolean(whatPath && findingPath && whatPath === findingPath);
      const byName = Boolean(what) && [register, moduleName].some((value) => value && what === value);
      if (byPath || byName) warnings.push({ kind: 'source_gap', what: gap.what, note: gap.note, path: gap.path });
    }
    for (const closed of model.closedModules) {
      const closedPath = normalizedPath(closed.path);
      if (closedPath && findingPath && closedPath === findingPath) {
        warnings.push({ kind: 'closed_module', module: closed.module, path: closed.path, note: closed.note });
      }
    }
    return warnings;
  }

  function summary(rows) {
    return {
      quoteMatched: rows.filter((row) => row.quoteMatched).length,
      operatorReviewed: rows.filter((row) => row.operatorReviewed).length,
      needsReview: rows.filter((row) => row.needsReview).length
    };
  }

  return {
    ReviewInputError,
    parseFindings,
    parseLinkCheck,
    findingsBinding,
    joinReport,
    normalizedPath,
    sourceLink,
    viewModel,
    limitsModel,
    limitWarnings,
    summary
  };
}));
