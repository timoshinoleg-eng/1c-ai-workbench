// MCP-tool `get_object_profile` — полный «паспорт» объекта конфигурации 1С
// за ОДИН вызов: структура (реквизиты/ТЧ/измерения/ресурсы) + формы + модули
// (с UUID для dbgs) + связи данных (исходящие/входящие/движения).
//
// Зачем отдельный tool, а не серия get_object_structure + get_form_handlers +
// get_data_links: для «горячего» сценария «расскажи всё про этот объект» это
// 1 round-trip вместо 4–5, и в контекст уходит один компактный агрегат, а не
// четыре отдельных JSON-ответа (экономия токенов — цель проекта).
//
// КЛЮЧЕВОЙ нюанс форматов (рассинхрон в индексе):
//   * `metadata_objects.full_name` и `data_links.*` — singular meta_type:
//     `Document.РеализацияТоваровУслуг`, `InformationRegister.Цены`.
//   * `metadata_forms.owner_full_name` и `metadata_modules.full_name` — папка
//     выгрузки (plural): `Documents.РеализацияТоваровУслуг`,
//     `Documents.X.ManagerModule`.
// Поэтому вход (singular `<MetaType>.<Name>`) конвертируется в папку через
// `meta_type_to_folder` для запросов к формам/модулям, а к metadata_objects и
// data_links идёт как есть.

use std::future::Future;
use std::pin::Pin;
use std::time::Duration;

use code_index_core::extension::{IndexTool, ToolContext};
use rusqlite::params;
use serde_json::{json, Value};

/// Сколько исходящих рёбер связей данных отдавать максимум (защита от выгрузки
/// тысяч строк по «центральным» объектам вроде Организации). Снижен 200→60:
/// для обзорного паспорта 60 рёбер достаточно, `out_total` показывает полное
/// число, за деталями — get_data_links. Экономия токенов на центральных объектах.
const LINKS_CAP: usize = 60;
/// Таймаут набора запросов (как в bsl_sql): sqlite3_interrupt против runaway
/// COUNT/SELECT на больших data_links (центральные регистры/объекты).
const QUERY_TIMEOUT_SECS: u64 = 8;

pub struct GetObjectProfileTool;

impl IndexTool for GetObjectProfileTool {
    fn name(&self) -> &str {
        "get_object_profile"
    }

    fn description(&self) -> &str {
        "Полный паспорт объекта конфигурации 1С за ОДИН вызов по полному имени \
         ('Document.РеализацияТоваровУслуг', 'Catalog.Контрагенты'): structure \
         (реквизиты/табличные части/измерения/ресурсы/значения перечислений), forms \
         (формы + обработчики событий), modules (модули объекта с object_id/property_id \
         — UUID для dbgs-breakpoints — и code_path), data_links (исходящие ссылки, \
         движения в регистры для документов / регистраторы для регистров, число входящих \
         ссылок). Заменяет серию get_object_structure + get_form_handlers + get_data_links \
         одним round-trip'ом. Имя — singular meta_type ('<MetaType>.<Name>'). \
         Параметр sections=['structure'|'forms'|'modules'|'data_links'] сужает ответ \
         (по умолчанию все секции) — удешевляет вызов, когда нужна только часть. For \
         BSL/1C repositories only."
    }

    fn input_schema(&self) -> Value {
        json!({
            "type": "object",
            "properties": {
                "repo": { "type": "string", "description": "Алиас репозитория" },
                "full_name": {
                    "type": "string",
                    "description": "Полное имя объекта вида '<MetaType>.<Name>' (singular), например 'Document.РеализацияТоваровУслуг'"
                },
                "sections": {
                    "type": "array",
                    "items": { "type": "string", "enum": ["structure", "forms", "modules", "data_links"] },
                    "description": "Какие секции вернуть. По умолчанию (опущено) — все. Рычаг удешевления: ['structure'] вернёт только реквизиты/ТЧ/измерения/ресурсы без форм, модулей и связей данных."
                }
            },
            "required": ["repo", "full_name"]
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
            let full_name = match crate::tools::object_value(&args) {
                Some(s) => crate::code_usages::normalize_object_ref(s).into_owned(),
                None => {
                    return crate::tools::wrap_error(json!({
                        "error": "missing required parameter 'full_name' (string)"
                    }));
                }
            };

            // Разбор `<MetaType>.<Name>` (по первой точке — имена бывают с точками? нет,
            // в 1С имя объекта без точек, но берём split_once для надёжности).
            let (meta_type, name) = match full_name.split_once('.') {
                Some((mt, nm)) => (mt.to_string(), nm.to_string()),
                None => {
                    return crate::tools::wrap_error(json!({
                        "error": format!("full_name '{}' must be '<MetaType>.<Name>'", full_name)
                    }));
                }
            };
            // Выбор секций (опц.) — рычаг удешевления ответа: ['structure'] и т.п.
            let sections: Vec<String> = args
                .get("sections")
                .and_then(|v| v.as_array())
                .map(|a| {
                    a.iter()
                        .filter_map(|x| x.as_str().map(|s| s.to_string()))
                        .collect()
                })
                .unwrap_or_default();

            let storage = match ctx.storage.get().await {
                Ok(s) => s,
                Err(e) => {
                    return crate::tools::wrap_error(serde_json::json!({
                        "error": format!("storage pool: {}", e)
                    }));
                }
            };
            let conn = storage.conn();

            // interrupt-таймаут против runaway-запросов на больших data_links
            // (центральные регистры/объекты). Паттерн как в bsl_sql: handle живёт
            // в отдельной задаче, по истечении дёргает sqlite3_interrupt; гасим
            // после сборки.
            let handle = conn.get_interrupt_handle();
            let timer = tokio::spawn(async move {
                tokio::time::sleep(Duration::from_secs(QUERY_TIMEOUT_SECS)).await;
                handle.interrupt();
            });

            let result = assemble_profile(conn, &full_name, &meta_type, &name, &sections);
            timer.abort();

            match result {
                Ok(v) => crate::tools::wrap_with_meta("get_object_profile", v, Vec::new()),
                Err(e) => crate::tools::wrap_error(json!({
                    "error": format!("database error: {}", e)
                })),
            }
        })
    }
}

/// Repo-ключ внутри per-repo index.db. Все BSL-таблицы пишут 'default'
/// (каждый репо — отдельный файл БД). См. index_extras::REPO_DEFAULT.
const REPO: &str = "default";

/// Сборка паспорта объекта одним проходом — под общим interrupt-таймаутом из
/// execute (все запросы используют один conn, прерываются разом по таймауту).
fn assemble_profile(
    conn: &rusqlite::Connection,
    full_name: &str,
    meta_type: &str,
    name: &str,
    sections: &[String],
) -> rusqlite::Result<Value> {
    let folder = crate::tools::meta_type_to_folder(meta_type);
    // Выбор секций: пустой список → все (обратная совместимость). Иначе — только
    // запрошенные (рычаг удешевления: ['structure'] вернёт лишь реквизиты/ТЧ).
    let all = sections.is_empty();
    let want = |s: &str| all || sections.iter().any(|x| x == s);
    let (want_structure, want_forms, want_modules, want_links) = (
        want("structure"),
        want("forms"),
        want("modules"),
        want("data_links"),
    );

    // ── Заголовок + структура (metadata_objects, singular key) ────────────
    let header = conn.query_row(
        "SELECT meta_type, name, synonym, attributes_json \
         FROM metadata_objects WHERE repo = ?1 AND full_name = ?2",
        params![REPO, full_name],
        |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, Option<String>>(2)?,
                r.get::<_, Option<String>>(3)?,
            ))
        },
    );

    let mut warnings: Vec<String> = Vec::new();
    let (found, db_meta_type, db_name, synonym, structure) = match header {
        Ok((mt, nm, syn, attrs)) => {
            // Битый attributes_json не должен выглядеть пустой структурой:
            // неполнота явная, а не тихий null при found=true.
            let structure = match attrs.as_deref() {
                Some(raw) => match serde_json::from_str::<Value>(raw) {
                    Ok(v) => v,
                    Err(_) => {
                        warnings.push(
                            "attributes_json повреждён: структура не доказана, нужна переиндексация"
                                .to_string(),
                        );
                        Value::Null
                    }
                },
                None => Value::Null,
            };
            (true, mt, nm, syn, structure)
        }
        // Объект может не иметь записи в metadata_objects (тип вне OBJECT_FOLDERS —
        // например DataProcessor/Report), но формы/модули у него есть. Не выходим —
        // отдаём что найдём, found=false.
        Err(rusqlite::Error::QueryReturnedNoRows) => (
            false,
            meta_type.to_string(),
            name.to_string(),
            None,
            Value::Null,
        ),
        Err(e) => return Err(e),
    };

    // ── Формы / модули (plural folder key) ── только если запрошены ────────
    // Ошибка одной секции не роняет паспорт и не теряет находки остальных:
    // секция пуста, неполнота явная (complete=false + warning).
    let mut section = |name: &str, r: rusqlite::Result<Value>| -> Value {
        match r {
            Ok(v) => v,
            Err(e) => {
                warnings.push(format!("секция {name} недоступна: {e}"));
                Value::Null
            }
        }
    };
    let forms = if want_forms {
        match folder.as_deref() {
            Some(fld) => section(
                "forms",
                query_forms(conn, &format!("{}.{}", fld, name)).map(|v| json!(v)),
            ),
            None => json!([]),
        }
    } else {
        Value::Null
    };
    let modules = if want_modules {
        match folder.as_deref() {
            Some(fld) => section(
                "modules",
                query_modules(conn, &format!("{}.{}.", fld, name)).map(|v| json!(v)),
            ),
            None => json!([]),
        }
    } else {
        Value::Null
    };
    let data_links = if want_links {
        section("data_links", query_data_links(conn, full_name))
    } else {
        Value::Null
    };

    // Верхний complete не может противоречить неполным вложенным доказательствам.
    if !found {
        warnings.push("заголовок объекта не найден: профиль неполон".to_string());
    } else if want_structure && structure.is_null() && warnings.is_empty() {
        warnings.push("структура объекта не доказана".to_string());
    }
    if want_forms
        && forms.as_array().is_some_and(|items| {
            items
                .iter()
                .any(|entry| entry["complete"].as_bool() != Some(true))
        })
    {
        warnings.push("одна или несколько форм имеют неполные доказательства".to_string());
    }
    if want_links && data_links["complete"].as_bool() == Some(false) {
        warnings.push("принадлежность связей данных не доказана".to_string());
    }

    // Сборка: заголовок всегда; секции — только запрошенные (омитим ключ, а не
    // null, чтобы агент видел, что секция не запрашивалась, и мог дозапросить).
    let mut obj = serde_json::Map::new();
    obj.insert("full_name".into(), json!(full_name));
    obj.insert("found".into(), json!(found));
    obj.insert("meta_type".into(), json!(db_meta_type));
    obj.insert("name".into(), json!(db_name));
    obj.insert("synonym".into(), json!(synonym));
    if want_structure {
        obj.insert("structure".into(), structure);
    }
    if want_forms {
        obj.insert("forms".into(), forms);
    }
    if want_modules {
        obj.insert("modules".into(), modules);
    }
    if want_links {
        obj.insert("data_links".into(), data_links);
    }
    obj.insert("complete".into(), json!(warnings.is_empty()));
    if !warnings.is_empty() {
        obj.insert("warnings".into(), json!(warnings));
    }
    if !all {
        obj.insert("sections_returned".into(), json!(sections));
        obj.insert(
            "sections_available".into(),
            json!(["structure", "forms", "modules", "data_links"]),
        );
    }
    Ok(Value::Object(obj))
}

/// Формы объекта: имя + распарсенный список обработчиков.
fn query_forms(conn: &rusqlite::Connection, owner_full_name: &str) -> rusqlite::Result<Vec<Value>> {
    let mut stmt = conn.prepare(
        "SELECT owner, form_name, handlers_json FROM metadata_forms \
         WHERE repo = ?1 AND owner_full_name = ?2 ORDER BY form_name, owner",
    )?;
    let rows = stmt.query_map(params![REPO, owner_full_name], |r| {
        Ok((
            r.get::<_, Option<String>>(0)?,
            r.get::<_, String>(1)?,
            r.get::<_, Option<String>>(2)?,
        ))
    })?;
    let mut out = Vec::new();
    for row in rows {
        let (owner, form_name, handlers_json) = row?;
        let evidence = crate::form_evidence::normalize_handlers(
            owner.as_deref(),
            owner_full_name,
            &form_name,
            handlers_json.as_deref(),
        );
        // Ownerless/corrupt предупреждения — те же, что get_form_handlers:
        // profile не должен терять их, оставляя только complete=false.
        let mut warnings: Vec<String> = Vec::new();
        if owner.is_none() {
            warnings.push(
                "owner=null: индекс создан до разделения владельцев форм; \
                 нужна переиндексация для точных владельцев, call_type и диапазонов"
                    .to_string(),
            );
        }
        if evidence.corrupt {
            warnings.push(
                "handlers_json повреждён или доказательства обработчика неполны: нужна переиндексация"
                    .to_string(),
            );
        }
        let mut entry = json!({ "owner": owner, "form_name": form_name, "handlers": evidence.handlers, "complete": evidence.complete });
        if !warnings.is_empty() {
            entry["warnings"] = json!(warnings);
        }
        out.push(entry);
    }
    Ok(out)
}

/// Модули объекта: тип + UUID (object_id/property_id для dbgs) + путь + расширение.
fn query_modules(
    conn: &rusqlite::Connection,
    full_name_prefix: &str,
) -> rusqlite::Result<Vec<Value>> {
    // full_name вида 'Documents.X.ManagerModule' — берём по префиксу 'Documents.X.'.
    let like = format!(
        "{}%",
        full_name_prefix.replace('%', "\\%").replace('_', "\\_")
    );
    let mut stmt = conn.prepare(
        "SELECT module_type, object_id, property_id, config_version, code_path, extension_name \
         FROM metadata_modules WHERE repo = ?1 AND full_name LIKE ?2 ESCAPE '\\' \
         ORDER BY extension_name, module_type",
    )?;
    let rows = stmt.query_map(params![REPO, like], |r| {
        Ok(json!({
            "module_type": r.get::<_, String>(0)?,
            "object_id": r.get::<_, Option<String>>(1)?,
            "property_id": r.get::<_, Option<String>>(2)?,
            "config_version": r.get::<_, Option<String>>(3)?,
            "code_path": r.get::<_, Option<String>>(4)?,
            "extension_name": r.get::<_, Option<String>>(5)?,
        }))
    })?;
    let mut out = Vec::new();
    for row in rows {
        out.push(row?);
    }
    Ok(out)
}

/// Связи данных объекта: исходящие рёбра (с капом), движения в обе стороны
/// (recorder) и число входящих ссылок.
fn query_data_links(conn: &rusqlite::Connection, object: &str) -> rusqlite::Result<Value> {
    // Исходящие (на что ссылается / куда пишет), кроме recorder — он отдельно.
    let mut out_stmt = conn.prepare(
        "SELECT link_kind, to_object, from_path FROM data_links \
         WHERE repo = ?1 AND from_object = ?2 AND link_kind != 'recorder' \
         ORDER BY link_kind, to_object LIMIT ?3",
    )?;
    let out_rows = out_stmt.query_map(params![REPO, object, LINKS_CAP as i64], |r| {
        Ok(json!({
            "link_kind": r.get::<_, String>(0)?,
            "to_object": r.get::<_, String>(1)?,
            "from_path": r.get::<_, String>(2)?,
        }))
    })?;
    let mut out_links = Vec::new();
    for row in out_rows {
        out_links.push(row?);
    }
    let out_total: i64 = conn.query_row(
        "SELECT COUNT(*) FROM data_links WHERE repo = ?1 AND from_object = ?2 AND link_kind != 'recorder'",
        params![REPO, object],
        |r| r.get(0),
    )?;

    // Движения: документ → регистры (from_object) и кто пишет в этот регистр (to_object).
    let writes_to = collect_col(
        conn,
        "SELECT DISTINCT to_object FROM data_links \
         WHERE repo = ?1 AND link_kind = 'recorder' AND from_object = ?2 ORDER BY to_object",
        object,
    )?;
    let written_by = collect_col(
        conn,
        "SELECT DISTINCT from_object FROM data_links \
         WHERE repo = ?1 AND link_kind = 'recorder' AND to_object = ?2 ORDER BY from_object",
        object,
    )?;

    // Входящие ссылки (кто ссылается на объект) — только счётчик (полный список
    // дороже и редко нужен целиком; за деталями — find_references / bsl_sql).
    let in_count: i64 = conn.query_row(
        "SELECT COUNT(*) FROM data_links WHERE repo = ?1 AND to_object = ?2 AND link_kind != 'recorder'",
        params![REPO, object],
        |r| r.get(0),
    )?;

    Ok(json!({
        "out": out_links,
        "out_total": out_total,
        "out_truncated": out_total as usize > out_links.len(),
        "writes_to_registers": writes_to,
        "written_by_documents": written_by,
        "incoming_refs_count": in_count,
        // Как find_data_path: рёбра без владельца не сертифицируются.
        "complete": false,
        "warnings": ["data_links не хранит владельца: принадлежность рёбер не доказана"],
    }))
}

/// Выбрать один текстовый столбец в Vec<String> по запросу с (repo, object).
fn collect_col(
    conn: &rusqlite::Connection,
    sql: &str,
    object: &str,
) -> rusqlite::Result<Vec<String>> {
    let mut stmt = conn.prepare(sql)?;
    let rows = stmt.query_map(params![REPO, object], |r| r.get::<_, String>(0))?;
    let mut out = Vec::new();
    for row in rows {
        out.push(row?);
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tools::meta_type_to_folder;

    #[test]
    fn folder_mapping_handles_regular_and_irregular() {
        assert_eq!(
            meta_type_to_folder("Document").as_deref(),
            Some("Documents")
        );
        assert_eq!(meta_type_to_folder("Catalog").as_deref(), Some("Catalogs"));
        assert_eq!(
            meta_type_to_folder("ChartOfAccounts").as_deref(),
            Some("ChartsOfAccounts")
        );
        assert_eq!(
            meta_type_to_folder("ChartOfCharacteristicTypes").as_deref(),
            Some("ChartsOfCharacteristicTypes")
        );
        // Регулярная эвристика +s для неперечисленного типа.
        assert_eq!(meta_type_to_folder("Report").as_deref(), Some("Reports"));
        assert_eq!(
            meta_type_to_folder("SomeNewKind").as_deref(),
            Some("SomeNewKinds")
        );
        assert_eq!(meta_type_to_folder("").as_deref(), None);
    }

    #[test]
    fn profile_assembly_on_in_memory_db() {
        use rusqlite::Connection;
        let conn = Connection::open_in_memory().unwrap();
        for ddl in crate::schema::SCHEMA_EXTENSIONS {
            conn.execute_batch(ddl).unwrap();
        }
        // Объект (singular) + структура.
        conn.execute(
            "INSERT INTO metadata_objects (repo, full_name, meta_type, name, synonym, attributes_json) \
             VALUES ('default','Document.Реализация','Document','Реализация','Реализация товаров', \
             '{\"attributes\":[{\"name\":\"Контрагент\",\"type\":\"СправочникСсылка.Контрагенты\"}],\"tabular_sections\":[]}')",
            [],
        ).unwrap();
        // Форма (plural folder key).
        conn.execute(
            "INSERT INTO metadata_forms (repo, owner_full_name, form_name, handlers_json) \
             VALUES ('default','Documents.Реализация','ФормаДокумента','[{\"event\":\"ПриОткрытии\",\"handler\":\"ПриОткрытии\"}]')",
            [],
        ).unwrap();
        // Модуль (plural folder key) с UUID.
        conn.execute(
            "INSERT INTO metadata_modules (repo, full_name, object_name, module_type, object_id, property_id, code_path, extension_name) \
             VALUES ('default','Documents.Реализация.ObjectModule','Реализация','ObjectModule','uuid-obj','uuid-prop','Documents/Реализация/Ext/ObjectModule.bsl','')",
            [],
        ).unwrap();
        // Связи: документ ссылается на контрагента + пишет движение в регистр.
        conn.execute(
            "INSERT INTO data_links (repo, from_object, from_path, to_object, link_kind) \
             VALUES ('default','Document.Реализация','Контрагент','Catalog.Контрагенты','attr')",
            [],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO data_links (repo, from_object, from_path, to_object, link_kind) \
             VALUES ('default','Document.Реализация','','AccumulationRegister.Продажи','recorder')",
            [],
        )
        .unwrap();

        // forms
        let forms = query_forms(&conn, "Documents.Реализация").unwrap();
        assert_eq!(forms.len(), 1);
        assert_eq!(forms[0]["form_name"], json!("ФормаДокумента"));
        assert_eq!(forms[0]["handlers"][0]["event"], json!("ПриОткрытии"));
        // modules
        let modules = query_modules(&conn, "Documents.Реализация.").unwrap();
        assert_eq!(modules.len(), 1);
        assert_eq!(modules[0]["module_type"], json!("ObjectModule"));
        assert_eq!(modules[0]["object_id"], json!("uuid-obj"));
        // data_links
        let dl = query_data_links(&conn, "Document.Реализация").unwrap();
        assert_eq!(dl["out"].as_array().unwrap().len(), 1);
        assert_eq!(dl["out"][0]["to_object"], json!("Catalog.Контрагенты"));
        assert_eq!(
            dl["writes_to_registers"][0],
            json!("AccumulationRegister.Продажи")
        );
        assert_eq!(dl["incoming_refs_count"], json!(0));

        // sections=['structure'] → только structure, без forms/modules/data_links
        let only = assemble_profile(
            &conn,
            "Document.Реализация",
            "Document",
            "Реализация",
            &["structure".to_string()],
        )
        .unwrap();
        let o = only.as_object().unwrap();
        assert!(o.contains_key("structure"), "structure должна быть");
        assert!(
            !o.contains_key("forms"),
            "forms не запрашивалась → ключа нет"
        );
        assert!(!o.contains_key("modules"));
        assert!(!o.contains_key("data_links"));
        assert_eq!(o["sections_returned"], json!(["structure"]));
        assert_eq!(o["complete"], json!(true));

        // пустой список → все секции, без sections_returned (обратная совместимость)
        let full =
            assemble_profile(&conn, "Document.Реализация", "Document", "Реализация", &[]).unwrap();
        let f = full.as_object().unwrap();
        assert!(
            f.contains_key("structure")
                && f.contains_key("forms")
                && f.contains_key("modules")
                && f.contains_key("data_links")
        );
        assert!(!f.contains_key("sections_returned"));
    }

    #[test]
    fn carbon66_profile_carries_ownerless_warnings() {
        use rusqlite::Connection;
        let conn = Connection::open_in_memory().unwrap();
        for ddl in crate::schema::SCHEMA_EXTENSIONS {
            conn.execute_batch(ddl).unwrap();
        }
        // Legacy-строка формы: владелец неизвестен (owner NULL).
        conn.execute(
            "INSERT INTO metadata_forms (repo, owner, owner_full_name, form_name, handlers_json) \
             VALUES ('default', NULL, 'Documents.Реализация', 'ФормаДокумента', '[]')",
            [],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO data_links (repo, from_object, from_path, to_object, link_kind) \
             VALUES ('default','Document.Реализация','Контрагент','Catalog.Контрагенты','attr')",
            [],
        )
        .unwrap();
        let profile =
            assemble_profile(&conn, "Document.Реализация", "Document", "Реализация", &[]).unwrap();
        let form = &profile["forms"][0];
        assert_eq!(form["owner"], json!(null));
        assert_eq!(form["complete"], json!(false));
        assert!(
            form["warnings"].as_array().is_some_and(|w| w
                .iter()
                .any(|x| x.as_str().is_some_and(|s| s.contains("owner=null")))),
            "ownerless-предупреждение формы не должно теряться в profile: {form}"
        );
        assert_eq!(
            profile["complete"],
            json!(false),
            "top-level profile must not certify incomplete nested evidence: {profile}"
        );
        let dl = &profile["data_links"];
        assert_eq!(
            dl["complete"],
            json!(false),
            "ownerless links remain incomplete"
        );
        assert!(
            dl["warnings"].as_array().is_some_and(|w| w.iter().any(|x| x
                .as_str()
                .is_some_and(|s| s.contains("не хранит владельца")))),
            "data_links без владельца рёбер: предупреждение как в find_data_path: {dl}"
        );
    }

    #[test]
    fn freeze67_corrupt_structure_and_section_error_not_silent() {
        use rusqlite::Connection;
        let conn = Connection::open_in_memory().unwrap();
        for ddl in crate::schema::SCHEMA_EXTENSIONS {
            conn.execute_batch(ddl).unwrap();
        }
        conn.execute("INSERT INTO metadata_objects (repo, full_name, meta_type, name, attributes_json) VALUES ('default','Document.Реализация','Document','Реализация','{битый json')", []).unwrap();
        conn.execute("INSERT INTO metadata_modules (repo, full_name, object_name, module_type, object_id, property_id, code_path, extension_name) VALUES ('default','Documents.Реализация.ObjectModule','Реализация','ObjectModule','u1','u2','x.bsl','')", []).unwrap();
        // Секция forms падает: таблицы нет (повреждённый/старый индекс).
        conn.execute_batch("DROP TABLE metadata_forms").unwrap();
        let profile = assemble_profile(&conn, "Document.Реализация", "Document", "Реализация", &[])
            .expect("ошибка одной секции не должна ронять весь паспорт");
        assert_eq!(profile["found"], json!(true));
        assert_eq!(
            profile["complete"],
            json!(false),
            "битый attributes_json + упавшая секция: {profile}"
        );
        assert!(
            profile["warnings"].as_array().is_some_and(|w| w.len() >= 2),
            "{profile}"
        );
        assert_eq!(
            profile["modules"].as_array().unwrap().len(),
            1,
            "находки других секций сохранены"
        );
    }
}
