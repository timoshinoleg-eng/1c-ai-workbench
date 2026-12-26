# Приёмка платного пилота

## Объём

Один документ, один зафиксированный срез, один `findings.json` и один новый отчёт ссылок. В репозитории используется только публичная синтетика; клиентская выгрузка, HP и Windows Cloud не проверялись.

```powershell
python scripts\32_profile_to_module_map.py .\get_object_profile.stdio.json --output .\module-map.json
python scripts\31_check_passport_links.py .\findings.json --export-root .\export --manifest .\citation-files.json --module-map .\module-map.json --output .\link-check.json
```

Первая команда принимает полный сохранённый JSON-RPC `tools/call` из #23 и использует общий разбор `result.content[0].text` / `structuredContent` из `30_import_passport_draft.py`. Она сохраняет всех кандидатов `modules`, не выбирая владельца. Сквозной пример: [сохранённый профиль](../tests/fixtures/passport-mcp/get_object_profile.stdio.json) → новая карта → [проверка публичной цитаты](../tests/test_passport_links.py). У `ext/Documents/ПриходТоваров/Ext/ManagerModule.bsl` два владельца, поэтому результат — `owner.status=ambiguous`. Без `--module-map` результат — `not_checked`, не `match`.

Вторая команда создаёт только новый отчёт. Она не меняет `findings.json`, существующий отчёт, `status`, `provenance` или `kind` и не подтверждает смысл находки. На POSIX новый отчёт создаётся с запрошенным режимом `0600` (umask может ужесточить права). На Windows доступ определяется разрешениями папки; ACL не проверялись.

## Критерии приёмки

1. Отчёт содержит каждую находку по `id`; входной файл не изменён.
2. Для каждой находки, которую инженер намерен подтвердить, получены `text.status=match`, `files.status=match` и `owner.status=match`.
3. `lines_mismatch`, `ambiguous_quote`, `content_mismatch`, `file_not_found`, `needs_local_review`, `invalid_reference`, `not_checked`, `not_listed`, `not_found`, `mismatch` и `ambiguous` не скрыты, а разобраны до приёмки.
4. `scope.whole_export_verified=false` сохранён: манифест подтверждает только перечисленные цитируемые файлы, не всю выгрузку.
5. Повторный запуск с тем же `--output` отклонён; прежний отчёт и входной JSON сохранены байтово.

Публичный пример: [findings](../tests/fixtures/document-passport/prihod-tovara.findings.json), [манифест](../tests/fixtures/document-passport/citation-files.json), [карта](../tests/fixtures/document-passport/module-map.json), [отчёт](../tests/fixtures/document-passport/prihod-tovara.link-check.json).

## Что проверяет программа

- безопасное фактическое разрешение `path` внутри `--export-root`, включая Windows junction;
- совпадение `quote` с `line_start`–`line_end`;
- единственный найденный другой диапазон без автоматической правки;
- SHA-256 перечисленных файлов из отдельного манифеста;
- соответствие `owner` и `extension_name` единственному кандидату карты модулей.

Одиночный CR и смешанные CRLF/LF получают `needs_local_review`: нумерация Конфигуратора автоматически не определяется.

## Что проверяет инженер

- действительно ли цитата доказывает `direct_write` или лишь `register_declaration`;
- смысл владельца «база/расширение», процедуры и регистра;
- динамические вызовы, закрытые модули, пробелы источников и шаги в Конфигураторе;
- поведение на копии конфигурации, если такая проверка согласована отдельно.

Программа не исполняет код 1С и не превращает совпавшую цитату в верный вывод. Эти критерии не обещают цену, срок, продажи или подтверждённые 30% экономии.
