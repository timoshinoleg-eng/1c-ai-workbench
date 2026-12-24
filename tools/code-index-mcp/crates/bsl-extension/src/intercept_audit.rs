// Автономная read-only сверка перехватов методов в расширениях 1С.
// Парсинг и определение владельца переиспользуют существующие компоненты;
// этот модуль не создаёт индекс, не пишет в исходники и не обращается к сети.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::{Path, PathBuf};

use anyhow::{anyhow, Context, Result};
use clap::Parser;
use code_index_core::parser::bsl::BslParser;
use code_index_core::parser::types::{sha256_hex, ParsedFunction};
use serde::Serialize;
use walkdir::WalkDir;

use crate::terms::object_from_module_path;

#[derive(Debug, Clone)]
pub struct ExtensionInput {
    pub name: String,
    pub root: PathBuf,
}

#[derive(Debug, Clone)]
pub struct AuditOptions {
    pub base: PathBuf,
    pub extensions: Vec<ExtensionInput>,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct Parameter {
    pub name: String,
    pub by_value: bool,
    pub default_value: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct SignatureDifference {
    pub kind: String,
    pub position: Option<usize>,
    pub base: String,
    pub extension: String,
}

/// Различие модификатора `Экспорт` — отдельная диагностика, не часть
/// сигнатуры параметров и не основание для статуса `signature_mismatch`.
#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct ExportDifference {
    pub base: bool,
    pub extension: bool,
}

#[derive(Debug, Clone, Serialize)]
pub struct MethodEvidence {
    pub name: String,
    pub kind: String,
    pub path: String,
    pub line_start: usize,
    pub line_end: usize,
    // The method range is not a citation of the declaration. These
    // separate coordinates cover the complete physical lines quoted below.
    pub quote_line_start: usize,
    pub quote_line_end: usize,
    pub signature: String,
    pub quote: String,
    pub parameters: Vec<Parameter>,
    pub compilation_scope: Option<String>,
    pub export: bool,
}

#[derive(Debug, Clone, Serialize)]
pub struct SourceComparison {
    pub changed: bool,
    pub base_sha256: String,
    pub extension_sha256: String,
    pub diff: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct InterceptRecord {
    pub extension: String,
    pub owner: String,
    pub module: String,
    pub target: String,
    pub annotation: String,
    pub annotation_line: usize,
    pub status: String,
    pub reasons: Vec<String>,
    pub extension_method: MethodEvidence,
    pub base_method: Option<MethodEvidence>,
    pub signature_differences: Vec<SignatureDifference>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub export_difference: Option<ExportDifference>,
    pub source_comparison: Option<SourceComparison>,
}

#[derive(Debug, Clone, Serialize)]
pub struct AuditWarning {
    pub kind: String,
    pub owner: String,
    pub module: String,
    pub target: String,
    pub extensions: Vec<String>,
    pub message: String,
}

#[derive(Debug, Clone, Default, Serialize)]
pub struct AuditSummary {
    pub intercepts: usize,
    pub compatible: usize,
    pub signature_mismatch: usize,
    pub review_required: usize,
    pub warnings: usize,
}

#[derive(Debug, Clone, Serialize)]
pub struct ScanIssue {
    pub kind: String,
    pub path: String,
    pub message: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct ScanCoverage {
    pub scope: String,
    pub bsl_files: usize,
    pub parsed_bsl: usize,
    pub issues: Vec<ScanIssue>,
}

impl ScanCoverage {
    fn new(scope: String) -> Self {
        Self {
            scope,
            bsl_files: 0,
            parsed_bsl: 0,
            issues: Vec::new(),
        }
    }

    fn complete(&self) -> bool {
        self.issues.is_empty() && self.bsl_files > 0 && self.bsl_files == self.parsed_bsl
    }

    fn issue(&mut self, kind: &str, path: &str, message: &str) {
        self.issues.push(ScanIssue {
            kind: kind.to_string(),
            path: path.to_string(),
            message: message.to_string(),
        });
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct AuditReport {
    pub schema_version: String,
    pub complete: bool,
    pub coverage: Vec<ScanCoverage>,
    pub intercepts: Vec<InterceptRecord>,
    pub warnings: Vec<AuditWarning>,
    pub summary: AuditSummary,
}

#[derive(Debug, Clone, Hash, PartialEq, Eq, PartialOrd, Ord)]
struct ModuleKey {
    owner: String,
    module: String,
}

#[derive(Debug, Clone)]
struct SourceMethod {
    evidence: MethodEvidence,
    body: String,
}

pub fn parse_parameter_source(source: &str) -> Result<Vec<Parameter>> {
    let open = source
        .find('(')
        .ok_or_else(|| anyhow!("В сигнатуре нет открывающей скобки: {source}"))?;
    let close = matching_parenthesis(source, open)
        .ok_or_else(|| anyhow!("В сигнатуре нет парной закрывающей скобки: {source}"))?;
    let inside = &source[open + 1..close];
    if inside.trim().is_empty() {
        return Ok(Vec::new());
    }

    split_top_level(inside, ',')
        .into_iter()
        .filter(|part| !part.trim().is_empty())
        .map(|part| {
            let equal = find_top_level_equal(part);
            let (declaration, default_value) = match equal {
                Some(position) => (
                    part[..position].trim(),
                    Some(part[position + 1..].trim().to_string()),
                ),
                None => (part.trim(), None),
            };
            let mut words = declaration.splitn(2, char::is_whitespace);
            let first = words.next().unwrap_or_default();
            let (by_value, name) = if (first.to_lowercase() == "знач"
                || first.eq_ignore_ascii_case("Val"))
                && words.clone().next().is_some()
            {
                (true, words.next().unwrap_or_default().trim())
            } else {
                (false, declaration)
            };
            if name.is_empty() {
                return Err(anyhow!("Пустое имя параметра в сигнатуре: {source}"));
            }
            Ok(Parameter {
                name: name.to_string(),
                by_value,
                default_value,
            })
        })
        .collect()
}

pub fn compare_parameters(base: &[Parameter], extension: &[Parameter]) -> Vec<SignatureDifference> {
    let mut differences = Vec::new();
    if base.len() != extension.len() {
        differences.push(SignatureDifference {
            kind: "parameter_count".to_string(),
            position: None,
            base: base.len().to_string(),
            extension: extension.len().to_string(),
        });
    }

    for (index, (base_parameter, extension_parameter)) in base.iter().zip(extension).enumerate() {
        let position = Some(index + 1);
        let same_name =
            base_parameter.name.to_lowercase() == extension_parameter.name.to_lowercase();
        if !same_name {
            differences.push(SignatureDifference {
                kind: "parameter_order".to_string(),
                position,
                base: base_parameter.name.clone(),
                extension: extension_parameter.name.clone(),
            });
        }
        if base_parameter.by_value != extension_parameter.by_value {
            differences.push(SignatureDifference {
                kind: "parameter_by_value".to_string(),
                position,
                base: by_value_text(base_parameter.by_value).to_string(),
                extension: by_value_text(extension_parameter.by_value).to_string(),
            });
        }
        // Defaults are evidence, not code we can safely normalize. In
        // particular, whitespace inside a quoted literal is meaningful.
        if same_name && base_parameter.default_value != extension_parameter.default_value {
            differences.push(SignatureDifference {
                kind: "parameter_default".to_string(),
                position,
                base: base_parameter.default_value.clone().unwrap_or_default(),
                extension: extension_parameter
                    .default_value
                    .clone()
                    .unwrap_or_default(),
            });
        }
    }
    differences
}

fn by_value_text(by_value: bool) -> &'static str {
    if by_value {
        "Знач"
    } else {
        "по ссылке"
    }
}

fn export_text(export: bool) -> &'static str {
    if export {
        "Экспорт"
    } else {
        "без Экспорт"
    }
}

fn matching_parenthesis(source: &str, open: usize) -> Option<usize> {
    let mut depth = 0usize;
    let mut in_string = false;
    let mut chars = source.char_indices().skip_while(|(index, _)| *index < open);
    while let Some((index, character)) = chars.next() {
        if character == '"' {
            if in_string {
                let next = chars.clone().next();
                if next.is_some_and(|(_, next_character)| next_character == '"') {
                    chars.next();
                    continue;
                }
                in_string = false;
            } else {
                in_string = true;
            }
            continue;
        }
        if in_string {
            continue;
        }
        match character {
            '(' => depth += 1,
            ')' => {
                depth = depth.checked_sub(1)?;
                if depth == 0 {
                    return Some(index);
                }
            }
            _ => {}
        }
    }
    None
}

fn split_top_level(source: &str, separator: char) -> Vec<&str> {
    let mut parts = Vec::new();
    let mut start = 0usize;
    let mut depth = 0usize;
    let mut in_string = false;
    let mut chars = source.char_indices().peekable();
    while let Some((index, character)) = chars.next() {
        if character == '"' {
            if in_string && chars.peek().is_some_and(|(_, next)| *next == '"') {
                chars.next();
            } else {
                in_string = !in_string;
            }
            continue;
        }
        if in_string {
            continue;
        }
        match character {
            '(' => depth += 1,
            ')' => depth = depth.saturating_sub(1),
            value if value == separator && depth == 0 => {
                parts.push(&source[start..index]);
                start = index + value.len_utf8();
            }
            _ => {}
        }
    }
    parts.push(&source[start..]);
    parts
}

fn find_top_level_equal(source: &str) -> Option<usize> {
    let mut depth = 0usize;
    let mut in_string = false;
    let mut chars = source.char_indices().peekable();
    while let Some((index, character)) = chars.next() {
        if character == '"' {
            if in_string && chars.peek().is_some_and(|(_, next)| *next == '"') {
                chars.next();
            } else {
                in_string = !in_string;
            }
            continue;
        }
        if in_string {
            continue;
        }
        match character {
            '(' => depth += 1,
            ')' => depth = depth.saturating_sub(1),
            '=' if depth == 0 => return Some(index),
            _ => {}
        }
    }
    None
}

pub fn audit(options: &AuditOptions) -> Result<AuditReport> {
    if !options.base.is_dir() {
        return Err(anyhow!(
            "Каталог базовой конфигурации не найден: {}",
            options.base.display()
        ));
    }
    if options.extensions.is_empty() {
        return Err(anyhow!("Укажите хотя бы один --extension ИМЯ=КОРЕНЬ"));
    }
    let mut names = HashSet::new();
    for extension in &options.extensions {
        if !extension.root.is_dir() {
            return Err(anyhow!(
                "Каталог расширения не найден: {}",
                extension.root.display()
            ));
        }
        if !names.insert(extension.name.to_lowercase()) {
            return Err(anyhow!("Имя расширения повторяется: {}", extension.name));
        }
    }

    let mut base_modules: HashMap<ModuleKey, Vec<SourceMethod>> = HashMap::new();
    let mut base_incomplete = HashSet::new();
    let mut base_coverage = ScanCoverage::new("base".to_string());
    for path in bsl_files(&options.base, &mut base_coverage) {
        let relative = relative_path(&options.base, &path)?;
        let Some(key) = module_key(&relative) else {
            base_coverage.issue("owner_unknown", &relative, "Владелец модуля не распознан.");
            continue;
        };
        let loaded = parse_module(&path, &relative, &mut base_coverage);
        let Some((source, parsed)) = loaded else {
            base_incomplete.insert(key);
            continue;
        };
        let methods = parsed
            .functions
            .iter()
            .map(|function| source_method(function, &relative, &source))
            .collect::<Result<Vec<_>>>();
        match methods {
            Ok(methods) => {
                base_coverage.parsed_bsl += 1;
                base_modules.entry(key).or_default().extend(methods);
            }
            Err(_) => {
                base_incomplete.insert(key);
                base_coverage.issue("evidence_unavailable", &relative, "Не удалось извлечь точное объявление метода.");
            }
        }
    }
    let base_complete = base_coverage.complete();
    let mut coverage = vec![base_coverage];

    let mut intercepts = Vec::new();
    for extension in &options.extensions {
        let mut scan = ScanCoverage::new(format!("extension:{}", extension.name));
        for path in bsl_files(&extension.root, &mut scan) {
            let relative = relative_path(&extension.root, &path)?;
            let Some((source, parsed)) = parse_module(&path, &relative, &mut scan) else {
                continue;
            };
            let key = module_key(&relative);
            if key.is_none() {
                scan.issue("owner_unknown", &relative, "Владелец модуля не распознан.");
            }
            let records = parsed
                .functions
                .iter()
                .filter(|function| function.override_type.is_some())
                .map(|function| {
                    audit_intercept(
                        extension,
                        &relative,
                        &source,
                        function,
                        key.as_ref(),
                        &base_modules,
                        &base_incomplete,
                        base_complete,
                    )
                })
                .collect::<Result<Vec<_>>>();
            match records {
                Ok(records) => {
                    scan.parsed_bsl += 1;
                    if records.iter().any(|record| record.annotation_line == 0) {
                        scan.issue("annotation_unverified", &relative, "Не удалось подтвердить единственную аннотацию перехвата точной строкой.");
                    }
                    intercepts.extend(records);
                }
                Err(_) => {
                    scan.issue("evidence_unavailable", &relative, "Не удалось извлечь точное объявление или аннотацию метода.");
                }
            }
        }
        coverage.push(scan);
    }

    intercepts.sort_by(|left, right| {
        (
            &left.extension,
            &left.target,
            &left.extension_method.path,
            left.annotation_line,
        )
            .cmp(&(
                &right.extension,
                &right.target,
                &right.extension_method.path,
                right.annotation_line,
            ))
    });
    let warnings = multiple_intercept_warnings(&intercepts);
    let mut summary = AuditSummary {
        intercepts: intercepts.len(),
        warnings: warnings.len(),
        ..AuditSummary::default()
    };
    for intercept in &intercepts {
        match intercept.status.as_str() {
            "compatible" => summary.compatible += 1,
            "signature_mismatch" => summary.signature_mismatch += 1,
            _ => summary.review_required += 1,
        }
    }
    Ok(AuditReport {
        schema_version: "extension-intercept-audit/v1".to_string(),
        complete: coverage.iter().all(ScanCoverage::complete),
        coverage,
        intercepts,
        warnings,
        summary,
    })
}

#[allow(clippy::too_many_arguments)]
fn audit_intercept(
    extension: &ExtensionInput,
    relative: &str,
    source: &str,
    function: &ParsedFunction,
    key: Option<&ModuleKey>,
    base_modules: &HashMap<ModuleKey, Vec<SourceMethod>>,
    base_incomplete: &HashSet<ModuleKey>,
    base_complete: bool,
) -> Result<InterceptRecord> {
    let extension_method = method_evidence(function, relative, source)?;
    let target = function
        .override_target
        .clone()
        .unwrap_or_else(|| "<unknown>".to_string());
    let (annotation, annotation_line) = annotation_evidence(source, function, &target);
    let owner = object_from_module_path(relative)
        .map(|(meta_type, object_name)| format!("{meta_type}.{object_name}"))
        .unwrap_or_else(|| "<unknown>".to_string());
    let module = module_suffix(relative).unwrap_or_else(|| "<unknown>".to_string());
    let mut reasons = Vec::new();
    let mut signature_differences = Vec::new();
    let mut export_difference = None;
    let mut source_comparison = None;
    if annotation_line == 0 {
        reasons.push("annotation_unverified: точная аннотация не доказана исходником".to_string());
    }

    let base_method = match key {
        None => {
            reasons.push(
                "owner_not_resolved: владелец модуля не определён по относительному пути"
                    .to_string(),
            );
            None
        }
        Some(key) if base_incomplete.contains(key) => {
            reasons.push("base_module_incomplete: модуль базы не разобран полностью".to_string());
            None
        }
        Some(key) => match base_modules.get(key) {
            None => {
                reasons.push(if base_complete {
                    "base_module_not_found: соответствующий модуль базы не найден".to_string()
                } else {
                    "base_scan_incomplete: наличие модуля базы не доказано неполным обходом".to_string()
                });
                None
            }
            Some(methods) => {
                let candidates = methods
                    .iter()
                    .filter(|method| method.evidence.name.to_lowercase() == target.to_lowercase())
                    .collect::<Vec<_>>();
                match candidates.as_slice() {
                    [] => {
                        reasons.push(
                            "base_target_not_found: целевой метод в модуле базы не найден"
                                .to_string(),
                        );
                        None
                    }
                    [method] => Some((*method).clone()),
                    _ => {
                        reasons.push(
                            "base_target_ambiguous: в модуле базы несколько одноимённых целей"
                                .to_string(),
                        );
                        None
                    }
                }
            }
        },
    };

    if let Some(base) = &base_method {
        if base.evidence.kind != extension_method.kind {
            signature_differences.push(SignatureDifference {
                kind: "method_kind".to_string(),
                position: None,
                base: base.evidence.kind.clone(),
                extension: extension_method.kind.clone(),
            });
        }
        signature_differences.extend(compare_parameters(
            &base.evidence.parameters,
            &extension_method.parameters,
        ));
        match (
            &base.evidence.compilation_scope,
            &extension_method.compilation_scope,
        ) {
            (Some(base_scope), Some(ext_scope)) if base_scope != ext_scope => {
                signature_differences.push(SignatureDifference {
                    kind: "compilation_scope".to_string(),
                    position: None,
                    base: base_scope.clone(),
                    extension: ext_scope.clone(),
                });
            }
            (Some(_), None) | (None, Some(_)) => {
                reasons.push(
                    "compilation_scope_unverified: область компиляции указана только с одной стороны; XML-флаги модуля не проверяются"
                        .to_string(),
                );
            }
            _ => {}
        }
        if base.evidence.export != extension_method.export {
            export_difference = Some(ExportDifference {
                base: base.evidence.export,
                extension: extension_method.export,
            });
        }
        if function.override_type.as_deref() == Some("Вместо") {
            let body = comparison_body(function)?;
            source_comparison = Some(compare_sources(base, &extension_method, &body));
        }
        if function.override_type.as_deref() == Some("ИзменениеИКонтроль") {
            // Тело обязано повторять базу вне #Вставка/#Удаление: реконструкция
            // (вставки убрать, удаления оставить) сравнивается с телом базы.
            let body = comparison_body(function)?;
            match reconstruct_base_body(&body) {
                Ok(reconstructed) => {
                    let comparison = compare_sources(
                        base,
                        &extension_method,
                        &normalize_body(&reconstructed),
                    );
                    // compare_sources сравнивает с ненормализованным телом базы;
                    // changed пересчитываем по нормализованным телам.
                    let changed = normalize_body(&base.body) != normalize_body(&reconstructed);
                    source_comparison = Some(SourceComparison { changed, ..comparison });
                    if changed {
                        reasons.push(
                            "change_and_validate_body_mismatch: тело вне #Вставка/#Удаление не повторяет базу"
                                .to_string(),
                        );
                    }
                }
                Err(_) => {
                    reasons.push(
                        "change_and_validate_markers_unbalanced: маркеры #Вставка/#Удаление не сбалансированы"
                            .to_string(),
                    );
                }
            }
        }
    }

    let hard_mismatch = signature_differences.iter().any(|difference| {
        matches!(
            difference.kind.as_str(),
            "parameter_count"
                | "parameter_order"
                | "parameter_by_value"
                | "method_kind"
                | "compilation_scope"
        )
    });
    if let Some(difference) = &export_difference {
        reasons.push(format!(
            "export_difference: модификатор Экспорт различается (база: {}, расширение: {}); это не доказанное несовпадение сигнатуры, но требуется проверка применимости на целевой версии платформы",
            export_text(difference.base),
            export_text(difference.extension)
        ));
    }
    if hard_mismatch {
        reasons.push("signature_mismatch: объявленные сигнатуры различаются".to_string());
    }
    if signature_differences
        .iter()
        .any(|difference| difference.kind == "parameter_default")
    {
        reasons.push(
            "parameter_default: различие значений по умолчанию требует сверки с платформой"
                .to_string(),
        );
    }
    if source_comparison
        .as_ref()
        .is_some_and(|comparison| comparison.changed)
    {
        reasons.push(
            "instead_source_changed: тела различаются; само различие не доказывает необходимость исправления".to_string(),
        );
    }
    let status = if annotation_line == 0 {
        "review_required"
    } else if hard_mismatch {
        "signature_mismatch"
    } else if !reasons.is_empty() {
        "review_required"
    } else {
        "compatible"
    };

    Ok(InterceptRecord {
        extension: extension.name.clone(),
        owner,
        module,
        target,
        annotation,
        annotation_line,
        status: status.to_string(),
        reasons,
        extension_method,
        base_method: base_method.map(|method| method.evidence),
        signature_differences,
        export_difference,
        source_comparison,
    })
}

fn source_method(function: &ParsedFunction, relative: &str, source: &str) -> Result<SourceMethod> {
    Ok(SourceMethod {
        evidence: method_evidence(function, relative, source)?,
        body: comparison_body(function)?,
    })
}

fn method_evidence(function: &ParsedFunction, relative: &str, source: &str) -> Result<MethodEvidence> {
    let args = function.args.as_deref().ok_or_else(|| anyhow!("Нет разобранных параметров"))?;
    let parameters = parse_parameter_source(args)?;
    let (quote, quote_line_end) = declaration_quote(source, function, args)?;
    Ok(MethodEvidence {
        name: function.name.clone(),
        kind: function
            .docstring
            .as_deref()
            .and_then(|value| value.split_whitespace().next())
            .unwrap_or("unknown")
            .to_string(),
        path: relative.to_string(),
        line_start: function.line_start,
        line_end: function.line_end,
        quote_line_start: function.line_start,
        quote_line_end,
        signature: display_signature(args),
        quote,
        parameters,
        compilation_scope: compilation_scope(source, function),
        export: args.ends_with(" Экспорт"),
    })
}


fn compilation_scope(source: &str, function: &ParsedFunction) -> Option<String> {
    let lines = source.lines().collect::<Vec<_>>();
    let mut scope = None;
    for index in (0..function.line_start.saturating_sub(1)).rev() {
        let line = lines.get(index).copied().unwrap_or_default();
        let trimmed = line.trim();
        if trimmed.is_empty() || trimmed.starts_with("//") {
            continue;
        }
        if !trimmed.starts_with('&') {
            break;
        }
        let name = trimmed
            .trim_start_matches('&')
            .split(|ch: char| ch == '(' || ch.is_whitespace())
            .next()
            .unwrap_or_default()
            .to_lowercase();
        let canonical = match name.as_str() {
            "наклиенте" | "atclient" => Some("НаКлиенте"),
            "насервере" | "atserver" => Some("НаСервере"),
            "наклиентенасерверебезконтекста" | "atclientatserverwithoutcontext" => {
                Some("НаКлиентеНаСервереБезКонтекста")
            }
            "наклиентенасервере" | "atclientatserver" => Some("НаКлиентеНаСервере"),
            "насерверебезконтекста" | "atserverwithoutcontext" => {
                Some("НаСервереБезКонтекста")
            }
            _ => None,
        };
        if let Some(canonical) = canonical {
            if scope.is_none() {
                scope = Some(canonical.to_string());
            }
        }
    }
    scope
}

fn normalize_body(body: &str) -> String {
    body.lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .collect::<Vec<_>>()
        .join("\n")
}

fn reconstruct_base_body(body: &str) -> Result<String> {
    let mut kept = Vec::new();
    let mut in_insertion = false;
    let mut in_deletion = false;
    for line in body.lines() {
        let head = line.trim_start().to_lowercase();
        if head.starts_with("#вставка") || head.starts_with("#insert") {
            if in_insertion || in_deletion {
                return Err(anyhow!("Вложенные маркеры изменения"));
            }
            in_insertion = true;
            continue;
        }
        if head.starts_with("#конецвставки") || head.starts_with("#endinsert") {
            if !in_insertion {
                return Err(anyhow!("КонецВставки без Вставки"));
            }
            in_insertion = false;
            continue;
        }
        if head.starts_with("#удаление") || head.starts_with("#delete") {
            if in_insertion || in_deletion {
                return Err(anyhow!("Вложенные маркеры изменения"));
            }
            in_deletion = true;
            continue;
        }
        if head.starts_with("#конецудаления") || head.starts_with("#enddelete") {
            if !in_deletion {
                return Err(anyhow!("КонецУдаления без Удаления"));
            }
            in_deletion = false;
            continue;
        }
        if !in_insertion {
            kept.push(line);
        }
    }
    if in_insertion || in_deletion {
        return Err(anyhow!("Незакрытый маркер изменения"));
    }
    Ok(kept.join("\n"))
}

fn display_signature(args: &str) -> String {
    match args
        .find('(')
        .and_then(|open| matching_parenthesis(args, open).map(|close| (open, close)))
    {
        Some((open, close)) => args[open..=close].to_string(),
        None => args.trim().to_string(),
    }
}

fn declaration_end(body: &str, args: &str) -> Result<usize> {
    let open = body.find('(').ok_or_else(|| anyhow!("Нет сигнатуры"))?;
    let close = matching_parenthesis(body, open)
        .ok_or_else(|| anyhow!("Неполная сигнатура"))?;
    let mut end = close + 1;
    // The AST marks Export in args. Include the actual token, not the
    // parser's synthesized spelling; reject an unlocatable token.
    if args.ends_with(" Экспорт") {
        let after = &body[end..];
        let rest = after.trim_start();
        let word = rest.split(|c: char| !(c.is_alphabetic() || c == '_')).next().unwrap_or_default();
        if !matches!(word.to_lowercase().as_str(), "экспорт" | "export") {
            return Err(anyhow!("Экспорт не найден в исходнике объявления"));
        }
        end += after.len() - rest.len() + word.len();
    }
    Ok(end)
}

fn declaration_quote(
    source: &str,
    function: &ParsedFunction,
    args: &str,
) -> Result<(String, usize)> {
    let body = &function.body;
    let end = declaration_end(body, args)?;
    let quote_line_end = function.line_start + body[..end].bytes().filter(|&b| b == b'\n').count();
    if function.line_start == 0 || quote_line_end > function.line_end {
        return Err(anyhow!("Диапазон объявления выходит за пределы метода"));
    }
    let lines: Vec<&str> = source.lines().collect();
    let quote = lines.get(function.line_start - 1..quote_line_end)
        .ok_or_else(|| anyhow!("Нет исходных строк объявления"))?
        .join("\n");
    Ok((quote, quote_line_end))
}

fn annotation_kind(line: &str) -> Option<&'static str> {
    let directive = line.trim().strip_prefix('&')?;
    let name = directive
        .split(|ch: char| ch == '(' || ch.is_whitespace())
        .next()?;
    match name.to_lowercase().as_str() {
        "перед" | "before" => Some("Перед"),
        "после" | "after" => Some("После"),
        "вместо" | "around" => Some("Вместо"),
        "изменениеиконтроль" | "changeandvalidate" => Some("ИзменениеИКонтроль"),
        _ => None,
    }
}

fn override_annotation(line: &str) -> Option<(&'static str, &str)> {
    let kind = annotation_kind(line)?;
    let (_, argument) = line.trim().split_once('(')?;
    let argument = argument.trim_start().strip_prefix('"')?;
    let (target, tail) = argument.split_once('"')?;
    let tail = tail.trim_start().strip_prefix(')')?.trim_start();
    if !tail.is_empty() && !tail.starts_with("//") {
        return None;
    }
    Some((kind, target))
}

fn annotation_evidence(source: &str, function: &ParsedFunction, target: &str) -> (String, usize) {
    let lines = source.lines().collect::<Vec<_>>();
    let mut matched = None;
    let mut count = 0;
    for index in (0..function.line_start.saturating_sub(1)).rev() {
        let line = lines.get(index).copied().unwrap_or_default();
        let trimmed = line.trim();
        if trimmed.is_empty() || trimmed.starts_with("//") {
            continue;
        }
        if !trimmed.starts_with('&') {
            break;
        }
        if annotation_kind(line).is_some() {
            count += 1;
        }
        if let Some((kind, candidate)) = override_annotation(line) {
            if Some(kind) == function.override_type.as_deref()
                && candidate.to_lowercase() == target.to_lowercase()
            {
                matched = Some((line.to_string(), index + 1));
            }
        }
    }
    if count == 1 {
        matched.unwrap_or_default()
    } else {
        // No fabricated citation or arbitrary nearest directive.
        (String::new(), 0)
    }
}

fn compare_sources(
    base: &SourceMethod,
    extension: &MethodEvidence,
    extension_body: &str,
) -> SourceComparison {
    let base_body = &base.body;
    SourceComparison {
        changed: base_body.as_str() != extension_body,
        base_sha256: sha256_hex(base_body),
        extension_sha256: sha256_hex(extension_body),
        diff: source_diff(
            &base.evidence.path,
            &extension.path,
            base_body,
            extension_body,
        ),
    }
}

fn comparison_body(function: &ParsedFunction) -> Result<String> {
    let args = function.args.as_deref().ok_or_else(|| anyhow!("Нет параметров метода"))?;
    let source = &function.body;
    let begin = declaration_end(source, args)?;
    // Do not discard inline statements after the signature. Remove just the
    // actual closing keyword (the AST body excludes subsequent declarations).
    let tail = source.trim_end().trim_end_matches(';').trim_end();
    let keyword_start = tail
        .char_indices()
        .rev()
        .find(|&(_, ch)| !ch.is_alphabetic())
        .map_or(0, |(i, ch)| i + ch.len_utf8());
    let keyword = &tail[keyword_start..];
    if !matches!(
        keyword.to_lowercase().as_str(),
        "конецпроцедуры" | "конецфункции" | "endprocedure" | "endfunction"
    ) || begin > keyword_start
    {
        return Err(anyhow!("Границы тела метода не подтверждены"));
    }
    Ok(source[begin..keyword_start].replace("\r\n", "\n").trim().to_string())
}

fn source_diff(base_path: &str, extension_path: &str, base: &str, extension: &str) -> String {
    if base == extension {
        return String::new();
    }
    let base_lines = base.lines().collect::<Vec<_>>();
    let extension_lines = extension.lines().collect::<Vec<_>>();
    let mut prefix = 0usize;
    while prefix < base_lines.len()
        && prefix < extension_lines.len()
        && base_lines[prefix] == extension_lines[prefix]
    {
        prefix += 1;
    }
    let mut suffix = 0usize;
    while suffix < base_lines.len().saturating_sub(prefix)
        && suffix < extension_lines.len().saturating_sub(prefix)
        && base_lines[base_lines.len() - suffix - 1]
            == extension_lines[extension_lines.len() - suffix - 1]
    {
        suffix += 1;
    }
    let base_end = base_lines.len() - suffix;
    let extension_end = extension_lines.len() - suffix;
    let mut output = format!("--- base/{base_path}\n+++ extension/{extension_path}\n");
    output.push_str(&format!(
        "@@ -{},{} +{},{} @@\n",
        prefix + 1,
        base_end - prefix,
        prefix + 1,
        extension_end - prefix
    ));
    for line in &base_lines[prefix..base_end] {
        output.push_str(&format!("-{line}\n"));
    }
    for line in &extension_lines[prefix..extension_end] {
        output.push_str(&format!("+{line}\n"));
    }
    output
}

fn multiple_intercept_warnings(intercepts: &[InterceptRecord]) -> Vec<AuditWarning> {
    let mut groups: BTreeMap<(String, String, String), Vec<String>> = BTreeMap::new();
    for intercept in intercepts {
        if intercept.owner == "<unknown>" {
            continue;
        }
        groups
            .entry((
                intercept.owner.to_lowercase(),
                intercept.module.to_lowercase(),
                intercept.target.to_lowercase(),
            ))
            .or_default()
            .push(intercept.extension.clone());
    }
    groups
        .into_iter()
        .filter_map(|((owner_key, module, target_key), mut extensions)| {
            extensions.sort_by_key(|name| name.to_lowercase());
            extensions.dedup_by(|left, right| left.to_lowercase() == right.to_lowercase());
            if extensions.len() < 2 {
                return None;
            }
            let sample = intercepts.iter().find(|intercept| {
                intercept.owner.to_lowercase() == owner_key
                    && intercept.module.to_lowercase() == module
                    && intercept.target.to_lowercase() == target_key
            })?;
            Some(AuditWarning {
                kind: "multiple_intercepts".to_string(),
                owner: sample.owner.clone(),
                module: sample.module.clone(),
                target: sample.target.clone(),
                extensions,
                message: "Несколько расширений перехватывают одну цель; порядок применения не определяется по этому срезу"
                    .to_string(),
            })
        })
        .collect()
}

fn module_key(relative: &str) -> Option<ModuleKey> {
    let (meta_type, object_name) = object_from_module_path(relative)?;
    Some(ModuleKey {
        owner: format!("{meta_type}.{object_name}").to_lowercase(),
        module: module_suffix(relative)?.to_lowercase(),
    })
}

fn module_suffix(relative: &str) -> Option<String> {
    let components = relative.split(['/', '\\']).collect::<Vec<_>>();
    let owner = object_from_module_path(relative)?;
    // Preserve every component after the owner, including Forms/<Form>
    // or Commands/<Command>. Suffixes starting at Ext conflate siblings.
    let start = components.windows(2).position(|pair| {
        object_from_module_path(&pair.join("/")).as_ref() == Some(&owner)
    })? + 2;
    if start >= components.len() {
        return None;
    }
    Some(components[start..].join("/"))
}

fn is_reparse(metadata: &std::fs::Metadata) -> bool {
    if metadata.file_type().is_symlink() {
        return true;
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if metadata.file_attributes() & 0x400 != 0 {
            return true;
        }
    }
    false
}

fn bsl_files(root: &Path, scan: &mut ScanCoverage) -> Vec<PathBuf> {
    let mut files = Vec::new();
    let absolute = if root.is_absolute() {
        root.to_path_buf()
    } else {
        match std::env::current_dir() {
            Ok(current) => current.join(root),
            Err(_) => {
                scan.issue("root_unavailable", ".", "Не удалось определить каталог аудита.");
                return files;
            }
        }
    };
    for ancestor in absolute.ancestors() {
        match std::fs::symlink_metadata(ancestor) {
            Ok(metadata) if !is_reparse(&metadata) => {}
            Ok(_) => {
                scan.issue("link_skipped", ".", "Корень или его родитель — ссылка/reparse point.");
                return files;
            }
            Err(_) => {
                scan.issue("root_unavailable", ".", "Не удалось проверить корень или его родителя.");
                return files;
            }
        }
    }
    let mut entries = WalkDir::new(root)
        .follow_links(false)
        .follow_root_links(false)
        .into_iter();
    while let Some(entry) = entries.next() {
        let entry = match entry {
            Ok(entry) => entry,
            Err(error) => {
                let path = error.path().and_then(|path| relative_path(root, path).ok());
                scan.issue("walk_failed", path.as_deref().unwrap_or("."), "Не удалось обойти путь.");
                continue;
            }
        };
        let path = entry.path();
        let relative = match relative_path(root, path) {
            Ok(relative) => relative,
            Err(_) => {
                scan.issue("path_unavailable", ".", "Путь не имеет однозначного текстового представления.");
                if entry.file_type().is_dir() {
                    entries.skip_current_dir();
                }
                continue;
            }
        };
        let relative = if relative.is_empty() { ".".to_string() } else { relative };
        let metadata = match std::fs::symlink_metadata(path) {
            Ok(metadata) => metadata,
            Err(_) => {
                scan.issue("metadata_failed", &relative, "Не удалось проверить тип файла.");
                if entry.file_type().is_dir() {
                    entries.skip_current_dir();
                }
                continue;
            }
        };
        if is_reparse(&metadata) {
            scan.issue("link_skipped", &relative, "Ссылка или reparse point не обходились.");
            if entry.file_type().is_dir() {
                entries.skip_current_dir();
            }
            continue;
        }
        if !metadata.is_file() {
            continue;
        }
        if path.extension().is_some_and(|kind| kind.eq_ignore_ascii_case("bsl")) {
            files.push(path.to_path_buf());
        } else if path.file_name().and_then(|part| part.to_str())
            .is_some_and(|part| part.to_lowercase().ends_with("module.bin"))
        {
            scan.issue("protected_module", &relative, "Защищённый бинарный модуль нельзя проверить как BSL.");
        }
    }
    files.sort();
    scan.bsl_files = files.len();
    if files.is_empty() {
        scan.issue("empty_bsl_scan", ".", "Не найдено ни одного доступного BSL-файла.");
    }
    files
}

fn parse_module(
    path: &Path,
    relative: &str,
    scan: &mut ScanCoverage,
) -> Option<(String, code_index_core::parser::types::ParseResult)> {
    // Recheck the leaf before reading. A frozen export and preflight are
    // still required; this does not promise atomic protection from races.
    match std::fs::symlink_metadata(path) {
        Ok(metadata) if metadata.is_file() && !is_reparse(&metadata) => {}
        _ => {
            scan.issue("read_failed", relative, "Тип или доступность файла изменились.");
            return None;
        }
    }
    let source = match read_source(path) {
        Ok(source) => source,
        Err(_) => {
            scan.issue("read_failed", relative, "Не удалось прочитать исходник как UTF-8.");
            return None;
        }
    };
    match BslParser::new().parse_for_audit(&source) {
        Ok(parsed) => Some((source, parsed)),
        Err(error) => {
            scan.issue("parse_failed", relative, &error.to_string());
            None
        }
    }
}

fn relative_path(root: &Path, path: &Path) -> Result<String> {
    Ok(path
        .strip_prefix(root)
        .with_context(|| format!("{} не находится внутри {}", path.display(), root.display()))?
        .to_str()
        .ok_or_else(|| anyhow!("Путь модуля не является UTF-8"))?
        .replace('\\', "/"))
}

fn read_source(path: &Path) -> Result<String> {
    let source =
        std::fs::read_to_string(path).with_context(|| format!("чтение {}", path.display()))?;
    Ok(source
        .strip_prefix('\u{feff}')
        .unwrap_or(&source)
        .to_string())
}

#[derive(Debug, Parser)]
#[command(
    name = "audit-intercepts",
    about = "Read-only сверка сигнатур перехватов расширений 1С"
)]
struct AuditCli {
    /// Корень XML/BSL-выгрузки базовой конфигурации.
    #[arg(long, value_name = "DIR")]
    base: PathBuf,
    /// Расширение в формате ИМЯ=КОРЕНЬ; можно указать несколько раз.
    #[arg(long = "extension", value_name = "NAME=DIR", required = true, value_parser = parse_extension)]
    extensions: Vec<ExtensionInput>,
    /// JSON вместо человекочитаемого отчёта.
    #[arg(long)]
    json: bool,
}

fn parse_extension(value: &str) -> std::result::Result<ExtensionInput, String> {
    let (name, root) = value
        .split_once('=')
        .ok_or_else(|| "Ожидается ИМЯ=КОРЕНЬ".to_string())?;
    if name.trim().is_empty() || root.trim().is_empty() {
        return Err("Имя и корень расширения не должны быть пустыми".to_string());
    }
    Ok(ExtensionInput {
        name: name.trim().to_string(),
        root: PathBuf::from(root),
    })
}

pub fn run_cli(argv: Vec<String>) -> Result<()> {
    let mut full_argv = vec!["bsl-indexer audit-intercepts".to_string()];
    full_argv.extend(argv);
    let args = match AuditCli::try_parse_from(full_argv) {
        Ok(args) => args,
        Err(error) => {
            use clap::error::ErrorKind;
            if matches!(
                error.kind(),
                ErrorKind::DisplayHelp | ErrorKind::DisplayVersion
            ) {
                let _ = error.print();
                return Ok(());
            }
            return Err(anyhow!(error.to_string()));
        }
    };
    let report = audit(&AuditOptions {
        base: args.base,
        extensions: args.extensions,
    })?;
    if args.json {
        println!("{}", serde_json::to_string_pretty(&report)?);
    } else {
        print!("{}", text_report(&report));
    }
    if !report.complete {
        return Err(anyhow!("Аудит неполон; см. coverage/диагностику в отчёте"));
    }
    Ok(())
}

pub fn text_report(report: &AuditReport) -> String {
    let mut output = String::new();
    for intercept in &report.intercepts {
        output.push_str(&format!(
            "[{}] {} :: {} :: {}\n",
            intercept.status, intercept.owner, intercept.target, intercept.extension
        ));
        output.push_str(&format!("  перехват: {}\n", intercept.annotation));
        output.push_str(&format!(
            "  процедура/функция: {}\n",
            intercept.extension_method.name
        ));
        if let Some(base) = &intercept.base_method {
            output.push_str(&format!("  файл базы: base/{}\n", base.path));
            output.push_str(&format!(
                "  строки: база {}-{}; расширение {}-{}; аннотация {}\n",
                base.line_start,
                base.line_end,
                intercept.extension_method.line_start,
                intercept.extension_method.line_end,
                intercept.annotation_line
            ));
            output.push_str(&format!("  база:      {}\n", base.signature));
            output.push_str(&format!("  строки цитаты базы: {}-{}\n", base.quote_line_start, base.quote_line_end));
            output.push_str(&format!("  цитата базы: {}\n", base.quote));
        } else {
            output.push_str("  файл базы: <не найден>\n");
            output.push_str(&format!(
                "  строки: расширение {}-{}; аннотация {}\n",
                intercept.extension_method.line_start,
                intercept.extension_method.line_end,
                intercept.annotation_line
            ));
        }
        output.push_str(&format!(
            "  файл расширения: extensions/{}/{}\n",
            intercept.extension, intercept.extension_method.path
        ));
        output.push_str(&format!(
            "  расширение: {}\n",
            intercept.extension_method.signature
        ));
        output.push_str(&format!(
            "  строки цитаты расширения: {}-{}\n",
            intercept.extension_method.quote_line_start, intercept.extension_method.quote_line_end
        ));
        output.push_str(&format!(
            "  цитата расширения: {}\n",
            intercept.extension_method.quote
        ));
        for difference in &intercept.signature_differences {
            output.push_str(&format!(
                "  различие: {} позиция={} база={:?} расширение={:?}\n",
                difference.kind,
                difference
                    .position
                    .map(|value| value.to_string())
                    .unwrap_or_else(|| "-".to_string()),
                difference.base,
                difference.extension
            ));
        }
        if let Some(difference) = &intercept.export_difference {
            output.push_str(&format!(
                "  различие: export_difference база={:?} расширение={:?}\n",
                export_text(difference.base),
                export_text(difference.extension)
            ));
        }
        for reason in &intercept.reasons {
            output.push_str(&format!("  причина: {reason}\n"));
        }
        if let Some(comparison) = &intercept.source_comparison {
            output.push_str(&format!(
                "  исходники &Вместо: changed={} база_sha256={} расширение_sha256={}\n",
                comparison.changed, comparison.base_sha256, comparison.extension_sha256
            ));
            if !comparison.diff.is_empty() {
                output.push_str("  diff:\n");
                for line in comparison.diff.lines() {
                    output.push_str(&format!("    {line}\n"));
                }
            }
        }
        output.push('\n');
    }
    for warning in &report.warnings {
        output.push_str(&format!(
            "[review_required] {} :: {} :: {}\n  причина: {}: {} ({})\n\n",
            warning.owner,
            warning.target,
            warning.extensions.join(", "),
            warning.kind,
            warning.message,
            warning.module
        ));
    }
    output.push_str(&format!("Покрытие: complete={}\n", report.complete));
    for scan in &report.coverage {
        output.push_str(&format!("  {}: BSL найдено={}, разобрано={}\n", scan.scope, scan.bsl_files, scan.parsed_bsl));
        for issue in &scan.issues {
            output.push_str(&format!("  [review_required] {} {}: {}\n", issue.kind, issue.path, issue.message));
        }
    }
    output.push_str(&format!(
        "Итого: перехватов={} compatible={} signature_mismatch={} review_required={} warnings={}\n",
        report.summary.intercepts,
        report.summary.compatible,
        report.summary.signature_mismatch,
        report.summary.review_required,
        report.summary.warnings
    ));
    output
}
