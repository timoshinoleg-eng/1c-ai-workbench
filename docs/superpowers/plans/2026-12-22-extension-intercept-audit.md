# Extension Intercept Audit Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Добавить автономную read-only проверку сигнатур перехватов расширений 1С с доказательным текстовым и JSON-отчётом.

**Architecture:** Подкоманда `bsl-indexer audit-intercepts` делегируется в `bsl-extension`. Аудит читает исходники через существующий `code_index_core::parser::bsl::BslParser`, определяет владельца через `terms::object_from_module_path`, сопоставляет методы по владельцу, относительному виду модуля и имени цели. Нового индекса, SQLite, сети и записи в исходные деревья нет.

**Tech Stack:** Rust stable, clap, serde/serde_json, tree-sitter через существующий `BslParser`, `std::fs`, `walkdir`.

## Global Constraints

- База: SHA `8d1c966d7e523e032cedcea461a966a5bf70019e`; ветка `feat/extension-intercept-audit-2026-12-22`.
- Не изменять `scripts/33_collect_passport_review.py`, подписки, UI, бенчмарк, `main` и установщик.
- CLI выполняется без сети, облачной модели и клиентских данных; источники открываются только для чтения.
- Неизвестное разрешение цели — `review_required`, а не ошибка исполнения; несовпадение объявленных параметров — `signature_mismatch`.
- Не утверждать порядок применения, исполнение кода или обязательность синхронизации тела `&Вместо`.

---

### Task 1: Модель аудита и сигнатуры

**Files:**

- Create: `tools/code-index-mcp/crates/bsl-extension/src/intercept_audit.rs`
- Test: модульные тесты в том же файле

**Interfaces:**

- Consumes: `ParsedFunction { name, line_start, line_end, args, body, override_type, override_target }`.
- Produces: `Parameter { name, by_value, default_value }`, `parse_parameters(&ParsedFunction)`, `compare_signatures(base, extension)`.

- [ ] **Step 1: Написать failing tests**

Проверить `parse_parameters` на `(Знач Первый, Второй = "а,б", Третий = -(1))`: три параметра, `by_value` только у первого, запятая внутри строки не делит список. Проверить `compare_signatures` на совпадении без учёта регистра, недостающем параметре, другом порядке и различии `Знач`.

- [ ] **Step 2: Запустить тест и убедиться в FAIL**

Run: `cargo test -p bsl-extension intercept_audit --no-fail-fast`
Expected: FAIL до появления модуля/реализации.

- [ ] **Step 3: Реализовать модель и сравнение**

`parse_parameters` получает `args` из AST, удаляет внешние скобки и суффикс `Экспорт`, затем делит только запятыми на глубине ноль вне строк. Каждый параметр сохраняет исходное имя, нормализованное имя для сравнения, признак `Знач`/`Val` и текст значения по умолчанию. Сравнение возвращает структурированные причины `parameter_count`, `parameter_order`, `parameter_by_value`, `parameter_default`; имена сравниваются регистронезависимо.

- [ ] **Step 4: Запустить тесты**

Run: `cargo test -p bsl-extension intercept_audit --no-fail-fast`
Expected: PASS.

### Task 2: Read-only обход и сопоставление владельцев

**Files:**

- Modify: `tools/code-index-mcp/crates/bsl-extension/src/intercept_audit.rs`
- Create: `tools/code-index-mcp/crates/bsl-extension/tests/intercept_audit_cli.rs`
- Create: `tests/fixtures/extension-intercepts/base/**`
- Create: `tests/fixtures/extension-intercepts/extensions/Compatible/**`
- Create: `tests/fixtures/extension-intercepts/extensions/Review/**`

**Interfaces:**

- Consumes: `BslParser::parse`, `object_from_module_path`, `AuditArgs { base, extension, json }`.
- Produces: `audit(AuditArgs) -> Result<AuditReport>`; записи содержат owner, target, оба пути/диапазона, цитаты, сигнатуры, статус и причины.

- [ ] **Step 1: Создать фикстуру и failing integration tests**

В `CommonModules/Общий/Ext/Module.bsl` базы объявить целевые методы, в `Catalogs/Другой/Ext/ObjectModule.bsl` — одноимённый метод с другой сигнатурой. Расширения содержат совместимый `&Перед`, `&После` без параметра, `&Вместо` с изменённым телом, `&ИзменениеИКонтроль`, второй перехват той же цели, а также комментарий и строку с текстом аннотации. Тесты вызывают `audit` и проверяют число реальных перехватов, отсутствие подмены владельца одноимённым методом, статусы и наличие group review для двух расширений.

- [ ] **Step 2: Запустить integration tests и убедиться в FAIL**

Run: `cargo test -p bsl-extension --test intercept_audit_cli --no-fail-fast`
Expected: FAIL до реализации обхода.

- [ ] **Step 3: Реализовать аудит**

Для каждого `.bsl` использовать существующий AST-парсер. Ключ модуля включает owner и относительный суффикс (`Ext/Module.bsl`, `Ext/ObjectModule.bsl`, форму), поэтому одноимённые методы другого объекта не участвуют. Если в базовом модуле нет цели, запись получает `review_required/base_target_not_found`. Неоднозначные цели также получают `review_required`. Для `&Вместо` сравнивать нормализованные тела без заголовка и завершения метода; при различии добавить `source_changed`, SHA-256 и unified diff, не меняя вывод на «исправление обязательно». После обхода сгруппировать перехваты по `(owner, module, target)` и добавить review о множественных перехватах без порядка.

- [ ] **Step 4: Запустить integration tests**

Run: `cargo test -p bsl-extension --test intercept_audit_cli --no-fail-fast`
Expected: PASS.

### Task 3: CLI, инструкция и доказательный отчёт

**Files:**

- Modify: `tools/code-index-mcp/crates/bsl-extension/src/lib.rs`
- Modify: `tools/code-index-mcp/crates/bsl-indexer/src/main.rs`
- Modify: `tools/code-index-mcp/crates/bsl-extension/src/intercept_audit.rs`
- Create: `docs/EXTENSION_INTERCEPT_AUDIT.md`
- Test: `tools/code-index-mcp/crates/bsl-extension/tests/intercept_audit_cli.rs`
- Test: `tools/code-index-mcp/crates/bsl-indexer/tests/intercept_audit_command.rs`

**Interfaces:**

- Consumes: `audit(AuditOptions)`.
- Produces: `run_cli(Vec<String>) -> Result<()>`; команда `bsl-indexer audit-intercepts --base DIR --extension NAME=DIR [--extension NAME=DIR ...] [--json]`.

- [ ] **Step 1: Добавить failing CLI test**

Через `std::process::Command` и `CARGO_BIN_EXE_bsl-indexer` проверить JSON-вывод, код возврата `0`, отсутствие `.code-index` и изменений файлов фикстуры. Отдельно проверить текстовые поля файла, процедуры, строк, базовой/расширенной сигнатуры и причины.

- [ ] **Step 2: Запустить CLI test и убедиться в FAIL**

Run: `cargo test -p bsl-indexer --test intercept_audit_command --no-fail-fast`
Expected: FAIL, потому что подкоманда ещё не зарегистрирована.

- [ ] **Step 3: Подключить CLI и форматтеры**

Добавить `audit-intercepts` в существующий список BSL-подкоманд. Текстовый formatter печатает каждую запись и group warning; JSON formatter использует `serde_json::to_string_pretty`. Findings не являются ошибкой запуска, поэтому успешный read-only анализ возвращает `0`; ошибки аргументов/чтения остаются ошибками.

- [ ] **Step 4: Написать инструкцию и границы**

В `docs/EXTENSION_INTERCEPT_AUDIT.md` зафиксировать точные команды сборки, тестов и запуска фикстуры; статусы; смысл source diff; невозможность по одному срезу определить активность/безопасность расширений, порядок, фактическое исполнение, применяемость к версии платформы, runtime-типы/права/данные, результат `ПродолжитьВызов`, компиляцию и прикладную корректность.

- [ ] **Step 5: Полная проверка и фиксация**

Run: `cargo fmt --all -- --check`, `cargo clippy --all-targets -- -D clippy::correctness -D clippy::suspicious -D clippy::perf -A clippy::result_large_err -A clippy::large_enum_variant`, `cargo test --all --no-fail-fast`.
Expected: PASS; затем сохранить фактический отчёт фикстуры в описании PR, проверить diff на запрещённые пути, запушить ветку и создать один draft PR с базой `integration/passport-evidence-offline-2026-12-22`.
