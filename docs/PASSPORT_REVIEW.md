# Материалы для ручной сверки документа

Оператор задаёт один документ и локальную выгрузку. Команда
`33_collect_passport_review.py` использует существующие импорт #27, проверку
ссылок и рендер паспорта. Она не создаёт индексатор, не вызывает LLM и не ставит
`status confirmed`.

## Автономный прогон на сохранённых MCP

Публичный сценарий #26 использован как входная синтетика; ветка демо целиком не
включена. Из чистого checkout нужен только Python 3.10+:

```bash
python scripts/33_collect_passport_review.py \
  --document Document.ПеремещениеПроб \
  --export-root tests/fixtures/passport-demo-dump \
  --saved-responses tests/fixtures/passport-review-mcp \
  --snapshot-id synthetic-manual-review \
  --snapshot-date 2026-12-21 \
  --output /tmp/passport-review-saved
```

Каталог `--output` должен быть новым. Повторный запуск с тем же путём завершается
ошибкой до записи и не меняет артефакты. Каталог внутри `--export-root` запрещён.

Результат:

- `raw/*.stdio.json` — исходные сохранённые JSON-RPC-ответы, скопированные байт в байт;
- `findings.json` — `provenance=imported-unreviewed`, все находки `draft`;
- `review.md` — компактный указатель для ручной сверки;
- `passport.md` — результат существующего рендера #27;
- `module-map.json`, `citation-files.json`, `link-check.json` — входы и результат
  существующей проверки ссылок;
- `run.json` — режим и явные ограничения запуска.

`review.md` разделяет объявления, код-кандидаты и ручную сверку. Если доступен
`get_event_subscriptions`, переходы создаются только для строк целевого документа:
`matched_source` сверяется с `Document.X` / `cfg:DocumentObject.X`, а старый
source-filtered ответ допускается по `matches_source: true`. Первая строка массива
не является доказательством. Несколько подходящих обработчиков остаются отдельными
находками с владельцем из ответа; чужие источники также не попадают в приоритетный
`path_glob`.

Текущий ответ подписок не содержит проверяемые путь и диапазон строк процедуры.
Поэтому цитата `grep_code` не присоединяется к переходу по совпадению пути. Владелец,
модуль, процедура и строки явно оставлены на ручную проверку. Неполный ответ и
отсутствующий источник видны в ограничениях; при отсутствии точного источника связь
не создаётся.

Недоступный инструмент, обрезанная выдача и неоднозначный владелец видны в ограничениях.
SHA-256 относится только к цитируемым файлам, а не ко всей выгрузке.

Опубликованный автономный пример: `demo-showcase/passport-review/saved/review.md`.
Сырой двухстрочный ответ и replay до/после исправления источника:
`demo-showcase/passport-review/subscription-source/`.

## Живой локальный stdio

Вместо `--saved-responses` передайте `--binary` с существующим `bsl-indexer`.
Команда копирует выгрузку во временный каталог, запускает изолированные daemon и
stdio, сохраняет `initialize`, первый `tools/list` и необходимые `tools/call`, затем
останавливает оба процесса. Индексатор, его версия и исходники не меняются.

Если доступны `get_object_profile` и `get_event_subscriptions`, поиск сначала
ограничивается модулями выбранного документа и известного обработчика подписки.
Для каждого пути выполняется отдельный `grep_code` с точным `path_glob`; исходные
ответы сохраняются как `raw/grep_code.target-001.stdio.json` и следующие по номеру.
Это не даёт посторонним документам вытеснить выбранный документ из первых 100
глобальных совпадений. Если `path_glob` не поддержан, выполняется глобальный поиск
с явной отметкой `выдача неполна`. Обрезанная выдача не превращается в вывод «код
записи не найден».

Пример с официальным `bsl-indexer` 1.21.2 из `Regsorm/code-index-mcp`:

```bash
python scripts/33_collect_passport_review.py \
  --document Document.ПеремещениеПроб \
  --export-root tests/fixtures/passport-demo-dump \
  --binary /path/to/1.21.2/bsl-indexer.exe \
  --binary-origin Regsorm-v1.21.2-release \
  --pattern "ОстаткиПроб|ЦеныПроб|Выполнить" \
  --snapshot-id synthetic-live-review \
  --snapshot-date 2026-12-21 \
  --output /tmp/passport-review-live-121
```

Повтор со штатным Workbench 0.45.0 из #25 выполняется той же командой с другим
бинарником и каталогом результата:

```bash
python scripts/33_collect_passport_review.py \
  --document Document.ПеремещениеПроб \
  --export-root tests/fixtures/passport-demo-dump \
  --binary /path/to/workbench-0.45.0/bsl-indexer.exe \
  --binary-origin Workbench-0.45.0-from-PR25 \
  --pattern "ОстаткиПроб|ЦеныПроб|Выполнить" \
  --snapshot-id synthetic-workbench-045 \
  --snapshot-date 2026-12-21 \
  --output /tmp/passport-review-live-045
```

В первом `tools/list` Workbench 0.45.0 нет `get_object_profile` и
`get_event_subscriptions`. Поэтому объявления, владельцы и переход подписки этим
сценарием не получаются. Команда сохраняет диагностические артефакты и возвращает
отдельный код `2`; обычная ошибка аргументов или записи возвращает `1`, успешный
сбор — `0`. Код `2` означает недоступный для сценария индекс, а не отсутствие кода.

Опубликованные компактные примеры:

- `demo-showcase/passport-review/live/review.md` — приоритетный поиск в 1.21.2;
- `demo-showcase/passport-review/workbench-0.45.0/review.md` — диагностика 0.45.0;
- `demo-showcase/passport-review/VERSION_COMPARISON.md` — фактическое сравнение
  первого `tools/list`, схем и ответов, включая более 100 посторонних совпадений.

Объёмный `tools-list.stdio.json` не включён в репозиторий; команда сохраняет его
локально. Все опубликованные данные синтетические. Полный граф и полнота всей
выгрузки не утверждаются.

```bash
python -m pytest tests/test_passport_review_materials.py tests/test_passport_links.py tests/test_passport_mcp_stdio.py tests/test_passport_import.py tests/test_document_passport.py -q
```
