use std::path::PathBuf;

use bsl_extension::intercept_audit::{audit, AuditOptions, ExtensionInput};

fn fixture() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../../..")
        .join("tests/fixtures/extension-intercepts")
}

fn report() -> bsl_extension::intercept_audit::AuditReport {
    let root = fixture();
    audit(&AuditOptions {
        base: root.join("base"),
        extensions: vec![
            ExtensionInput {
                name: "Compatible".to_string(),
                root: root.join("extensions/Compatible"),
            },
            ExtensionInput {
                name: "Review".to_string(),
                root: root.join("extensions/Review"),
            },
        ],
    })
    .unwrap()
}

#[test]
fn fixture_distinguishes_owners_and_ignores_fake_annotations() {
    let report = report();
    assert_eq!(report.intercepts.len(), 5, "{:#?}", report.intercepts);
    assert!(report
        .intercepts
        .iter()
        .all(|item| item.owner == "CommonModule.Общий"));
    assert!(!report
        .intercepts
        .iter()
        .any(|item| item.target == "НеПерехват"));
}

#[test]
fn compatible_intercept_keeps_evidence() {
    let report = report();
    let item = report
        .intercepts
        .iter()
        .find(|item| item.extension == "Compatible" && item.target == "Записать")
        .unwrap();
    assert_eq!(item.status, "compatible");
    assert_eq!(item.annotation, "&Перед(\"Записать\")");
    assert_eq!(item.base_method.as_ref().unwrap().name, "Записать");
    assert_eq!(item.base_method.as_ref().unwrap().line_start, 7);
    assert_eq!(item.extension_method.line_start, 2);
    assert!(item.signature_differences.is_empty());
    assert!(item.export_difference.is_none());
}

#[test]
fn missing_parameter_is_a_signature_mismatch() {
    let report = report();
    let item = report
        .intercepts
        .iter()
        .find(|item| item.target == "Рассчитать")
        .unwrap();
    assert_eq!(item.status, "signature_mismatch");
    assert!(item
        .signature_differences
        .iter()
        .any(|difference| difference.kind == "parameter_count"));
    assert_eq!(
        item.base_method.as_ref().unwrap().signature,
        "(Знач Документ, Период = Неопределено)"
    );
    assert_eq!(item.extension_method.signature, "(Знач Документ)");
}

#[test]
fn instead_reports_source_difference_without_demanding_a_fix() {
    let report = report();
    let item = report
        .intercepts
        .iter()
        .find(|item| item.target == "Скопированная")
        .unwrap();
    assert_eq!(item.status, "review_required");
    let comparison = item.source_comparison.as_ref().unwrap();
    assert!(comparison.changed);
    assert_ne!(comparison.base_sha256, comparison.extension_sha256);
    assert!(comparison.diff.contains("Заимствованный код отличается"));
    assert!(item
        .reasons
        .iter()
        .any(|reason| reason.contains("не доказывает необходимость исправления")));
}

#[test]
fn change_and_validate_detects_by_value_difference() {
    let report = report();
    let item = report
        .intercepts
        .iter()
        .find(|item| item.target == "Контроль")
        .unwrap();
    assert_eq!(item.status, "signature_mismatch");
    assert!(item
        .signature_differences
        .iter()
        .any(
            |difference| difference.kind == "parameter_by_value" && difference.position == Some(1)
        ));
}

#[test]
fn two_extensions_produce_review_without_execution_order() {
    let report = report();
    let warning = report
        .warnings
        .iter()
        .find(|warning| warning.kind == "multiple_intercepts" && warning.target == "Записать")
        .unwrap();
    assert_eq!(warning.extensions, vec!["Compatible", "Review"]);
    assert_eq!(warning.module, "Ext/Module.bsl");
    assert!(warning
        .message
        .contains("порядок применения не определяется"));
}

#[test]
fn parameter_parser_preserves_strings_defaults_and_val() {
    let parsed = bsl_extension::intercept_audit::parse_parameter_source(
        "(Знач Первый, Второй = \"а,б\", Третий = -(1)) Экспорт",
    )
    .unwrap();
    assert_eq!(parsed.len(), 3);
    assert!(parsed[0].by_value);
    assert!(!parsed[1].by_value);
    assert_eq!(parsed[1].default_value.as_deref(), Some("\"а,б\""));
    assert_eq!(parsed[2].default_value.as_deref(), Some("-(1)"));
}

#[test]
fn parameter_comparison_detects_order_but_not_identifier_case() {
    let base =
        bsl_extension::intercept_audit::parse_parameter_source("(Знач Первый, Второй)").unwrap();
    let reordered =
        bsl_extension::intercept_audit::parse_parameter_source("(Знач Второй, Первый)").unwrap();
    let differences = bsl_extension::intercept_audit::compare_parameters(&base, &reordered);
    assert_eq!(
        differences
            .iter()
            .filter(|difference| difference.kind == "parameter_order")
            .map(|difference| difference.position)
            .collect::<Vec<_>>(),
        vec![Some(1), Some(2)]
    );

    let same_with_other_case =
        bsl_extension::intercept_audit::parse_parameter_source("(ЗНАЧ пЕРВЫЙ, вТОРОЙ)").unwrap();
    assert!(
        bsl_extension::intercept_audit::compare_parameters(&base, &same_with_other_case).is_empty()
    );
}

#[test]
fn default_value_difference_is_visible_for_manual_review() {
    let base =
        bsl_extension::intercept_audit::parse_parameter_source("(Период = Неопределено)").unwrap();
    let extension =
        bsl_extension::intercept_audit::parse_parameter_source("(Период = Дата(2026, 1, 1))")
            .unwrap();
    let differences = bsl_extension::intercept_audit::compare_parameters(&base, &extension);
    assert_eq!(differences.len(), 1);
    assert_eq!(differences[0].kind, "parameter_default");
}

fn write_module(root: &std::path::Path, path: &str, text: &str) {
    let path = root.join(path);
    std::fs::create_dir_all(path.parent().unwrap()).unwrap();
    std::fs::write(path, text).unwrap();
}

fn temp_report(base: &std::path::Path, extension: &std::path::Path) -> bsl_extension::intercept_audit::AuditReport {
    audit(&AuditOptions {
        base: base.to_path_buf(),
        extensions: vec![ExtensionInput { name: "Patch".into(), root: extension.to_path_buf() }],
    }).unwrap()
}

#[test]
fn form_and_command_targets_do_not_cross_module_boundaries() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base");
    let ext = dir.path().join("ext");
    let f1 = "Documents/Док/Forms/Первая/Ext/Form/Module.bsl";
    let f2 = "Documents/Док/Forms/Вторая/Ext/Form/Module.bsl";
    let c1 = "Documents/Док/Commands/Первая/Ext/CommandModule.bsl";
    let c2 = "Documents/Док/Commands/Вторая/Ext/CommandModule.bsl";
    let method = "Процедура Цель(Парам)\nКонецПроцедуры\n";
    let other = "Процедура Другая()\nКонецПроцедуры\n";
    let intercept = "&После(\"Цель\")\nПроцедура Расш_Цель(Парам)\nКонецПроцедуры\n";
    write_module(&base, f1, other);
    write_module(&base, f2, method);
    write_module(&base, c1, other);
    write_module(&base, c2, method);
    write_module(&ext, f1, intercept);
    write_module(&ext, c1, intercept);
    let report = temp_report(&base, &ext);
    assert_eq!(report.intercepts.len(), 2);
    assert!(report.intercepts.iter().all(|item| item.status == "review_required" && item.base_method.is_none()));
    write_module(&base, f1, method);
    write_module(&base, c1, method);
    let report = temp_report(&base, &ext);
    assert_eq!(report.intercepts.len(), 2);
    for item in &report.intercepts {
        assert_eq!(item.status, "compatible", "{item:#?}");
        assert_eq!(item.base_method.as_ref().unwrap().path, item.extension_method.path);
        assert!(item.module.contains("Первая"));
    }
}

#[test]
fn default_whitespace_inside_literals_is_not_collapsed() {
    use bsl_extension::intercept_audit::{compare_parameters, parse_parameter_source};
    let a = parse_parameter_source("(Парам = \"а  б\"\"в\")").unwrap();
    let b = parse_parameter_source("(Парам = \"а б\"\"в\")").unwrap();
    assert_eq!(compare_parameters(&a, &b)[0].kind, "parameter_default");
}

#[test]
fn stacked_annotation_has_exact_source_coordinates_and_export_quote() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base");
    let ext = dir.path().join("ext");
    let path = "Documents/Док/Forms/Первая/Ext/Form/Module.bsl";
    write_module(&base, path, "Процедура Цель(Парам) Экспорт\nКонецПроцедуры\n");
    write_module(&ext, path, "&После(\"Цель\")\n&НаСервере\nПроцедура Расш_Цель(Парам) Экспорт\n    Сообщить(Парам);\nКонецПроцедуры\n");
    let report = temp_report(&base, &ext);
    assert_eq!(report.intercepts.len(), 1, "{report:#?}");
    let item = &report.intercepts[0];
    assert_eq!(item.annotation, "&После(\"Цель\")");
    assert_eq!(item.annotation_line, 1);
    assert_eq!(item.extension_method.quote, "Процедура Расш_Цель(Парам) Экспорт");
    assert_eq!(item.extension_method.quote_line_start, 3);
    assert_eq!(item.extension_method.quote_line_end, 3);
    assert_eq!(item.extension_method.line_end, 5);
}

#[test]
fn malformed_or_binary_modules_are_explicitly_incomplete() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base");
    let ext = dir.path().join("ext");
    let path = "CommonModules/Общий/Ext/Module.bsl";
    write_module(&base, path, "\0не исходный BSL");
    write_module(&ext, path, "&После(\"Цель\")\nПроцедура Расш_Цель()\nКонецПроцедуры\n");
    write_module(&ext, "CommonModules/Битый/Ext/Module.bsl", "Процедура Битая(\n");
    let report = temp_report(&base, &ext);
    assert!(!report.complete);
    assert_eq!(report.intercepts.len(), 1);
    assert_eq!(report.intercepts[0].status, "review_required");
    assert!(report.intercepts[0].reasons.iter().any(|r| r.contains("base_module_incomplete")));
    let json = serde_json::to_value(&report).unwrap();
    assert!(json["coverage"][0]["issues"].as_array().unwrap().iter().any(|issue| issue["kind"] == "parse_failed"));
    assert!(json["coverage"][1]["issues"].as_array().unwrap().iter().any(|issue| issue["kind"] == "parse_failed"));
}

#[test]
fn empty_export_is_not_complete_and_symlinks_are_not_scanned() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base");
    let ext = dir.path().join("ext");
    std::fs::create_dir(&base).unwrap();
    std::fs::create_dir(&ext).unwrap();
    let report = temp_report(&base, &ext);
    assert!(!report.complete);
    #[cfg(unix)]
    {
        use std::os::unix::fs::symlink;
        let outside = dir.path().join("outside.bsl");
        std::fs::write(&outside, "&После(\"Цель\")\nПроцедура П()\nКонецПроцедуры").unwrap();
        symlink(&outside, ext.join("linked.bsl")).unwrap();
        let report = temp_report(&base, &ext);
        assert!(!report.complete);
        let json = serde_json::to_value(&report).unwrap();
        assert!(json["coverage"][1]["issues"].as_array().unwrap().iter().any(|issue| issue["kind"] == "link_skipped"));
        assert!(report.intercepts.is_empty());
    }
}

#[test]
fn instead_compares_inline_statements_after_signature() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base");
    let ext = dir.path().join("ext");
    let path = "CommonModules/Общий/Ext/Module.bsl";
    write_module(&base, path, "Процедура Цель() Сообщить(1);\nКонецПроцедуры\n");
    write_module(&ext, path, "&Вместо(\"Цель\")\nПроцедура Расш_Цель() Сообщить(2);\nКонецПроцедуры\n");
    let report = temp_report(&base, &ext);
    assert_eq!(report.intercepts.len(), 1, "{report:#?}");
    let item = &report.intercepts[0];
    assert_eq!(item.status, "review_required");
    let comparison = item.source_comparison.as_ref().unwrap();
    assert!(comparison.changed);
    assert!(comparison.diff.contains("Сообщить(2)"));
}

#[test]
fn export_only_difference_is_review_required_for_each_annotation() {
    let cases = [
        ("before", "&Перед(\"Цель\")"),
        ("after", "&После(\"Цель\")"),
        ("around", "&Вместо(\"Цель\")"),
        ("change", "&ИзменениеИКонтроль(\"Цель\")"),
    ];
    for (name, annotation) in cases {
        let dir = tempfile::tempdir().unwrap();
        let base = dir.path().join("base");
        let ext = dir.path().join("ext");
        let path = "CommonModules/Общий/Ext/Module.bsl";
        write_module(
            &base,
            path,
            "Процедура Цель(Парам) Экспорт\n    Сообщить(Парам);\nКонецПроцедуры\n",
        );
        write_module(
            &ext,
            path,
            &format!(
                "{annotation}\nПроцедура Расш_Цель(Парам)\n    Сообщить(Парам);\nКонецПроцедуры\n"
            ),
        );
        let report = temp_report(&base, &ext);
        assert_eq!(report.intercepts.len(), 1, "{name}: {report:#?}");
        let item = &report.intercepts[0];
        assert_eq!(item.status, "review_required", "{name}: {item:#?}");
        assert!(
            item.signature_differences.is_empty(),
            "{name}: export must not be a signature difference: {item:#?}"
        );
        assert!(
            item.reasons
                .iter()
                .any(|reason| reason.starts_with("export_difference:")),
            "{name}: {item:#?}"
        );
        assert!(
            !item
                .reasons
                .iter()
                .any(|reason| reason.contains("signature_mismatch")),
            "{name}: {item:#?}"
        );
        let difference = item
            .export_difference
            .as_ref()
            .unwrap_or_else(|| panic!("{name}: {item:#?}"));
        assert!(difference.base, "{name}: {item:#?}");
        assert!(!difference.extension, "{name}: {item:#?}");
    }
}

#[test]
fn export_difference_is_symmetric_when_only_extension_is_exported() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base");
    let ext = dir.path().join("ext");
    let path = "CommonModules/Общий/Ext/Module.bsl";
    write_module(&base, path, "Процедура Цель(Парам)\nКонецПроцедуры\n");
    write_module(
        &ext,
        path,
        "&После(\"Цель\")\nПроцедура Расш_Цель(Парам) Экспорт\nКонецПроцедуры\n",
    );
    let report = temp_report(&base, &ext);
    assert_eq!(report.intercepts.len(), 1, "{report:#?}");
    let item = &report.intercepts[0];
    assert_eq!(item.status, "review_required", "{item:#?}");
    assert!(item.signature_differences.is_empty(), "{item:#?}");
    assert!(
        item.reasons
            .iter()
            .any(|reason| reason.starts_with("export_difference:")),
        "{item:#?}"
    );
    let difference = item.export_difference.as_ref().unwrap();
    assert!(!difference.base, "{item:#?}");
    assert!(difference.extension, "{item:#?}");
}

#[test]
fn export_difference_with_parameter_count_stays_signature_mismatch() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base");
    let ext = dir.path().join("ext");
    let path = "CommonModules/Общий/Ext/Module.bsl";
    write_module(
        &base,
        path,
        "Процедура Цель(Парам1, Парам2) Экспорт\nКонецПроцедуры\n",
    );
    write_module(
        &ext,
        path,
        "&После(\"Цель\")\nПроцедура Расш_Цель(Парам1)\nКонецПроцедуры\n",
    );
    let report = temp_report(&base, &ext);
    assert_eq!(report.intercepts.len(), 1, "{report:#?}");
    let item = &report.intercepts[0];
    assert_eq!(item.status, "signature_mismatch", "{item:#?}");
    let kinds: Vec<&str> = item
        .signature_differences
        .iter()
        .map(|difference| difference.kind.as_str())
        .collect();
    assert_eq!(kinds, vec!["parameter_count"], "{item:#?}");
    assert!(
        item.reasons
            .iter()
            .any(|reason| reason.starts_with("export_difference:")),
        "{item:#?}"
    );
    let difference = item.export_difference.as_ref().unwrap();
    assert!(difference.base, "{item:#?}");
    assert!(!difference.extension, "{item:#?}");
}

#[test]
fn export_difference_with_method_kind_stays_signature_mismatch() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base");
    let ext = dir.path().join("ext");
    let path = "CommonModules/Общий/Ext/Module.bsl";
    write_module(
        &base,
        path,
        "Процедура Цель(Парам) Экспорт\nКонецПроцедуры\n",
    );
    write_module(
        &ext,
        path,
        "&После(\"Цель\")\nФункция Расш_Цель(Парам)\nКонецФункции\n",
    );
    let report = temp_report(&base, &ext);
    assert_eq!(report.intercepts.len(), 1, "{report:#?}");
    let item = &report.intercepts[0];
    assert_eq!(item.status, "signature_mismatch", "{item:#?}");
    let kinds: Vec<&str> = item
        .signature_differences
        .iter()
        .map(|difference| difference.kind.as_str())
        .collect();
    assert_eq!(kinds, vec!["method_kind"], "{item:#?}");
    assert!(item.export_difference.is_some(), "{item:#?}");
}

#[test]
fn compilation_scope_difference_stays_signature_mismatch_but_export_is_separate() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base");
    let ext = dir.path().join("ext");
    let path = "Documents/Док/Forms/Первая/Ext/Form/Module.bsl";
    write_module(&base, path, "&НаКлиенте\nПроцедура Цель(Парам) Экспорт\nКонецПроцедуры\n");
    write_module(&ext, path, "&После(\"Цель\")\n&НаСервере\nПроцедура Расш_Цель(Парам)\nКонецПроцедуры\n");
    let report = temp_report(&base, &ext);
    assert_eq!(report.intercepts.len(), 1, "{report:#?}");
    let item = &report.intercepts[0];
    assert_eq!(item.status, "signature_mismatch", "{item:#?}");
    let kinds: Vec<&str> = item
        .signature_differences
        .iter()
        .map(|difference| difference.kind.as_str())
        .collect();
    assert_eq!(kinds, vec!["compilation_scope"], "{item:#?}");
    let difference = item.export_difference.as_ref().unwrap();
    assert!(difference.base, "{item:#?}");
    assert!(!difference.extension, "{item:#?}");
}

#[test]
fn compilation_scope_difference_alone_stays_signature_mismatch() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base");
    let ext = dir.path().join("ext");
    let path = "Documents/Док/Forms/Первая/Ext/Form/Module.bsl";
    write_module(&base, path, "&НаКлиенте\nПроцедура Цель(Парам) Экспорт\nКонецПроцедуры\n");
    write_module(&ext, path, "&После(\"Цель\")\n&НаСервере\nПроцедура Расш_Цель(Парам) Экспорт\nКонецПроцедуры\n");
    let report = temp_report(&base, &ext);
    assert_eq!(report.intercepts.len(), 1, "{report:#?}");
    let item = &report.intercepts[0];
    assert_eq!(item.status, "signature_mismatch", "{item:#?}");
    assert_eq!(item.signature_differences.len(), 1, "{item:#?}");
    assert_eq!(item.signature_differences[0].kind, "compilation_scope");
    assert!(item.export_difference.is_none(), "{item:#?}");
}

#[test]
fn one_sided_compilation_scope_is_unknown_and_requires_review() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base");
    let ext = dir.path().join("ext");
    let path = "Documents/Док/Forms/Первая/Ext/Form/Module.bsl";
    write_module(&base, path, "&НаКлиенте\nПроцедура Цель(Парам) Экспорт\nКонецПроцедуры\n");
    write_module(&ext, path, "&После(\"Цель\")\nПроцедура Расш_Цель(Парам) Экспорт\nКонецПроцедуры\n");
    let report = temp_report(&base, &ext);
    assert_eq!(report.intercepts.len(), 1, "{report:#?}");
    let item = &report.intercepts[0];
    assert_eq!(item.status, "review_required", "{item:#?}");
    assert!(item.signature_differences.is_empty(), "{item:#?}");
    assert!(
        item.reasons
            .iter()
            .any(|reason| reason.starts_with("compilation_scope_unverified:")),
        "{item:#?}"
    );
    assert!(item.export_difference.is_none(), "{item:#?}");
}

#[test]
fn p1_change_and_validate_body_mismatch_is_not_compatible() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base");
    let ext = dir.path().join("ext");
    let path = "CommonModules/Общий/Ext/Module.bsl";
    write_module(&base, path, "Процедура Цель() Экспорт\n    Сообщить(1);\nКонецПроцедуры\n");
    write_module(&ext, path, "&ИзменениеИКонтроль(\"Цель\")\nПроцедура Расш_Цель() Экспорт\n    Сообщить(999);\nКонецПроцедуры\n");
    let report = temp_report(&base, &ext);
    assert_eq!(report.intercepts.len(), 1, "{report:#?}");
    let item = &report.intercepts[0];
    assert_eq!(item.status, "review_required", "{item:#?}");
    assert!(item.reasons.iter().any(|r| r.contains("change_and_validate")), "{item:#?}");
    assert!(item.source_comparison.as_ref().is_some_and(|c| c.changed), "{item:#?}");
}

#[test]
fn p1_change_and_validate_with_marked_insertion_can_be_compatible() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base");
    let ext = dir.path().join("ext");
    let path = "CommonModules/Общий/Ext/Module.bsl";
    write_module(&base, path, "Процедура Цель() Экспорт\n    Сообщить(1);\nКонецПроцедуры\n");
    write_module(&ext, path, "&ИзменениеИКонтроль(\"Цель\")\nПроцедура Расш_Цель() Экспорт\n    Сообщить(1);\n#Вставка\n    Сообщить(2);\n#КонецВставки\nКонецПроцедуры\n");
    let report = temp_report(&base, &ext);
    assert_eq!(report.intercepts.len(), 1, "{report:#?}");
    assert_eq!(report.intercepts[0].status, "compatible", "{:#?}", report.intercepts[0]);
}

#[test]
fn p1_deleted_block_with_broken_string_does_not_fail_whole_module() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base");
    let ext = dir.path().join("ext");
    let path = "CommonModules/Общий/Ext/Module.bsl";
    write_module(&base, path, "Процедура Цель() Экспорт\n    Текст = \"начало\n    |продолжение\";\nКонецПроцедуры\n");
    write_module(&ext, path, "&ИзменениеИКонтроль(\"Цель\")\nПроцедура Расш_Цель() Экспорт\n#Удаление\n    Текст = \"начало\n#КонецУдаления\n#Вставка\n    Текст = \"начало изменено\n#КонецВставки\n    |продолжение\";\nКонецПроцедуры\n");
    let report = temp_report(&base, &ext);
    assert_eq!(report.intercepts.len(), 1, "{report:#?}");
    assert!(report.complete, "{report:#?}");
    assert_eq!(report.intercepts[0].status, "compatible", "{:#?}", report.intercepts[0]);
}

#[test]
fn export_difference_is_an_additive_json_diagnostic() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base");
    let ext = dir.path().join("ext");
    let path = "CommonModules/Общий/Ext/Module.bsl";
    write_module(&base, path, "Процедура Цель(Парам) Экспорт\nКонецПроцедуры\n");
    write_module(&ext, path, "&После(\"Цель\")\nПроцедура Расш_Цель(Парам)\nКонецПроцедуры\n");
    let report = temp_report(&base, &ext);
    assert_eq!(report.schema_version, "extension-intercept-audit/v1");
    assert_eq!(report.intercepts.len(), 1, "{report:#?}");

    let json = serde_json::to_value(&report).unwrap();
    let item = &json["intercepts"][0];
    assert_eq!(item["status"], "review_required", "{item:#?}");
    assert_eq!(item["export_difference"]["base"], true, "{item:#?}");
    assert_eq!(item["export_difference"]["extension"], false, "{item:#?}");
    assert!(
        item["signature_differences"].as_array().unwrap().is_empty(),
        "{item:#?}"
    );
    assert!(item["reasons"].as_array().unwrap().iter().any(|reason| {
        reason
            .as_str()
            .is_some_and(|reason| reason.starts_with("export_difference:"))
    }));
    for key in ["owner", "module", "target", "extension_method", "base_method"] {
        assert!(item.get(key).is_some(), "missing additive-contract key {key}: {item:#?}");
    }
}
