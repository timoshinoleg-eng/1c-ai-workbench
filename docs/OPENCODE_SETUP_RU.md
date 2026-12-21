# Настройка opencode для 1C AI Dev Workbench

## Когда нужен opencode

opencode нужен, если вы хотите задавать вопросы AI-клиенту через MCP-инструмент `1c-code-index`. Для проверки без AI можно использовать прямой stdio-запуск `bsl-indexer serve --path` из каталога workbench. Статус `connected` сам по себе не доказывает, что клиент получил `get_object_profile` и `read_file`.

## Перед настройкой

Каталог workbench может содержать пробелы и кириллицу. Команды ниже выполняются из этого каталога. Бинарник должен лежать в `tools\code-index-mcp\target\release\bsl-indexer.exe`.

Индекс публичной фикстуры:

```powershell
$root = (Get-Location).Path
$dump = Join-Path (Split-Path -Parent $root) 'выгрузка фикстуры'
.\scripts\04_index_1c_dump.ps1 -WorkbenchRoot $root -DumpRoot $dump -Force
```

Выгрузка и зеркало `generated\index\source-mirror` не должны быть вложены друг в друга. Скрипт индексирует зеркало и задаёт `CODE_INDEX_HOME=generated\code-index-home`. Демон отдельно вручную не запускается: его поднимает `serve --path`, когда OpenCode стартует MCP-сервер.

## Конфигурация

OpenCode 2.6 читает проектный `opencode.jsonc` из текущего каталога. Флаги `opencode --config` и `opencode mcp debug` в этой версии отсутствуют. OpenCode не подставляет `${WORKBENCH_ROOT}`, поэтому проектный файл использует пути относительно каталога workbench:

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

`serve --path` записывает в этот `CODE_INDEX_HOME` файл `daemon.toml` с явным `language = "bsl"` и запускает демон только для своего состояния. Чужой демон в другом `CODE_INDEX_HOME` не останавливается.

Python-серверы в том же файле тоже используют относительные пути и команду `python` из PATH. Пакеты этих серверов ставит `scripts\setup.ps1`. Для чтения индекса нужен `1c-code-index`.

## Запуск

1. Откройте PowerShell.
2. Перейдите в каталог workbench, в том числе если в пути есть пробелы и кириллица.
3. Выполните:

```powershell
opencode mcp list
opencode mcp list
```

Первый вызов сразу после старта фоновой службы может напечатать `No MCP servers configured`. Повторите команду. Для готового индекса второй вывод должен показать `1c-code-index` connected, а первый `tools/list` содержит `get_object_profile`. Если индекса нет, `1c-code-index` не подключается: в ошибке будет причина «Индекс отсутствует» и следующий шаг — `scripts\04_index_1c_dump.ps1`.

4. Задайте вопрос клиенту и потребуйте сырой ответ инструментов:

```powershell
opencode run -m opencode/deepseek-v4.1-flash-free --auto "Вызови get_object_profile для CommonModule.ПилотИндекса и read_file для CommonModules/ПилотИндекса/Ext/Module.bsl, строки 1-1. Верни сырой JSON обоих вызовов."
```

Сверьте ответ с фикстурой `tests\fixtures\code-index-045`:

- владелец: `CommonModule.ПилотИндекса`, uuid `22222222-2222-2222-2222-222222222222`
- путь модуля: `CommonModules/ПилотИндекса/Ext/Module.bsl`
- цитата первой строки: `&НаСервере`

5. Закройте сессию. Демон, который поднял этот `serve --path`, должен завершиться. Повторный запуск не должен оставлять второй демон.

## Если индекс отсутствует

`serve --path` завершается с текстом, что индекса нет, и следующим шагом: выполнить `scripts\04_index_1c_dump.ps1`. Пустая база, которую раньше создавал сам `serve`, больше не считается готовым индексом.

## Если демон остановлен

Пока сессия OpenCode ещё открыта, остановите только демон этого `CODE_INDEX_HOME`. Следующий `read_file` должен вернуть `daemon_offline` с причиной «демон индекса остановлен» и следующим шагом: закрыть сессию OpenCode и снова открыть её из каталога workbench. Статус connected без этого текста недостаточен.

## Если opencode не установлен

Проверьте локальный индекс без AI:

```powershell
.\tools\code-index-mcp\target\release\bsl-indexer.exe search-text "РассчитатьСумму" --path "generated\index\source-mirror" --limit 5
```

## API-ключ

API-ключ вводится в настройках выбранного AI-провайдера/opencode. Не записывайте ключ в README, архивы, скриншоты или Git. Для пилота используйте ключ клиента или временный ключ с лимитом и отзывом после теста. Подробно: `docs\API_KEY_SETUP.md`.
