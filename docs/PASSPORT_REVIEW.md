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
`get_event_subscriptions`, добавляется один отдельный переход к обработчику.
Недоступный инструмент, обрезанная выдача и неоднозначный владелец видны в ограничениях.
SHA-256 относится только к цитируемым файлам, а не ко всей выгрузке.

Опубликованный автономный пример: `demo-showcase/passport-review/saved/review.md`.

## Живой локальный stdio

Вместо `--saved-responses` передайте `--binary` с существующим `bsl-indexer`.
Команда копирует выгрузку во временный каталог, запускает изолированные daemon и
stdio, сохраняет `initialize`, `tools/list` и до трёх `tools/call`, затем останавливает
оба процесса. Индексатор и его исходники не меняются.

Публичный Windows-пример снят с официальным `bsl-indexer` 1.21.2 из
`Regsorm/code-index-mcp`. SHA-256 ZIP:
`09bd4efacac3c75fc1845dc4c727655a38f6565be0cbb0ae21eb0b5bbff18d8b`.

```bash
python scripts/33_collect_passport_review.py \
  --document Document.ПеремещениеПроб \
  --export-root tests/fixtures/passport-demo-dump \
  --binary /path/to/bsl-indexer.exe \
  --binary-origin Regsorm-v1.21.2-release \
  --pattern "ОстаткиПроб|ЦеныПроб|Выполнить" \
  --snapshot-id synthetic-live-review \
  --snapshot-date 2026-12-21 \
  --output /tmp/passport-review-live
```

Опубликованный живой пример: `demo-showcase/passport-review/live/review.md`.
Объёмный `tools-list.stdio.json` не включён в репозиторий; команда сохраняет его локально.

```bash
python -m pytest tests/test_passport_review_materials.py -q
```
