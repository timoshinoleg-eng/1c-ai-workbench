# Один клиент к готовому лаунчеру

Второго лаунчера нет. Штатное окно одно: `.\START_HERE.ps1`. Индекс и проверка живут в нём. Обезличенный прототип HP сюда не входит.

Подключите один клиент и не вызывайте облачную модель. Для Cursor скопируйте [configs/cursor-mcp.json](../configs/cursor-mcp.json) и замените `C:\1c-ai-workbench` на корень установки. `CODE_INDEX_HOME` в `env` клиента — тот же абсолютный путь, что у демона (`generated\code-index-home`). Иначе клиент получит отказ «Демон не найден», даже если демон жив в другом каталоге.

Проверка без модели — готовый скрипт, не новый процесс-лаунчер:

```text
python scripts/28_verify_mcp_stdio.py --binary tools\code-index-mcp\target\release\bsl-indexer.exe
```

Он поднимает свою копию `tests/fixtures/code-index-045` и свой `CODE_INDEX_HOME`, ждёт `get_object_profile` в первом `tools/list`, сверяет первую строку `read_file` и останавливает только свой демон.

Дополнительный контракт того же бинарника (чужой демон остаётся жив, без индекса — понятный отказ, `stdout` serve — только JSON-RPC, время до `initialize`, первого списка и `read_file`):

```text
BSL_INDEXER=tools\code-index-mcp\target\release\bsl-indexer.exe python -m pytest tests/test_stdio_client_contract.py -s
```

Это синтетика репозитория, не прогон живой 1С. Само окно Windows, HP и GUI-клиент в среде без них — `NOT_RUN`.
