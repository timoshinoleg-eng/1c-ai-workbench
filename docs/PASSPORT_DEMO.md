# Демо: от ответа MCP до паспорта документа

Воспроизводимый прогон на Ubuntu. Только синтетическая выгрузка
`tests/fixtures/passport-demo-dump`. Живой 1С нет. Импорт не ставит
`status confirmed`.

База ветки: коммит `062c8a8569932e5386049c4f5c028f3caf1efb8e` (черновик #23).
Индексатор нужного исходника: `tools/code-index-mcp` версии 0.45.0,
пин `a0869e71767207aafa18e9d6c6abaddfb0555589`.

## С чистого checkout

Нужны Python 3.10+ и Cargo, который умеет `edition2024`. На прогоне
2026-12-21 системный Cargo 1.83.0 сборку не начал: пакет `rmcp-macros`
1.3.0 требует эту возможность. Сборка прошла на rustc/cargo 1.100.1.

Ветка демо начинается от `062c8a8569932e5386049c4f5c028f3caf1efb8e`.
Берите HEAD демо-ветки: на базовом коммите ещё нет этой фикстуры и скрипта.

```bash
git checkout cursor/passport-mcp-demo-532c
rustup run stable cargo build --release -p bsl-indexer --manifest-path tools/code-index-mcp/Cargo.toml
python3 scripts/31_run_passport_demo.py \
  --binary tools/code-index-mcp/target/release/bsl-indexer \
  --binary-origin local-build-from-vendored-tools/code-index-mcp \
  --out /tmp/passport-demo-fresh
```

Скрипт копирует фикстуру во временное зеркало, поднимает изолированный
`daemon` и stdio MCP, вызывает `get_object_profile` и `grep_code`, сохраняет
JSON инструмента и печатает черновик. Каталог `--out` должен быть новым.

Опубликованный пример этого прогона: `demo-showcase/passport-mcp/`.

## Два сценария

1. Свежий MCP. Команда выше. Бинарник, SHA-256 и журнал пишутся в
   `provenance.json`.
2. Повтор по сохранённым ответам. Это отдельный сценарий: MCP не
   вызывается.

```bash
python3 scripts/30_import_passport_draft.py \
  --profile demo-showcase/passport-mcp/fresh/get_object_profile.tool.json \
  --grep-code demo-showcase/passport-mcp/fresh/grep_code.tool.json \
  --snapshot-id synthetic-passport-demo \
  --snapshot-date 2026-12-21 \
  --output /tmp/passport-demo-replay.findings.json
python3 scripts/29_render_document_passport.py \
  /tmp/passport-demo-replay.findings.json \
  --output /tmp/passport-demo-replay.passport.md
```

Сценарий демо, ручная сверка одной находки и таблица проверки лежат в
`demo-showcase/passport-mcp/`.
