# Настройка opencode для 1C AI Dev Workbench

## Когда нужен opencode

opencode нужен, если вы хотите задавать вопросы AI-клиенту через MCP-инструмент `1c-code-index`. Для проверки без AI можно использовать локальный поиск из `START_HERE.ps1` или команду `search-text`.

## Перед настройкой

Выполните:

```powershell
cd C:\1c-ai-workbench
.\scripts\06_healthcheck.ps1
```

Должен быть итог:

```text
[OK] Summary: 6 checks passed, 0 failed.
```

## MCP-команда

Корневой `opencode.jsonc` запускает сервер из папки Workbench. Пути относительные, поэтому каталог может содержать пробелы:

```powershell
tools\code-index-mcp\target\release\bsl-indexer.exe serve --path onec=generated\index\source-mirror --transport stdio
```

Переменная окружения:

```powershell
CODE_INDEX_HOME=generated\code-index-home
```

`serve --path` сам поднимает демон для этого `CODE_INDEX_HOME` и останавливает только тот демон, который запустил этот процесс serve.

## Настройка в opencode

Откройте PowerShell в папке Workbench и запустите клиент. OpenCode читает проектный `opencode.jsonc`:

```powershell
cd <папка Workbench>
opencode mcp list
```

Ожидаемо: `1c-code-index` в состоянии `connected`. Если первый `mcp list` ещё показывает ожидание, повторите команду после подключения фоновой службы. Одного `connected` недостаточно: клиент должен вернуть `get_object_profile` и `read_file`.

## Если opencode не установлен

Проверьте локальный индекс без AI:

```powershell
cd C:\1c-ai-workbench
.\tools\code-index-mcp\target\release\bsl-indexer.exe search-text "Контрагенты" --path "C:\1c-ai-workbench\generated\index\source-mirror" --limit 5
```

Если вывод содержит локальные пути под `generated\index\source-mirror`, индекс работает.

## API-ключ

API-ключ вводится в настройках выбранного AI-провайдера/opencode. Не записывайте ключ в README, архивы, скриншоты или Git. Для пилота используйте ключ клиента или временный ключ с лимитом и отзывом после теста. Подробно: `docs\API_KEY_SETUP.md`.
