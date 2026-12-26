# Паспорт документа

Локальная команда для тимлида: один документ 1С, Markdown из находок, которые
оператор уже проверил. Без LLM, без сети и без подключения к живой 1С.

```text
python scripts/29_render_document_passport.py path/to/findings.json --output passport.md
```

Без `--output` Markdown печатается в stdout. `--output` создаёт только новый файл:
если путь совпадает со входом или файл уже есть, команда завершается с ненулевым
кодом и не меняет ни одного байта. Готовый синтетический отчёт:
`tests/fixtures/document-passport/prihod-tovara.passport.md`.

Применение журнала экспертных решений поверх этого рендерера и проверки ссылок
описывает `docs/OPERATOR_PASSPORT.md`. Отдельная команда создаёт итоговый или
явно черновой паспорт и журнал применения, не меняя исходные артефакты.

Импорт черновика без ручного копирования строк — отдельная команда. Она читает
только локальные JSON и не ставит `status confirmed`:

```text
python scripts/30_import_passport_draft.py --profile get_object_profile.json --grep-code grep_code.json --snapshot-id synthetic-prihod-import --snapshot-date 2026-12-20 --output draft.findings.json
```

Из stdio сохраняется не вся строка JSON-RPC, а JSON инструмента. У `tools/call` он лежит в `result.content[0].text` (строка, её нужно разобрать). У `get_object_profile` то же значение уже объектом в `result.structuredContent`. У `grep_code` `structuredContent` нет. Сервер снимает `_meta` до выдачи клиенту, поэтому сохранённый объект — `{result: ...}` без `_meta`. Поля ответа не переписываются. Вся строка JSON-RPC импортёру не подходит: её `result` — конверт MCP (`content`, `isError`), а не ответ инструмента.

Это проверка формата на синтетике репозитория, не прогон живой 1С. Снимок stdio и команда — в тесте `tests/test_passport_mcp_stdio.py`.

Для проверки ссылок полный сохранённый JSON-RPC можно отдельно преобразовать в аргумент `--module-map`:

```text
python scripts/32_profile_to_module_map.py get_object_profile.stdio.json --output module-map.json
python scripts/31_check_passport_links.py findings.json --export-root export --module-map module-map.json --output link-check.json
```

Преобразователь использует общий разбор сохранённого envelope из `30_import_passport_draft.py` и сохраняет все записи `modules`. Два владельца одного `code_path` остаются `ambiguous`; без карты владелец имеет статус `not_checked`. Ни преобразование, ни проверка не меняют `status` (в том числе `confirmed`), `provenance` или `kind` во входных находках. На POSIX отчёт создаётся с запрошенным режимом `0600`; на Windows доступ определяется разрешениями папки, ACL не проверялись. Сквозной тест на публичной фикстуре #23: `tests/test_passport_links.py::test_saved_stdio_profile_to_map_to_public_link_check_cli`.

Контракт сверен по коду этой сборки, не по живой 1С. `get_object_profile`
описан в `tools/code-index-mcp/crates/bsl-extension/src/tools/get_object_profile.rs`
и заворачивается в `{result, _meta}` в `tools/mod.rs`. Фрагмент BSL и номер
строки даёт `grep_code`: `result.files` — путь и строки вида `N: текст`
(`tools/code-index-mcp/crates/code-index-core/src/mcp/tools.rs`,
`compact_text_matches`). Если `result.truncated` равен `true`, в пробелы
источников пишется одно предупреждение: список совпадений неполный.
На каждый относительный путь, которому в профиле не соответствует ровно один
модуль с `extension_name`, ставится одна пометка ручной сверки. Владелец при
этом не выбирается, разобранные цитаты не выбрасываются, `status confirmed`
не ставится. Инструмента `posting_map` в сборке нет. Регистр из
`writes_to_registers` остаётся объявлением без цитаты. Если у строки нет
владельца, диапазона или цитаты, импорт их не достраивает.

Синтетический пример: `tests/fixtures/document-passport/prihod-tovara.findings.json`.
В нём есть прямая запись движения, то же имя `ОбработкаПроведения` в базе и в
расширении `Расш_Склад`, объявление регистра отдельно от записи и одна
неподтверждённая ветка `Выполнить`.

## Почему не экспорт MCP

У индекса нет общего формата цитаты.

| Источник | Что реально возвращает | Чего нет |
| --- | --- | --- |
| `get_object_profile` | Структура, формы, модули (`extension_name`, `code_path`), `data_links.writes_to_registers` | Процедура, диапазон строк, цитата. Регистры здесь — декларативные рёбра recorder |
| `get_register_writers` | Имена в `writers` и `writes_to` | Код проведения. Отдельного инструмента `posting_map` в репозитории нет, карта движений — это этот ответ |
| Поиск по расширениям | Пустой `extension_name` означает базу. `metadata_code_usages` даёт файл и строку, `search_text` — путь и snippet | Общей схемы с профилем и картой движений нет: нет владельца вместе с цитатой и статусом проверки |

Вход команды — схема `1c-document-passport-findings` версии 1, поле
`provenance` равно `operator-reviewed-findings`. Прямой ответ MCP отвергается.
Генератор не открывает пути из находок и не утверждает, что сверил цитату с
файлом. Он только не пускает в подтверждённый раздел пункт без относительного
пути, без цитаты или с неверным диапазоном строк.

«Не встретилось в просмотренном срезе» в отчёте не означает, что объекта нет в
конфигурации. Команда не сообщает, что код выполнялся.
