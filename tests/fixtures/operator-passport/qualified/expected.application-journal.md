# Журнал применения экспертных решений: `Document.ПеремещениеПроб`

Статус: **ИТОГОВЫЙ — повторная локальная проверка выполнена**.
Это производный журнал применения, а не исходный журнал решений; исходные файлы не изменяются.

- Snapshot: `evidence-binding-2026-12-22`
- findings.json SHA-256: `729c16a7b38df849c5f3c61def0e1191bb2cbd15826608a5a6d4ba75c279568a`
- link-check.json SHA-256: `1daf150c2ab864795e441f631551a58dad6e67558d257804653810a1e28b3510`
- журнал решений SHA-256: `2545f3b77c2e43edb0f7d09e83e572e422707c0a96b6996ce24808dfaf6c4f52`
- Событий: 15; действующих решений: accepted — 1, rejected — 2, unresolved — 11.

Проверка и ограничения:

- 31_check_passport_links.py повторно выполнен с --export-root, --manifest, --module-map и --preflight.
- Все текущие решения accepted дали text=match, files=match и owner=match.
- SHA-256 исходного capture, манифеста и карты модулей совпали; все учтённые файлы неизменны.
- Проверка цитат и владельцев ограничена ссылками; квалифицированный capture проверяет только неизменность учтённых байтов. Смысл всей выгрузки, активность расширений и исполнение BSL не подтверждаются.

## Итоги по находкам

### `grep-001` — `unresolved`: не разрешено экспертом

- accepted_kind: `null`
- Последнее событие: `1`; время UTC: `2026-12-23T00:00:00.000Z`
- История: 1: unresolved

### `grep-002` — `unresolved`: не разрешено экспертом

- accepted_kind: `null`
- Последнее событие: `2`; время UTC: `2026-12-23T00:00:01.000Z`
- История: 2: unresolved

### `grep-003` — `rejected`: отклонено экспертом

- accepted_kind: `null`
- Последнее событие: `3`; время UTC: `2026-12-23T00:00:02.000Z`
- История: 3: rejected

### `grep-004` — `rejected`: отклонено экспертом

- accepted_kind: `null`
- Последнее событие: `5`; время UTC: `2026-12-23T00:00:04.000Z`
- История: 4: unresolved → 5: rejected

### `grep-005` — `unresolved`: не разрешено экспертом

- accepted_kind: `null`
- Последнее событие: `6`; время UTC: `2026-12-23T00:00:05.000Z`
- История: 6: unresolved

### `grep-006` — `unresolved`: не разрешено экспертом

- accepted_kind: `null`
- Последнее событие: `7`; время UTC: `2026-12-23T00:00:06.000Z`
- История: 7: unresolved

### `grep-007` — `accepted`: подтверждено после локальной проверки

- accepted_kind: `direct_write`
- Последнее событие: `8`; время UTC: `2026-12-23T00:00:07.000Z`
- История: 8: accepted

### `grep-008` — `unresolved`: не разрешено экспертом

- accepted_kind: `null`
- Последнее событие: `9`; время UTC: `2026-12-23T00:00:08.000Z`
- История: 9: unresolved

### `grep-009` — `unresolved`: не разрешено экспертом

- accepted_kind: `null`
- Последнее событие: `10`; время UTC: `2026-12-23T00:00:09.000Z`
- История: 10: unresolved

### `grep-010` — `unresolved`: не разрешено экспертом

- accepted_kind: `null`
- Последнее событие: `11`; время UTC: `2026-12-23T00:00:10.000Z`
- История: 11: unresolved

### `grep-011` — `unresolved`: не разрешено экспертом

- accepted_kind: `null`
- Последнее событие: `12`; время UTC: `2026-12-23T00:00:11.000Z`
- История: 12: unresolved

### `register-012` — `unresolved`: не разрешено экспертом

- accepted_kind: `null`
- Последнее событие: `13`; время UTC: `2026-12-23T00:00:12.000Z`
- История: 13: unresolved

### `register-013` — `unresolved`: не разрешено экспертом

- accepted_kind: `null`
- Последнее событие: `14`; время UTC: `2026-12-23T00:00:13.000Z`
- История: 14: unresolved

### `subscription-001` — `unresolved`: не разрешено экспертом

- accepted_kind: `null`
- Последнее событие: `15`; время UTC: `2026-12-23T00:00:14.000Z`
- История: 15: unresolved

## События журнала

### Событие 1 — `grep-001` — `unresolved`

- sequence: `1`; previous_sequence: `null`
- accepted_kind: `null`
- Время UTC: `2026-12-23T00:00:00.000Z`

Заметка эксперта:

```text
Пока не решено: это лишь совпадение имени регистра, не заявление о записи.
```

### Событие 2 — `grep-002` — `unresolved`

- sequence: `2`; previous_sequence: `null`
- accepted_kind: `null`
- Время UTC: `2026-12-23T00:00:01.000Z`

Заметка эксперта:

```text
Пока не решено: у кандидата нет однозначного владельца, модуля и процедуры в привязанной карте.
```

### Событие 3 — `grep-003` — `rejected`

- sequence: `3`; previous_sequence: `null`
- accepted_kind: `null`
- Время UTC: `2026-12-23T00:00:02.000Z`

Заметка эксперта:

```text
Отклонено: динамический вызов не подтверждает прямую запись.
```

### Событие 4 — `grep-004` — `unresolved`

- sequence: `4`; previous_sequence: `null`
- accepted_kind: `null`
- Время UTC: `2026-12-23T00:00:03.000Z`

Заметка эксперта:

```text
Пока не решено: это объявление в XML, а не подтверждённая запись.
```

### Событие 5 — `grep-004` — `rejected`

- sequence: `5`; previous_sequence: `4`
- accepted_kind: `null`
- Время UTC: `2026-12-23T00:00:04.000Z`

Заметка эксперта:

```text
Повторное решение эксперта: отклонить как самостоятельное доказательство записи.
```

### Событие 6 — `grep-005` — `unresolved`

- sequence: `6`; previous_sequence: `null`
- accepted_kind: `null`
- Время UTC: `2026-12-23T00:00:05.000Z`

Заметка эксперта:

```text
Пока не решено: второго объявления регистра недостаточно для подтверждения.
```

### Событие 7 — `grep-006` — `unresolved`

- sequence: `7`; previous_sequence: `null`
- accepted_kind: `null`
- Время UTC: `2026-12-23T00:00:06.000Z`

Заметка эксперта:

```text
Пока не решено: установка флага записи требует отдельной смысловой сверки.
```

### Событие 8 — `grep-007` — `accepted`

- sequence: `8`; previous_sequence: `null`
- accepted_kind: `direct_write`
- Время UTC: `2026-12-23T00:00:07.000Z`

Заметка эксперта:

```text
Эксперт подтвердил прямую запись движения по цитате и владельцу base после проверки ссылки.
```

### Событие 9 — `grep-008` — `unresolved`

- sequence: `9`; previous_sequence: `null`
- accepted_kind: `null`
- Время UTC: `2026-12-23T00:00:08.000Z`

Заметка эксперта:

```text
Пока не решено: цель динамического вызова не установлена.
```

### Событие 10 — `grep-009` — `unresolved`

- sequence: `10`; previous_sequence: `null`
- accepted_kind: `null`
- Время UTC: `2026-12-23T00:00:09.000Z`

Заметка эксперта:

```text
Пока не решено: найдено только имя регистра.
```

### Событие 11 — `grep-010` — `unresolved`

- sequence: `11`; previous_sequence: `null`
- accepted_kind: `null`
- Время UTC: `2026-12-23T00:00:10.000Z`

Заметка эксперта:

```text
Пока не решено: это фрагмент установки флага, отдельное решение не принято.
```

### Событие 12 — `grep-011` — `unresolved`

- sequence: `12`; previous_sequence: `null`
- accepted_kind: `null`
- Время UTC: `2026-12-23T00:00:11.000Z`

Заметка эксперта:

```text
Пока не решено: кандидат в расширении ещё не проверен экспертом.
```

### Событие 13 — `register-012` — `unresolved`

- sequence: `13`; previous_sequence: `null`
- accepted_kind: `null`
- Время UTC: `2026-12-23T00:00:12.000Z`

Заметка эксперта:

```text
Пока не решено: нет доказанной ссылки на объявление регистра.
```

### Событие 14 — `register-013` — `unresolved`

- sequence: `14`; previous_sequence: `null`
- accepted_kind: `null`
- Время UTC: `2026-12-23T00:00:13.000Z`

Заметка эксперта:

```text
Пока не решено: нет доказанной ссылки на объявление регистра.
```

### Событие 15 — `subscription-001` — `unresolved`

- sequence: `15`; previous_sequence: `null`
- accepted_kind: `null`
- Время UTC: `2026-12-23T00:00:14.000Z`

Заметка эксперта:

```text
Пока не решено: неполные ссылки; будущий контракт требует XML-источник + обработчик.
```
