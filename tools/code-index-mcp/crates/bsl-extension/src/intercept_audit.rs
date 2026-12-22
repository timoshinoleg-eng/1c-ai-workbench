// Автономная read-only сверка перехватов методов в расширениях 1С.
// Парсинг и определение владельца переиспользуют существующие компоненты;
// этот модуль не создаёт индекс, не пишет в исходники и не обращается к сети.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::{Path, PathBuf};

use anyhow::{anyhow, Context, Result};
use clap::Parser;
use code_index_core::parser::bsl::BslParser;
use code_index_core::parser::types::{sha256_hex, ParsedFunction};
use code_index_core::parser::LanguageParser;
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

#[derive(Debug, Clone, Serialize)]
pub struct MethodEvidence {
    pub name: String,
    pub kind: String,
    pub path: String,
    pub line_start: usize,
    pub line_end: usize,
    pub signature: String,
    pub quote: String,
    pub parameters: Vec<Parameter>,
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
pub struct AuditReport {
    pub schema_version: String,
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
        if same_name
            && normalized_default(&base_parameter.default_value)
                != normalized_default(&extension_parameter.default_value)
        {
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

fn normalized_default(value: &Option<String>) -> String {
    value
        .as_deref()
        .unwrap_or_default()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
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
    for path in bsl_files(&options.base)? {
        let relative = relative_path(&options.base, &path)?;
        let Some(key) = module_key(&relative) else {
            continue;
        };
        let source = read_source(&path)?;
        let parsed = BslParser::new()
            .parse(&source, &relative)
            .with_context(|| format!("разбор базового модуля {relative}"))?;
        let methods = parsed
            .functions
            .iter()
            .map(|function| source_method(function, &relative))
            .collect::<Result<Vec<_>>>()?;
        base_modules.entry(key).or_default().extend(methods);
    }

    let mut intercepts = Vec::new();
    for extension in &options.extensions {
        for path in bsl_files(&extension.root)? {
            let relative = relative_path(&extension.root, &path)?;
            let source = read_source(&path)?;
            let parsed = BslParser::new()
                .parse(&source, &relative)
                .with_context(|| {
                    format!("разбор модуля расширения {}: {relative}", extension.name)
                })?;
            let key = module_key(&relative);
            for function in parsed
                .functions
                .iter()
                .filter(|function| function.override_type.is_some())
            {
                intercepts.push(audit_intercept(
                    extension,
                    &relative,
                    &source,
                    function,
                    key.as_ref(),
                    &base_modules,
                )?);
            }
        }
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
        intercepts,
        warnings,
        summary,
    })
}

fn audit_intercept(
    extension: &ExtensionInput,
    relative: &str,
    source: &str,
    function: &ParsedFunction,
    key: Option<&ModuleKey>,
    base_modules: &HashMap<ModuleKey, Vec<SourceMethod>>,
) -> Result<InterceptRecord> {
    let extension_method = method_evidence(function, relative)?;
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
    let mut source_comparison = None;

    let base_method = match key {
        None => {
            reasons.push(
                "owner_not_resolved: владелец модуля не определён по относительному пути"
                    .to_string(),
            );
            None
        }
        Some(key) => match base_modules.get(key) {
            None => {
                reasons.push(
                    "base_module_not_found: соответствующий модуль базы не найден".to_string(),
                );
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
        if function.override_type.as_deref() == Some("Вместо") {
            source_comparison = Some(compare_sources(base, &extension_method, &function.body));
        }
    }

    let hard_mismatch = signature_differences.iter().any(|difference| {
        matches!(
            difference.kind.as_str(),
            "parameter_count" | "parameter_order" | "parameter_by_value" | "method_kind"
        )
    });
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
    let status = if hard_mismatch {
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
        source_comparison,
    })
}

fn source_method(function: &ParsedFunction, relative: &str) -> Result<SourceMethod> {
    Ok(SourceMethod {
        evidence: method_evidence(function, relative)?,
        body: function.body.clone(),
    })
}

fn method_evidence(function: &ParsedFunction, relative: &str) -> Result<MethodEvidence> {
    let args = function.args.as_deref().unwrap_or("()");
    let parameters = parse_parameter_source(args)?;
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
        signature: display_signature(args),
        quote: declaration_quote(&function.body),
        parameters,
    })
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

fn declaration_quote(body: &str) -> String {
    match body
        .find('(')
        .and_then(|open| matching_parenthesis(body, open).map(|close| (open, close)))
    {
        Some((_, close)) => body[..=close]
            .split_once("\n Экспорт")
            .map(|(head, _)| head)
            .unwrap_or(&body[..=close])
            .lines()
            .map(str::trim_end)
            .collect::<Vec<_>>()
            .join("\n"),
        None => body.lines().next().unwrap_or_default().to_string(),
    }
}

fn annotation_evidence(source: &str, function: &ParsedFunction, target: &str) -> (String, usize) {
    let lines = source.lines().collect::<Vec<_>>();
    for index in (0..function.line_start.saturating_sub(1)).rev() {
        let line = lines.get(index).map(|line| line.trim()).unwrap_or_default();
        if line.is_empty() || line.starts_with("//") {
            continue;
        }
        if line.starts_with('&') {
            return (line.to_string(), index + 1);
        }
        break;
    }
    let directive = function.return_type.as_deref().unwrap_or("&<unknown>");
    (format!("{directive}(\"{target}\")"), 0)
}

fn compare_sources(
    base: &SourceMethod,
    extension: &MethodEvidence,
    extension_body: &str,
) -> SourceComparison {
    let base_body = method_body(&base.body);
    let extension_body = method_body(extension_body);
    SourceComparison {
        changed: base_body != extension_body,
        base_sha256: sha256_hex(&base_body),
        extension_sha256: sha256_hex(&extension_body),
        diff: source_diff(
            &base.evidence.path,
            &extension.path,
            &base_body,
            &extension_body,
        ),
    }
}

fn method_body(source: &str) -> String {
    let after_declaration = source
        .find('(')
        .and_then(|open| matching_parenthesis(source, open).map(|close| (open, close)))
        .and_then(|(_, close)| {
            source[close..]
                .find('\n')
                .map(|newline| close + newline + 1)
        })
        .map(|start| &source[start..])
        .unwrap_or(source);
    let mut lines = after_declaration.lines().collect::<Vec<_>>();
    while lines.last().is_some_and(|line| line.trim().is_empty()) {
        lines.pop();
    }
    if lines.last().is_some_and(|line| {
        matches!(
            line.trim().to_lowercase().as_str(),
            "конецпроцедуры" | "конецфункции" | "endprocedure" | "endfunction"
        )
    }) {
        lines.pop();
    }
    lines.join("\n").trim().to_string()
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
    let ext = components
        .iter()
        .position(|component| component.eq_ignore_ascii_case("Ext"))?;
    if ext >= components.len() - 1 {
        return None;
    }
    Some(components[ext..].join("/"))
}

fn bsl_files(root: &Path) -> Result<Vec<PathBuf>> {
    let mut files = WalkDir::new(root)
        .follow_links(false)
        .into_iter()
        .filter_map(|entry| entry.ok())
        .filter(|entry| entry.file_type().is_file())
        .map(|entry| entry.into_path())
        .filter(|path| {
            path.extension()
                .is_some_and(|extension| extension.eq_ignore_ascii_case("bsl"))
        })
        .collect::<Vec<_>>();
    files.sort();
    Ok(files)
}

fn relative_path(root: &Path, path: &Path) -> Result<String> {
    Ok(path
        .strip_prefix(root)
        .with_context(|| format!("{} не находится внутри {}", path.display(), root.display()))?
        .to_string_lossy()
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
