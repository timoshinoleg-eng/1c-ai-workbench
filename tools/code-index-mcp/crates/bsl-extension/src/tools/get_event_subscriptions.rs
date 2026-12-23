// MCP-tool `get_event_subscriptions` — возвращает список подписок на
// события 1С (event subscriptions) опционально с фильтрацией.
//
// Источник: таблица `event_subscriptions`, заполняется
// `index_extras::index_event_subscriptions` (этап 4c) из
// EventSubscriptions/<Name>.xml.
//
// Защита контекста: ответ ограничен `limit` строками (default 200, max 2000).
// При превышении возвращаются первые `limit` подписок, рядом — `total`
// (полное число) и `truncated=true`, чтобы модель сузила фильтр
// (handler_module/event) или дослала больший limit. Без этого
// безфильтровый вызов на крупной конфигурации (сотни подписок, каждая с
// sources_json) переполнял контекст агента.

use std::future::Future;
use std::pin::Pin;

use code_index_core::extension::{IndexTool, ToolContext};
use serde_json::{json, Value};

/// Потолок строк по умолчанию. Занижен с 200 до 50: безфильтровый вызов с 200
/// подписками (каждая с sources) раздувал ответ до ~52K токенов; truncated+total
/// в ответе подсказывают сузить фильтр или дослать больший limit.
const DEFAULT_LIMIT: i64 = 50;
/// Жёсткий максимум (защита от выгрузки всех подписок в контекст).
const MAX_LIMIT: i64 = 2000;

/// Допустимые параметры tool'а — неизвестные ключи отклоняются с подсказкой
/// (агент передавал object=… и молча получал ВСЕ подписки вместо фильтра).
const KNOWN_PARAMS: &[&str] = &["repo", "handler_module", "event", "source", "limit"];

/// Один источник подписки / член DefinedType с сохранением идентичности.
#[derive(Debug, Clone, PartialEq, Eq)]
struct SourceEntry {
    /// Полный тип как в XML, без `cfg:` (`DocumentObject.X`,
    /// `DocumentRef.X`, `DefinedType.Y`). Object и Ref различаются.
    type_name: String,
    via_type_set: bool,
}

/// Определяемый тип из таблицы `defined_types`.
#[derive(Debug, Clone)]
struct DefinedTypeDef {
    /// `Some("")` база, `Some("extensions/<Имя>")` расширение, `None` неизвестен.
    owner: Option<String>,
    name: String,
    members: Vec<SourceEntry>,
}

/// Результат сопоставления подписки с запрошенным источником.
#[derive(Debug, Clone, Default)]
struct SourceMatch {
    matches: bool,
    /// Полный тип, через который совпало (`cfg:DocumentObject.X`).
    matched_source: Option<String>,
    /// "exact" | "defined_type" | "type_set".
    matched_via: Option<&'static str>,
    /// Имя DefinedType при совпадении через него (внешний, из источника подписки).
    defined_type: Option<String>,
    warnings: Vec<String>,
    complete: bool,
}

/// Разобрать sources_json/members_json: новый формат — объекты
/// `{"type":"cfg:…","via_type_set":bool}`, legacy — голые строки.
fn parse_source_entries(v: &Value) -> Vec<SourceEntry> {
    let Some(arr) = v.as_array() else {
        return Vec::new();
    };
    arr.iter()
        .filter_map(|e| match e {
            Value::String(s) => Some(SourceEntry {
                type_name: s.trim().trim_start_matches("cfg:").to_string(),
                via_type_set: false,
            }),
            Value::Object(o) => o.get("type").and_then(|t| t.as_str()).map(|t| SourceEntry {
                type_name: t.trim().trim_start_matches("cfg:").to_string(),
                via_type_set: o
                    .get("via_type_set")
                    .and_then(|b| b.as_bool())
                    .unwrap_or(false),
            }),
            _ => None,
        })
        .filter(|e| !e.type_name.is_empty())
        .collect()
}

/// Запрошенный источник в нормализованном виде.
struct RequestedSource {
    /// Тип-префикс lower (`document`, `documentobject`, `documentref`,
    /// `definedtype`) или None для короткого имени.
    kind: Option<String>,
    name: String, // lower
}

fn parse_requested(filter: &str) -> RequestedSource {
    let filter = filter.trim().trim_start_matches("cfg:");
    let filter_norm = crate::code_usages::normalize_object_ref(filter);
    match filter_norm.split_once('.') {
        Some((t, n)) => RequestedSource {
            kind: Some(t.to_lowercase()),
            name: n.to_lowercase(),
        },
        None => RequestedSource {
            kind: None,
            name: filter_norm.to_lowercase(),
        },
    }
}

/// Совпадает ли конкретный тип-член с запрошенным источником.
/// `Document.X` матчит только `DocumentObject.X` (исторический контракт),
/// `DocumentObject.X` — только Object, `DocumentRef.X` — только Ref:
/// Object и Ref НЕ взаимозаменяемы. Короткое имя матчит любое имя.
fn concrete_matches(type_name: &str, req: &RequestedSource) -> bool {
    let (e_type, e_name) = match type_name.split_once('.') {
        Some((t, n)) => (t.to_lowercase(), n.to_lowercase()),
        None => return false,
    };
    if e_name != req.name {
        return false;
    }
    match &req.kind {
        None => true,
        Some(ft) => e_type == *ft || e_type == format!("{}object", ft),
    }
}

/// Поддерживаемый ли конкретный тип члена: `<Kind>Object.<Имя>` /
/// `<Kind>Ref.<Имя>` / `<Kind>.<Имя>` с непустыми частями. Примитивы
/// (`xs:string`), `AnyRef`, обобщённые `CatalogRef` без имени — нет.
fn is_supported_concrete(type_name: &str) -> bool {
    match type_name.split_once('.') {
        Some((kind, name)) => {
            !kind.is_empty() && !name.is_empty() && !kind.contains(':') && kind != "DefinedType"
        }
        None => false,
    }
}

fn defined_type_name(type_name: &str) -> Option<&str> {
    type_name.strip_prefix("DefinedType.")
}

/// Выбрать определение DefinedType с учётом владельца подписки.
/// Правила: база видит только базовый тип; расширение — свой, иначе базовый
/// (оба есть → свой + warning неоднозначности); неизвестный владелец —
/// только если определение единственное. Не угадываем при неоднозначности.
fn pick_defined_type<'a>(
    defs: &'a [DefinedTypeDef],
    name: &str,
    sub_owner: Option<&str>,
    warnings: &mut Vec<String>,
) -> Option<&'a DefinedTypeDef> {
    let cands: Vec<&DefinedTypeDef> = defs
        .iter()
        .filter(|d| d.name.eq_ignore_ascii_case(name))
        .collect();
    if cands.is_empty() {
        warnings.push(format!("unresolved_defined_type:{}", name));
        return None;
    }
    let by_owner = |o: Option<&str>| cands.iter().copied().find(|d| d.owner.as_deref() == o);
    match sub_owner {
        Some("") => match by_owner(Some("")) {
            Some(d) => Some(d),
            None => {
                warnings.push(format!("defined_type_not_visible_to_base:{}", name));
                None
            }
        },
        Some(ext) => {
            let own = by_owner(Some(ext));
            let base = by_owner(Some(""));
            match (own, base) {
                (Some(d), Some(_)) => {
                    warnings.push(format!("ambiguous_defined_type:{}", name));
                    Some(d)
                }
                (Some(d), None) => Some(d),
                (None, Some(d)) => Some(d),
                (None, None) => {
                    warnings.push(format!(
                        "defined_type_not_visible_to_owner:{}:{}",
                        ext, name
                    ));
                    None
                }
            }
        }
        None => {
            if cands.len() == 1 {
                warnings.push(format!("owner_unknown_defined_type:{}", name));
                Some(cands[0])
            } else {
                warnings.push(format!("ambiguous_defined_type:{}", name));
                None
            }
        }
    }
}

/// Рекурсивно проверить членов DefinedType на совпадение с запросом.
/// `stack` — имена типов в текущем пути (диагностика циклов).
fn defined_type_matches(
    def: &DefinedTypeDef,
    req: &RequestedSource,
    sub_owner: Option<&str>,
    defs: &[DefinedTypeDef],
    stack: &mut Vec<String>,
    warnings: &mut Vec<String>,
) -> Option<String> {
    for member in &def.members {
        if let Some(nested) = defined_type_name(&member.type_name) {
            if stack.iter().any(|s| s.eq_ignore_ascii_case(nested)) {
                warnings.push(format!("defined_type_cycle:{}", nested));
                continue;
            }
            if let Some(nested_def) = pick_defined_type(defs, nested, sub_owner, warnings) {
                stack.push(nested.to_string());
                let hit = defined_type_matches(nested_def, req, sub_owner, defs, stack, warnings);
                stack.pop();
                if hit.is_some() {
                    return hit;
                }
            }
        } else if is_supported_concrete(&member.type_name) {
            if concrete_matches(&member.type_name, req) {
                return Some(format!("cfg:{}", member.type_name));
            }
        } else {
            warnings.push(format!("unsupported_type:{}", member.type_name));
        }
    }
    None
}

/// Сопоставить подписку с запрошенным источником: exact, через прямой
/// DefinedType или через TypeSet. `defs_available=false` — таблицы
/// defined_types нет (старый индекс): DefinedType-источники не разрешаем
/// и честно помечаем incomplete.
fn match_subscription_source(
    sources: &[SourceEntry],
    sub_owner: Option<&str>,
    req: &RequestedSource,
    defs: &[DefinedTypeDef],
    defs_available: bool,
) -> SourceMatch {
    let mut warnings: Vec<String> = Vec::new();
    let mut result = SourceMatch {
        complete: true,
        ..Default::default()
    };
    for entry in sources {
        if let Some(dt_name) = defined_type_name(&entry.type_name) {
            // Запрошен сам DefinedType — совпадение по имени типа.
            if req.kind.as_deref() == Some("definedtype") && req.name == dt_name.to_lowercase() {
                result.matches = true;
                result.matched_source = Some(format!("cfg:{}", entry.type_name));
                result.matched_via = Some(if entry.via_type_set {
                    "type_set"
                } else {
                    "defined_type"
                });
                result.defined_type = Some(dt_name.to_string());
                break;
            }
            if !defs_available {
                warnings.push(format!("defined_types_not_indexed:{}", dt_name));
                continue;
            }
            if let Some(def) = pick_defined_type(defs, dt_name, sub_owner, &mut warnings) {
                let mut stack = vec![dt_name.to_string()];
                if let Some(hit) =
                    defined_type_matches(def, req, sub_owner, defs, &mut stack, &mut warnings)
                {
                    result.matches = true;
                    result.matched_source = Some(hit);
                    result.matched_via = Some(if entry.via_type_set {
                        "type_set"
                    } else {
                        "defined_type"
                    });
                    result.defined_type = Some(dt_name.to_string());
                    break;
                }
            }
        } else if is_supported_concrete(&entry.type_name) {
            if concrete_matches(&entry.type_name, req) {
                result.matches = true;
                result.matched_source = Some(format!("cfg:{}", entry.type_name));
                result.matched_via = Some("exact");
                break;
            }
        } else {
            warnings.push(format!("unsupported_type:{}", entry.type_name));
        }
    }
    warnings.sort();
    warnings.dedup();
    result.complete = warnings.is_empty();
    result.warnings = warnings;
    result
}

/// Совместимый хелпер для старых тестов: только явные источники.
#[cfg(test)]
fn source_matches(sources: &Value, filter: &str) -> bool {
    let entries = parse_source_entries(sources);
    let req = parse_requested(filter);
    match_subscription_source(&entries, Some(""), &req, &[], true).matches
}

pub struct GetEventSubscriptionsTool;

impl IndexTool for GetEventSubscriptionsTool {
    fn name(&self) -> &str {
        "get_event_subscriptions"
    }

    fn description(&self) -> &str {
        "Возвращает список подписок на события 1С: name, owner ('' база, \
         'extensions/<Имя>' расширение, null неизвестен), event, handler_module, \
         handler_proc, sources. Фильтр source разрешает источники через \
         DefinedType/TypeSet (вложенные, с учётом владельца) и отдаёт \
         requested_source, matches_source, matched_source, matched_via \
         (exact/defined_type/type_set), defined_type, complete, truncated, \
         warnings. DocumentObject и DocumentRef различаются. Ответ ограничен \
         limit (default 50, max 2000). For BSL/1C repositories only."
    }

    fn input_schema(&self) -> Value {
        json!({
            "type": "object",
            "properties": {
                "repo": {
                    "type": "string",
                    "description": "Алиас репозитория"
                },
                "handler_module": {
                    "type": "string",
                    "description": "Опционально: вернуть только подписки с заданным handler_module"
                },
                "event": {
                    "type": "string",
                    "description": "Опционально: фильтр по событию. Принимает русское имя ('ПриЗаписи', 'ОбработкаПроведения') либо английское ('OnWrite', 'Posting') — нормализуется автоматически"
                },
                "source": {
                    "type": "string",
                    "description": "Опционально: фильтр по объекту-источнику подписки. Принимает 'Document.ЗаказКлиента', 'DocumentObject.ЗаказКлиента' или короткое имя 'ЗаказКлиента'"
                },
                "limit": {
                    "type": "integer",
                    "description": "Потолок строк (default 50, max 2000). При превышении — первые limit + total + truncated=true.",
                    "default": 50,
                    "minimum": 1
                }
            },
            "required": ["repo"]
        })
    }

    fn applicable_languages(&self) -> Option<&'static [&'static str]> {
        Some(&["bsl"])
    }

    fn execute<'a>(
        &'a self,
        args: Value,
        ctx: ToolContext<'a>,
    ) -> Pin<Box<dyn Future<Output = Value> + Send + 'a>> {
        Box::pin(async move {
            // Неизвестные параметры → ошибка с перечнем допустимых (а не
            // молчаливое игнорирование с выгрузкой всех подписок в контекст).
            if let Some(obj) = args.as_object() {
                let unknown: Vec<&str> = obj
                    .keys()
                    .map(|k| k.as_str())
                    .filter(|k| !KNOWN_PARAMS.contains(k))
                    .collect();
                if !unknown.is_empty() {
                    return crate::tools::wrap_error(json!({
                        "error": format!("неизвестные параметры: {}", unknown.join(", ")),
                        "hint": "Допустимые фильтры: handler_module (модуль-обработчик), \
                                 event (событие, рус./англ.), source (объект-источник, \
                                 например 'Document.ЗаказКлиента' или короткое имя), limit.",
                    }));
                }
            }
            let handler_module = args
                .get("handler_module")
                .and_then(|v| v.as_str())
                .map(|s| s.to_string());
            // D1: фильтр матчит и полное имя (`CommonModule.X`), и короткое
            // (`X`) — через суффиксный LIKE `%.X`. Строка владеющая, для ToSql.
            let like_module = handler_module.as_ref().map(|m| format!("%.{}", m));
            // Фильтр по событию — двусторонний: в БД событие хранится в русском
            // виде (`ПриЗаписи`), поэтому вход нормализуем тем же маппингом
            // (англ. `OnWrite` → рус., рус./неизвестное — без изменений), чтобы
            // матчились оба варианта.
            let event = args
                .get("event")
                .and_then(|v| v.as_str())
                .map(|s| crate::xml::event_subscriptions::event_to_russian(s).to_string());
            // Фильтр по объекту-источнику: применяется в Rust после выборки
            // (sources_json — JSON-массив, SQL LIKE по нему ловит ложные
            // подстроки; подписок в репо сотни, полный проход дёшев).
            let source = args
                .get("source")
                .and_then(|v| v.as_str())
                .map(|s| s.to_string());
            let limit: i64 = args
                .get("limit")
                .and_then(|v| v.as_i64())
                .unwrap_or(DEFAULT_LIMIT)
                .clamp(1, MAX_LIMIT);

            let storage = match ctx.storage.get().await {
                Ok(s) => s,
                Err(e) => {
                    return crate::tools::wrap_error(serde_json::json!({
                        "error": format!("storage pool: {}", e)
                    }));
                }
            };
            let conn = storage.conn();

            // Определяемые типы для разрешения источников. Таблицы может не
            // быть в старом индексе — тогда DefinedType-источники честно
            // помечаются incomplete, а не угадываются.
            let (defined_types, defs_available): (Vec<DefinedTypeDef>, bool) = match conn
                .prepare("SELECT owner, name, members_json FROM defined_types WHERE repo = ?")
            {
                Ok(mut stmt) => {
                    let rows = stmt.query_map(["default"], |r| {
                        Ok((
                            r.get::<_, Option<String>>(0)?,
                            r.get::<_, String>(1)?,
                            r.get::<_, String>(2)?,
                        ))
                    });
                    match rows {
                        Ok(iter) => (
                            iter.filter_map(Result::ok)
                                .map(|(owner, name, members_json)| {
                                    let members_v = serde_json::from_str::<Value>(&members_json)
                                        .unwrap_or(Value::Array(Vec::new()));
                                    DefinedTypeDef {
                                        owner,
                                        name,
                                        members: parse_source_entries(&members_v),
                                    }
                                })
                                .collect(),
                            true,
                        ),
                        Err(_) => (Vec::new(), false),
                    }
                }
                Err(_) => (Vec::new(), false),
            };
            let requested = source.as_deref().map(parse_requested);

            // Динамический WHERE для опциональных фильтров.
            let mut where_parts: Vec<&str> = vec!["repo = ?"];
            if handler_module.is_some() {
                where_parts.push("(handler_module = ? OR handler_module LIKE ?)");
            }
            if event.is_some() {
                where_parts.push("event = ?");
            }
            let where_sql = where_parts.join(" AND ");

            // Базовые параметры WHERE (без LIMIT) — пересобираются для data и count
            // запросов (Vec<&dyn ToSql> не клонируется). Замыкание захватывает
            // владеющие строки, которые живут до конца блока.
            let base_params = || -> Vec<&dyn rusqlite::ToSql> {
                let mut v: Vec<&dyn rusqlite::ToSql> = vec![&"default" as &dyn rusqlite::ToSql];
                if let Some(ref m) = handler_module {
                    v.push(m as &dyn rusqlite::ToSql);
                }
                if let Some(ref lm) = like_module {
                    v.push(lm as &dyn rusqlite::ToSql);
                }
                if let Some(ref e) = event {
                    v.push(e as &dyn rusqlite::ToSql);
                }
                v
            };

            // Берём limit+1, чтобы отличить «ровно limit» от «есть ещё».
            // С фильтром source SQL-LIMIT снимается (LIMIT -1 = без предела в
            // SQLite): фильтрация идёт после выборки, обрезать раньше нельзя.
            let lim_plus = if source.is_some() { -1 } else { limit + 1 };
            let data_sql = format!(
                "SELECT name, event, handler_module, handler_proc, sources_json, owner \
                 FROM event_subscriptions WHERE {} ORDER BY name, owner LIMIT ?",
                where_sql
            );
            let mut data_params = base_params();
            data_params.push(&lim_plus as &dyn rusqlite::ToSql);

            let mut stmt = match conn.prepare(&data_sql) {
                Ok(s) => s,
                Err(e) => {
                    return crate::tools::wrap_error(json!({
                        "error": format!("prepare failed: {}", e)
                    }))
                }
            };
            let rows = stmt.query_map(data_params.as_slice(), |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                    r.get::<_, String>(3)?,
                    r.get::<_, Option<String>>(4)?,
                    r.get::<_, Option<String>>(5)?,
                ))
            });

            let mut out: Vec<Value> = Vec::new();
            let mut all_warnings: Vec<String> = Vec::new();
            let mut all_complete = true;
            match rows {
                Ok(iter) => {
                    for row in iter {
                        match row {
                            Ok((name, event, module, proc_, sources, owner)) => {
                                let sources_v = sources
                                    .as_deref()
                                    .and_then(|s| serde_json::from_str::<Value>(s).ok())
                                    .unwrap_or(Value::Array(Vec::new()));
                                let entries = parse_source_entries(&sources_v);
                                let m = requested.as_ref().map(|req| {
                                    match_subscription_source(
                                        &entries,
                                        owner.as_deref(),
                                        req,
                                        &defined_types,
                                        defs_available,
                                    )
                                });
                                if let Some(ref m) = m {
                                    all_warnings.extend(m.warnings.iter().cloned());
                                    if !m.complete {
                                        all_complete = false;
                                    }
                                    if !m.matches {
                                        continue;
                                    }
                                }
                                let mut entry = json!({
                                    "name": name,
                                    "owner": owner,
                                    "event": event,
                                    "handler_module": module,
                                    "handler_proc": proc_,
                                    "requested_source": source,
                                    "matches_source": m.as_ref().map(|m| m.matches).unwrap_or(false),
                                    "matched_source": m.as_ref().and_then(|m| m.matched_source.clone()),
                                    "matched_via": m.as_ref().and_then(|m| m.matched_via),
                                    "defined_type": m.as_ref().and_then(|m| m.defined_type.clone()),
                                    "complete": m.as_ref().map(|m| m.complete).unwrap_or(true),
                                    "warnings": m.as_ref().map(|m| m.warnings.clone()).unwrap_or_default(),
                                });
                                if source.is_some() {
                                    // Полный список источников не печатаем (контекст);
                                    // совпадение и путь к нему уже в entry.
                                    entry["sources_count"] = json!(entries.len());
                                } else {
                                    entry["sources"] = json!(entries
                                        .iter()
                                        .map(|e| format!("cfg:{}", e.type_name))
                                        .collect::<Vec<_>>());
                                    entry["source_details"] = json!(entries
                                        .iter()
                                        .map(|e| json!({
                                            "type": format!("cfg:{}", e.type_name),
                                            "via_type_set": e.via_type_set,
                                        }))
                                        .collect::<Vec<_>>());
                                }
                                out.push(entry);
                            }
                            Err(e) => {
                                return crate::tools::wrap_error(json!({
                                    "error": format!("row error: {}", e)
                                }))
                            }
                        }
                    }
                }
                Err(e) => {
                    return crate::tools::wrap_error(json!({
                        "error": format!("query failed: {}", e)
                    }))
                }
            }

            let full_len = out.len() as i64;
            let truncated = full_len > limit;
            if truncated {
                out.truncate(limit as usize);
            }
            // total: с source выборка была полной — total известен из full_len;
            // без source при обрезке — отдельный COUNT по тому же WHERE.
            let total = if source.is_some() {
                full_len
            } else if truncated {
                let count_sql = format!(
                    "SELECT COUNT(*) FROM event_subscriptions WHERE {}",
                    where_sql
                );
                conn.query_row(&count_sql, base_params().as_slice(), |r| r.get::<_, i64>(0))
                    .unwrap_or(out.len() as i64)
            } else {
                out.len() as i64
            };

            let count = out.len();
            all_warnings.sort();
            all_warnings.dedup();
            crate::tools::wrap_with_meta(
                "get_event_subscriptions",
                json!({
                    "subscriptions": out,
                    "count": count,
                    "total": total,
                    "requested_source": source,
                    "complete": all_complete && !truncated,
                    "truncated": truncated,
                    "warnings": all_warnings,
                    "limit": limit,
                }),
                Vec::new(),
            )
        })
    }
}

#[cfg(test)]
mod tests {
    use super::source_matches;
    use serde_json::json;

    #[test]
    fn source_filter_matches_all_accepted_forms() {
        let sources = json!([
            "cfg:DocumentObject.ЗаказКлиента",
            "cfg:CatalogObject.Контрагенты"
        ]);
        // Singular-тип, тип с суффиксом Object, короткое имя, cfg-префикс, регистр.
        assert!(source_matches(&sources, "Document.ЗаказКлиента"));
        assert!(source_matches(&sources, "DocumentObject.ЗаказКлиента"));
        assert!(source_matches(&sources, "ЗаказКлиента"));
        assert!(source_matches(&sources, "cfg:Document.ЗаказКлиента"));
        assert!(source_matches(&sources, "documentobject.заказклиента"));
        assert!(source_matches(&sources, "Catalog.Контрагенты"));
    }

    #[test]
    fn source_filter_rejects_mismatches() {
        let sources = json!(["cfg:DocumentObject.ЗаказКлиента"]);
        // Чужое имя, чужой тип при совпавшем имени, не-массив.
        assert!(!source_matches(&sources, "Document.ЗаказПоставщику"));
        assert!(!source_matches(&sources, "Catalog.ЗаказКлиента"));
        assert!(!source_matches(&json!(null), "ЗаказКлиента"));
        // Имя — подстрока, а не точное совпадение → не матчится.
        assert!(!source_matches(&sources, "Заказ"));
    }
    use super::*;

    fn entry(t: &str, via_type_set: bool) -> SourceEntry {
        SourceEntry {
            type_name: t.trim_start_matches("cfg:").to_string(),
            via_type_set,
        }
    }
    fn def(owner: Option<&str>, name: &str, members: Vec<SourceEntry>) -> DefinedTypeDef {
        DefinedTypeDef {
            owner: owner.map(|s| s.to_string()),
            name: name.to_string(),
            members,
        }
    }
    fn resolve(
        sources: Vec<SourceEntry>,
        owner: Option<&str>,
        filter: &str,
        defs: &[DefinedTypeDef],
    ) -> SourceMatch {
        match_subscription_source(&sources, owner, &parse_requested(filter), defs, true)
    }

    #[test]
    fn defined_type_member_and_non_member() {
        let defs = vec![def(
            Some(""),
            "ДокументыПродажи",
            vec![
                entry("cfg:DocumentObject.ЗаказКлиента", false),
                entry("cfg:DocumentObject.РеализацияТоваровУслуг", false),
            ],
        )];
        let src = vec![entry("cfg:DefinedType.ДокументыПродажи", true)];
        let m = resolve(src.clone(), Some(""), "Document.ЗаказКлиента", &defs);
        assert!(m.matches);
        assert_eq!(m.matched_via, Some("type_set"));
        assert_eq!(m.defined_type.as_deref(), Some("ДокументыПродажи"));
        assert_eq!(
            m.matched_source.as_deref(),
            Some("cfg:DocumentObject.ЗаказКлиента")
        );
        assert!(m.complete);
        // Не-член не матчится, и это полный ответ (без warnings).
        let m2 = resolve(src, Some(""), "Document.ПоступлениеТоваровУслуг", &defs);
        assert!(!m2.matches);
        assert!(m2.complete);
        // Прямой DefinedType без TypeSet → matched_via=defined_type.
        let src2 = vec![entry("cfg:DefinedType.ДокументыПродажи", false)];
        let m3 = resolve(src2, Some(""), "Document.ЗаказКлиента", &defs);
        assert_eq!(m3.matched_via, Some("defined_type"));
    }

    #[test]
    fn nested_defined_type_and_cycle_and_unknown() {
        let defs = vec![
            def(
                Some(""),
                "Внешний",
                vec![entry("cfg:DefinedType.Внутренний", true)],
            ),
            def(
                Some(""),
                "Внутренний",
                vec![entry("cfg:CatalogObject.Контрагенты", false)],
            ),
            def(
                Some(""),
                "ЦиклА",
                vec![entry("cfg:DefinedType.ЦиклБ", true)],
            ),
            def(
                Some(""),
                "ЦиклБ",
                vec![entry("cfg:DefinedType.ЦиклА", true)],
            ),
        ];
        let m = resolve(
            vec![entry("cfg:DefinedType.Внешний", true)],
            Some(""),
            "Catalog.Контрагенты",
            &defs,
        );
        assert!(m.matches && m.complete);
        let cyc = resolve(
            vec![entry("cfg:DefinedType.ЦиклА", true)],
            Some(""),
            "Catalog.Контрагенты",
            &defs,
        );
        assert!(!cyc.matches && !cyc.complete);
        assert!(cyc
            .warnings
            .iter()
            .any(|w| w.starts_with("defined_type_cycle")));
        let unk = resolve(
            vec![entry("cfg:DefinedType.НетТакого", true)],
            Some(""),
            "Catalog.Контрагенты",
            &defs,
        );
        assert!(!unk.matches && !unk.complete);
        assert!(unk
            .warnings
            .iter()
            .any(|w| w.starts_with("unresolved_defined_type")));
    }

    #[test]
    fn document_object_vs_ref_are_distinct() {
        let defs = vec![def(
            Some(""),
            "ТолькоОбъекты",
            vec![entry("cfg:DocumentObject.ЗаказКлиента", false)],
        )];
        let src = vec![entry("cfg:DefinedType.ТолькоОбъекты", true)];
        assert!(!resolve(src.clone(), Some(""), "DocumentRef.ЗаказКлиента", &defs).matches);
        assert!(resolve(src, Some(""), "DocumentObject.ЗаказКлиента", &defs).matches);
        // И наоборот: Ref-член не матчит Object-запрос.
        let defs2 = vec![def(
            Some(""),
            "ТолькоСсылки",
            vec![entry("cfg:DocumentRef.ЗаказКлиента", false)],
        )];
        let src2 = vec![entry("cfg:DefinedType.ТолькоСсылки", true)];
        assert!(
            !resolve(
                src2.clone(),
                Some(""),
                "DocumentObject.ЗаказКлиента",
                &defs2
            )
            .matches
        );
        assert!(resolve(src2, Some(""), "DocumentRef.ЗаказКлиента", &defs2).matches);
    }

    #[test]
    fn owner_scoping_and_ambiguity() {
        // Одноимённый DefinedType в базе и расширении с разными членами.
        let defs = vec![
            def(
                Some(""),
                "Общий",
                vec![entry("cfg:DocumentObject.Базовый", false)],
            ),
            def(
                Some("extensions/EF_A"),
                "Общий",
                vec![entry("cfg:DocumentObject.Расширенный", false)],
            ),
        ];
        let src = vec![entry("cfg:DefinedType.Общий", true)];
        // База видит только базовый.
        assert!(resolve(src.clone(), Some(""), "Document.Базовый", &defs).matches);
        assert!(!resolve(src.clone(), Some(""), "Document.Расширенный", &defs).matches);
        // Расширение видит свой, с warning неоднозначности.
        let m = resolve(
            src.clone(),
            Some("extensions/EF_A"),
            "Document.Расширенный",
            &defs,
        );
        assert!(m.matches && !m.complete);
        assert!(m
            .warnings
            .iter()
            .any(|w| w.starts_with("ambiguous_defined_type")));
        // Неизвестный владелец при двух определениях — не угадываем.
        let u = resolve(src, None, "Document.Базовый", &defs);
        assert!(!u.matches && !u.complete);
    }

    #[test]
    fn unsupported_member_warns_not_guesses() {
        let defs = vec![def(
            Some(""),
            "Смешанный",
            vec![
                entry("xs:string", false),
                entry("cfg:AnyRef", false),
                entry("cfg:CatalogRef", false),
            ],
        )];
        let m = resolve(
            vec![entry("cfg:DefinedType.Смешанный", true)],
            Some(""),
            "Catalog.Контрагенты",
            &defs,
        );
        assert!(!m.matches && !m.complete);
        assert_eq!(
            m.warnings
                .iter()
                .filter(|w| w.starts_with("unsupported_type"))
                .count(),
            3
        );
    }
}
