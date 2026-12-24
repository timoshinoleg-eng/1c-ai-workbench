use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

fn fixture() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../../..")
        .join("tests/fixtures/extension-intercepts")
}

fn command(json: bool) -> Command {
    let root = fixture();
    let mut command = Command::new(env!("CARGO_BIN_EXE_bsl-indexer"));
    command
        .arg("audit-intercepts")
        .arg("--base")
        .arg(root.join("base"))
        .arg("--extension")
        .arg(format!(
            "Compatible={}",
            root.join("extensions/Compatible").display()
        ))
        .arg("--extension")
        .arg(format!(
            "Review={}",
            root.join("extensions/Review").display()
        ));
    if json {
        command.arg("--json");
    }
    command
}

#[test]
fn json_command_is_read_only_and_returns_findings() {
    let root = fixture();
    let files = [
        root.join("base/CommonModules/Общий/Ext/Module.bsl"),
        root.join("base/Catalogs/Другой/Ext/ObjectModule.bsl"),
        root.join("extensions/Compatible/CommonModules/Общий/Ext/Module.bsl"),
        root.join("extensions/Review/CommonModules/Общий/Ext/Module.bsl"),
    ];
    let before: Vec<Vec<u8>> = files
        .iter()
        .map(|path| std::fs::read(path).unwrap())
        .collect();

    let output = command(true).output().unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let json: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(json["summary"]["intercepts"], 5);
    assert_eq!(json["summary"]["signature_mismatch"], 2);
    assert_eq!(json["summary"]["review_required"], 1);
    assert_eq!(json["summary"]["compatible"], 2);

    for (path, expected) in files.iter().zip(before) {
        assert_eq!(std::fs::read(path).unwrap(), expected, "{}", path.display());
    }
    assert!(!Path::new(&root).join(".code-index").exists());
}

#[test]
fn text_command_shows_procedure_lines_signatures_and_reason() {
    let output = command(false).output().unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let text = String::from_utf8(output.stdout).unwrap();
    assert!(text.contains("extensions/Review/CommonModules/Общий/Ext/Module.bsl"));
    assert!(text.contains("&После(\"Рассчитать\")"));
    assert!(text.contains("процедура/функция: Расш2_Рассчитать"));
    assert!(text.contains("строки: база 1-5; расширение 2-4; аннотация 1"));
    assert!(text.contains("база:      (Знач Документ, Период = Неопределено)"));
    assert!(text.contains("расширение: (Знач Документ)"));
    assert!(text.contains("цитата базы: Функция Рассчитать(Знач Документ, Период = Неопределено)"));
    assert!(text.contains("цитата расширения: Функция Расш2_Рассчитать(Знач Документ)"));
    assert!(text.contains("parameter_count"));
    assert!(text.contains("порядок применения не определяется"));
}

struct TempTree {
    root: PathBuf,
}

impl Drop for TempTree {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.root);
    }
}

fn temp_tree(label: &str) -> TempTree {
    let nonce = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let root = std::env::temp_dir().join(format!(
        "bsl-indexer-{label}-{}-{nonce}",
        std::process::id()
    ));
    std::fs::create_dir_all(&root).unwrap();
    TempTree { root }
}

fn write_module(root: &Path, relative: &str, text: &str) {
    let path = root.join(relative);
    std::fs::create_dir_all(path.parent().unwrap()).unwrap();
    std::fs::write(path, text).unwrap();
}

#[test]
fn json_cli_reports_export_only_difference_as_review_required() {
    let tree = temp_tree("export-difference");
    let base = tree.root.join("base");
    let ext = tree.root.join("ext");
    let module = "CommonModules/Общий/Ext/Module.bsl";
    write_module(
        &base,
        module,
        "Процедура Цель(Парам) Экспорт\nКонецПроцедуры\n",
    );
    write_module(
        &ext,
        module,
        "&После(\"Цель\")\nПроцедура Расш_Цель(Парам)\nКонецПроцедуры\n",
    );

    let extension_arg = format!("Patch={}", ext.display());
    let output = Command::new(env!("CARGO_BIN_EXE_bsl-indexer"))
        .arg("audit-intercepts")
        .arg("--base")
        .arg(&base)
        .arg("--extension")
        .arg(&extension_arg)
        .arg("--json")
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let json: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(json["summary"]["intercepts"], 1);
    assert_eq!(json["summary"]["review_required"], 1);
    assert_eq!(json["summary"]["signature_mismatch"], 0);
    assert_eq!(json["summary"]["compatible"], 0);
    let item = &json["intercepts"][0];
    assert_eq!(item["status"], "review_required", "{item:#?}");
    assert!(
        item["signature_differences"].as_array().unwrap().is_empty(),
        "{item:#?}"
    );
    assert_eq!(item["export_difference"]["base"], true, "{item:#?}");
    assert_eq!(item["export_difference"]["extension"], false, "{item:#?}");

    let text = Command::new(env!("CARGO_BIN_EXE_bsl-indexer"))
        .arg("audit-intercepts")
        .arg("--base")
        .arg(&base)
        .arg("--extension")
        .arg(&extension_arg)
        .output()
        .unwrap();
    assert!(
        text.status.success(),
        "{}",
        String::from_utf8_lossy(&text.stderr)
    );
    let text = String::from_utf8(text.stdout).unwrap();
    assert!(text.contains("[review_required]"), "{text}");
    assert!(text.contains("различие: export_difference"), "{text}");
    assert!(
        text.contains("проверка применимости на целевой версии"),
        "{text}"
    );
}
