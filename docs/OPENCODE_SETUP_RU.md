# Настройка opencode для 1C AI Dev Workbench

Этот документ описывает проверку сервера `1c-code-index`. Это не полная установка workbench и не проверка остальных MCP-серверов.

## Штатный запуск клиента

Штатный запуск открывает OpenCode на уже подготовленном индексе. Каталог workbench может содержать пробелы и кириллицу. Команды выполняются из этого каталога. Бинарник должен лежать в `tools\code-index-mcp\target\release\bsl-indexer.exe`.

OpenCode 2.6 читает проектный `opencode.jsonc` из текущего каталога. Флаги `opencode --config` и `opencode mcp debug` в этой версии отсутствуют. OpenCode не подставляет `${WORKBENCH_ROOT}`, поэтому `1c-code-index` использует пути относительно каталога workbench:

```json
"command": [
  "tools\\code-index-mcp\\target\\release\\bsl-indexer.exe",
  "serve",
  "--path",
  "onec=generated\\index\\source-mirror",
  "--transport",
  "stdio"
],
"environment": {
  "CODE_INDEX_HOME": "generated\\code-index-home"
}
```

`serve --path` записывает в этот `CODE_INDEX_HOME` файл `daemon.toml` с явным `language = "bsl"` и запускает демон только для своего состояния. Один `CODE_INDEX_HOME` обслуживает одну сессию `serve --path`. Второй клиент с тем же `CODE_INDEX_HOME` сразу получает отказ «Параллельный запуск не поддерживается» и следующий шаг: закрыть первую сессию. Чужой демон в другом `CODE_INDEX_HOME` не останавливается.

```powershell
opencode mcp list
opencode mcp list
```

Первый вызов сразу после старта фоновой службы может напечатать `No MCP servers configured`. Повторите команду. Для готового индекса второй вывод должен показать `1c-code-index connected`, а первый `tools/list` содержит `get_object_profile`. Статус `connected` сам по себе не доказывает чтение. Если индекса нет, сервер не подключается: в ошибке будет «Индекс отсутствует» и следующий шаг `scripts\04_index_1c_dump.ps1`.

Для реальной выгрузки задайте вопрос по объектам этой выгрузки в уже открытом клиенте. Не используйте облачную модель и учебную фикстуру как проверку реальной выгрузки.

## Локальный тест на публичной фикстуре

Этот раздел проверяет только синтетическую фикстуру `tests\fixtures\code-index-045`. Он не заменяет штатный запуск на индексе оператора.

```powershell
$root = (Get-Location).Path
$dump = Join-Path (Split-Path -Parent $root) 'выгрузка фикстуры'
.\scripts\04_index_1c_dump.ps1 -WorkbenchRoot $root -DumpRoot $dump -Force
```

Выгрузка и зеркало `generated\index\source-mirror` не должны быть вложены друг в друга. Скрипт индексирует зеркало и задаёт `CODE_INDEX_HOME=generated\code-index-home`.

Прямой stdio без модели:

```powershell
$env:BSL_INDEXER = (Resolve-Path '.\tools\code-index-mcp\target\release\bsl-indexer.exe').Path
python -m pytest -q -rs tests\test_serve_path_owned_daemon.py
```

Ожидаемые ответы фикстуры:

- владелец: `CommonModule.ПилотИндекса`, uuid `22222222-2222-2222-2222-222222222222`
- путь модуля: `CommonModules/ПилотИндекса/Ext/Module.bsl`
- цитата первой строки: `&НаСервере`

Проверка клиента на той же фикстуре допустима только как локальный тест. Команда с моделью не является инструкцией для реальной выгрузки.

## Если индекс отсутствует

`serve --path` завершается с текстом, что индекса нет, и следующим шагом: выполнить `scripts\04_index_1c_dump.ps1`. Пустая база не считается готовым индексом.

## Если демон остановлен

Пока сессия ещё открыта, остановите только демон этого `CODE_INDEX_HOME`. Следующий `read_file` должен вернуть `daemon_offline` с причиной «демон индекса остановлен» и следующим шагом: закрыть сессию и снова открыть её из каталога workbench.

## Если второй клиент открыт на том же CODE_INDEX_HOME

Второй `serve --path` завершается сразу. Он не подключается к демону первой сессии. После закрытия первой сессии повторный запуск может поднять свой демон.

## Если opencode не установлен

Проверьте локальный индекс без клиента:

```powershell
.\tools\code-index-mcp\target\release\bsl-indexer.exe search-text "РассчитатьСумму" --path "generated\index\source-mirror" --limit 5
```
