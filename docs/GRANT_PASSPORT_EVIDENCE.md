# Доказательства для гранта

| Утверждение | Ссылка или команда | Фактический результат / ещё не проверено |
|---|---|---|
| Паспорт формируется из проверенных оператором находок; генератор сам не сверяет файлы | [PR #19](https://github.com/timoshinoleg-eng/1c-ai-workbench/pull/19); `python -m pytest tests/test_document_passport.py -q` | Публичная синтетика: исходный тест входит в общий прогон **40 passed**. Смысл цитат программой не подтверждается. |
| Импорт создаёт неподтверждённый черновик | [PR #20](https://github.com/timoshinoleg-eng/1c-ai-workbench/pull/20), [PR #23](https://github.com/timoshinoleg-eng/1c-ai-workbench/pull/23); `python -m pytest tests/test_passport_import.py tests/test_passport_mcp_stdio.py -q` | Публичная синтетика: исходные тесты входят в **40 passed**. Живой MCP и реальная 1С не проверялись. |
| Новая команда проверяет текст/строки, манифест цитируемых файлов и владельца независимо | [CLI](../scripts/31_check_passport_links.py); `python -m pytest tests/test_passport_links.py -q` | Публичная синтетика: **22 passed**. [Пример отчёта](../tests/fixtures/document-passport/prihod-tovara.link-check.json) воспроизводится тестом. |
| Сохранённый JSON-RPC #23 преобразуется в `--module-map`, затем проверяется публичная цитата | [CLI](../scripts/32_profile_to_module_map.py); `python -m pytest tests/test_passport_links.py::test_saved_stdio_profile_to_map_to_public_link_check_cli -q` | Локальный Windows: два владельца одного пути дают `ambiguous`, без карты — `not_checked`; текст совпал, входной `status`, `provenance` и `kind` не изменены. Живой MCP не вызывался. |
| Новый отчёт создаётся через `os.open(..., 0o600)` | [Создание отчёта](../scripts/31_check_passport_links.py); `python -m pytest tests/test_passport_links.py::test_cli_requests_posix_owner_only_mode_for_new_report -q` | Запрошенный режим `0600` проверен на Windows; фактический режим POSIX тест проверяет только при запуске на POSIX, здесь он не выполнялся. На Windows доступ определяется разрешениями папки; ACL не проверялись. |
| Сдвинутый фрагмент получает фактический диапазон, повторы — нет | `python -m pytest tests/test_passport_links.py -k "shifted or repeated" -q` | Проверено на временных синтетических файлах. Автоматического исправления находки нет. |
| Изменённый и отсутствующий файл не исчезают из отчёта | `python -m pytest tests/test_passport_links.py -k "changed_file or missing_file" -q` | Проверено на синтетике. Отсутствие файла в папке не называется отсутствием в конфигурации. |
| Владелец без карты не проверен, два кандидата неоднозначны | `python -m pytest tests/test_passport_links.py -k "owner" -q` | Проверено на синтетике. Поля находки автоматически не достраиваются. |
| Одиночный CR и смешанные CRLF/LF не превращаются в догадку о строках Конфигуратора | `python -m pytest tests/test_passport_links.py -k "lone_cr or mixed_crlf or pure_crlf" -q` | Проверено на синтетике: неоднозначные случаи получают `needs_local_review`, чистый CRLF сравнивается без выдуманной нумерации. |
| Повторный запуск не перезаписывает отчёт; вход не изменяется | `python -m pytest tests/test_passport_links.py -k "never_overwrites" -q` | Проверено на локальном Windows. |
| Фактически разрешённый путь не может выйти за корень выгрузки | `python -m pytest tests/test_passport_links.py::test_resolved_junction_escape_is_rejected_on_windows -q` | Проверено на локальном Windows через directory junction. **HP: не проверено. Windows Cloud: не проверено.** |
| Полный публичный регрессионный набор проходит | `python -m pytest tests/test_passport_links.py tests/test_passport_mcp_stdio.py tests/test_passport_import.py tests/test_document_passport.py -q` | Локальный Windows, Python 3.12.16: **40 passed**. **HP: не запускался. Windows Cloud: не запускался.** |
| Реальная точность, живое проведение и экономия времени доказаны | Отдельный реальный протокол ещё не выполнен | **Не проверено.** Синтетика и 40 passed не доказывают живую 1С, продажи или 30% экономии. |

## Следующий измеримый этап

Повторить тот же публичный набор на HP и Windows Cloud без клиентских данных. Для каждой среды записать SHA ветки, версию Python, команду, число passed/failed/skipped, код выхода CLI и SHA-256 отчёта. Успех этапа: **40 passed**, воспроизводимый пример, повторный запуск отклонён без изменения файлов. Это критерий воспроизводимости, не обещание экономии.

## Что можно публиковать

Публичный код, синтетические `findings`/источники/манифест/карту/отчёт, команды, SHA коммитов, версии окружения и фактические результаты тестов. Не публиковать клиентские выгрузки, закрытые манифесты, эталоны, учётные данные, персональные данные и локальные абсолютные пути. Ничего не подавать на основании этого файла.
