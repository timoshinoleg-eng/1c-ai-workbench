# Прямой stdio и штатный запуск — это разные проверки

Второго лаунчера нет. Ниже описан только прямой stdio к уже собранному `bsl-indexer`. Это не проверка окна `START_HERE.ps1` и не проверка шаблона Cursor.

## Прямой stdio

Синтетическая копия `tests/fixtures/code-index-045` и свой `CODE_INDEX_HOME`. Скрипт не является лаунчером:

```text
python scripts/28_verify_mcp_stdio.py --binary tools\code-index-mcp\target\release\bsl-indexer.exe
```

Тот же бинарник, дополнительные проверки (чужой демон остаётся жив, сбой второго демона гасит первый, чужой pid не получает `/stop`, без демона — отказ `daemon_offline`, stdout serve — только JSON-RPC):

```powershell
$env:BSL_INDEXER = 'tools\code-index-mcp\target\release\bsl-indexer.exe'
python -m pytest tests/test_stdio_client_contract.py -s
```

Строки `TIMING_*_MS` в логе — длительность отдельного RPC (`initialize`, первый `tools/list`, `read_file`) после того, как демон уже в состоянии ready. Это не время холодного старта.

## Штатный запуск — не проверен

`START_HERE.ps1` и текущий `configs/cursor-mcp.json` в этом прогоне не запускались. Их нельзя считать проверенным путём клиента. Окно Windows, HP и GUI-клиент без этой среды — `NOT_RUN`. Облачная модель не вызывается. Это не прогон живой 1С.
