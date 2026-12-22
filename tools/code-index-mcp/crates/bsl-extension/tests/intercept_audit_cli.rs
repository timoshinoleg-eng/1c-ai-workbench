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
