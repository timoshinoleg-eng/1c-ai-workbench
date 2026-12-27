# Регрессия подписок документов через DefinedType

Дата снимка: 2026-12-22. Все метаданные и MCP-ответы синтетические и публичные.
Проверяется путь `raw MCP → findings.json → review.md`, а не смысл BSL и не
полнота конфигурации.

## База и фактический результат

- База: #41, SHA `8d1c966d7e523e032cedcea461a966a5bf70019e`.
- RED опубликован коммитом `e699e878b91944dca4b8f2188d071f1c81e5f6e0`.
- Исправление опубликовано коммитом `809d0db21611496c393efcd3cf9f56ed5e9e8b1d`.
- Draft PR: #43, ветка `fix/defined-type-subscriptions-2026-12-22`.

До исправления общий набор дал **1 failed, 56 passed**. Новый тест
`test_defined_type_subscription_saved_mcp_replay` нашёл только прямой переход
`ПроверкаПрямогоДокумента`; три перехода через `DefinedType` были отброшены.
После исправления и добавления негативных сценариев: **58 passed**.

## Фикстура и контракт

`tests/fixtures/passport-review-defined-type/` содержит Configurator XML:
целевой документ входит в определяемый тип, чужой не входит. Есть прямая
подписка, вложенный тип, неразрешённый тип, расширение с отдельным владельцем и
два разных обработчика. `tests/fixtures/passport-review-defined-type-edt/`
содержит соответствующую минимальную EDT `.mdo`-фикстуру. EDT и Configurator
не прогонялись через живой индексатор в этом исправлении.

`tests/fixtures/passport-review-defined-type-mcp/` — сохранённые ответы, а не
результат нового live-запуска. В ответе подписок четыре доказанных индексом
совпадения и предупреждение о неразрешённом типе; `complete=false` сохраняется
в ограничениях результата. Сценарий имеет отдельно подготовленный
`mcp-requests.json` с `origin: synthetic-fixture`: точный документ, JSON-RPC id
и SHA-256 исходных байтов. Без такого sidecar переходы DefinedType отбрасываются;
при подмене ответа или запроса отбрасываются все переходы. Это проверка
согласованности синтетического replay, не подтверждение живого MCP.

По исходникам `Regsorm/code-index-mcp` тега `v1.21.2`, членство во вложенных
определяемых типах разрешает индексатор с учётом владельца. Успешная строка
содержит `matches_source=true`, `matched_via=defined_type`, `matched_source` и
согласованное `defined_type`. Collector не вычисляет членство по XML повторно и
не принимает неизвестный тип за совпадение:

- https://github.com/Regsorm/code-index-mcp/blob/v1.21.2/crates/bsl-extension/src/tools/get_event_subscriptions.rs
- https://github.com/Regsorm/code-index-mcp/blob/v1.21.2/crates/bsl-extension/src/tools/subscription_sources.rs

Старый пример Workbench 0.45.0 (#25) не предоставлял эти инструменты при первом
`tools/list`, но в последующих сборках #31/#39 исправленный daemon/stdio
зарегистрировал оба инструмента. Встроенный контракт 0.45.0 не подтверждает
рекурсивный DefinedType. Версии не подменялись.

## Опубликованный replay

- `replay/raw/` — байтовые копии трёх входных MCP-ответов и синтетического sidecar;
- `replay/findings.json` — четыре перехода, все `draft`;
- `replay/review.md` — те же четыре перехода для ручной сверки;
- `replay/run.json` — `mode=saved-mcp`, `automatic_confirmations=0`,
  `subscription_request_binding=bound`.

Сохранены `ПроверкаВложенногоТипа`,
`ПроверкаДокументовОбработкаПроведенияДокумента`,
`ПроверкаПрямогоДокумента` и `ПроверкаРасширения`. Владелец последнего —
`extensions/Расш_Проверка`. Чужой и неразрешённый типы не стали находками.
Путей, цитат и диапазонов строк у переходов нет: исходный ответ их не содержит.

## Воспроизведение

Из корня репозитория, с Python 3.10+, в новый каталог `--output`:

```bash
python scripts/33_collect_passport_review.py \
  --document Document.ЦелевойДокумент \
  --export-root tests/fixtures/passport-review-defined-type \
  --saved-responses tests/fixtures/passport-review-defined-type-mcp \
  --snapshot-id defined-type-2026-12-22 \
  --snapshot-date 2026-12-22 \
  --output demo-showcase/passport-review/defined-type-2026-12-22/replay-new
```

Полный набор и негативные регрессии:

```bash
python -m pytest \
  tests/test_passport_links.py \
  tests/test_passport_import.py \
  tests/test_document_passport.py \
  tests/test_passport_review_materials.py \
  tests/test_passport_mcp_stdio.py -q
```

## Границы доказательства

- Live stdio: **NOT_RUN** — проверенный EXE в workspace отсутствует.
- Живая 1С и Конфигуратор: **NOT_RUN**.
- Непроверенные EXE не скачивались и не запускались; Defender не изменялся.
- Автоматический `confirmed` не устанавливался; цитаты и строки не выдумывались.
- Main, UI, установщик, провайдеры, реальные выгрузки и индексатор не изменялись.
