# Сравнение двух снимков паспорта проведения (эксперимент)

Статус: изолированный read-only прототип. Не финализатор, не журнал решений,
не подтверждение записи и не приёмка на реальной БП.

Алгоритмы:

- смысловая идентичность: `passport-compare-semantic-v1`
- отпечаток доказательства: `passport-compare-evidence-v1`

Идентичность и отпечаток доказательства не смешиваются. `semantic_id` не
зависит от порядкового `id`, номера строки, SHA-256 файла или текста цитаты.

## Вход

Шесть локальных файлов, два снимка одного документа:

| Роль | Схема |
| --- | --- |
| findings | `1c-document-passport-findings` версии 1 |
| link-check | `1c-document-passport-link-check` версии 1 |
| предварительный манифест | `1c-document-passport-citation-files` версии 1 |

Предварительный файл `1c-document-passport-citation-files` перечисляет только
заявленные цитируемые файлы. Он не является квалифицированным манифестом всей
выгрузки. `scope.whole_export_verified` у link-check остаётся ложью; эксперимент
это не исправляет. Журнал `1c-document-passport-operator-decisions` не читается.

В отчёте у каждой стороны есть точные SHA-256 шести входов, без пересериализации:

```json
"inputs": {
  "findings_sha256": "...",
  "link_check_sha256": "...",
  "citation_files_sha256": "..."
}
```

Поле называется `citation_files_sha256`, не хешем квалифицированной выгрузки.
Перестановка элементов `findings` не меняет строки сопоставления, но меняет
байты findings и link-check, поэтому меняет записанные хеши и байты отчёта.

## Привязка

На каждой стороне, по точным байтам, без пересериализации:

1. `SHA-256(findings) == link-check.findings_sha256`. Нет поля — пара не связана
   (`link_check_unbound`). Чужой хеш — `findings_binding_mismatch`.
2. `link-check.snapshot_id == findings.snapshot.id`, иначе
   `link_check_snapshot_mismatch`.
3. Набор `results[].id` равен набору `findings[].id`, иначе
   `link_check_id_set_mismatch`.
4. Для каждого общего id путь `results[].path` совпадает с `findings[].path`.
   Отсутствующее поле и JSON `null` — оба «пути нет». Иная строка или
   нестроковое значение — `link_check_path_mismatch`. Подмена пути при
   прежнем id не сопоставляется.
5. `manifest.snapshot_id == findings.snapshot.id`, иначе
   `manifest_snapshot_mismatch`.
6. Если `evidence_binding.manifest_sha256` — непустая строка, она обязана
   равняться SHA-256 точных байтов переданного файла citation-files. Иначе
   `substituted_manifest`. Нет поля или `null` — citation-files не связан:
   сравнение цитат допустимо, равенство байтов файла не утверждается
   (`file_bytes_compared: false`). Связанный пустой объект `files` тоже не
   является доказательством байтов.
7. `object.full_name` обеих сторон совпадает и имеет вид `Document.<Имя>`.
   Иначе `foreign_document`.

Отказ применимости пишет отчёт и возвращает код 2. Находки при этом не
сопоставляются. Неверная схема, повторяющийся ключ JSON, `NaN`, небезопасный
путь и символическая ссылка — код 1, каталог результата не остаётся.

## Смысловой ключ

Канонический JSON: `sort_keys`, разделители `( ",", ":" )`, UTF-8, без ASCII-экранирования.
Для ключа, который единственен в своём снимке:

`semantic_id = "semv1_" + SHA-256(канонические байты ключа)`.

```json
{
  "algorithm": "passport-compare-semantic-v1",
  "document": "Document.<Имя>",
  "observation_class": "direct_write",
  "owner": "base",
  "subject": {
    "module": "Document.<Имя>.ObjectModule",
    "procedure": "ОбработкаПроведения",
    "register": "AccumulationRegister.<Имя>"
  }
}
```

Класс наблюдения снимает только суффикс черновика сборщика:

| `kind` | класс |
| --- | --- |
| `direct_write`, `direct_write_candidate` | `direct_write` |
| `register_declaration` | `register_declaration` |
| `dynamic_call`, `dynamic_call_candidate` | `dynamic_call` |
| `subscription_handler`, `subscription_handler_candidate` | `subscription_handler` |
| `manual_review`, `manual_review_candidate`, `unclassified`, иной | ключ не строится |

`extension_intercept` / `extension_intercept_candidate` в этой версии ключ не
получают: в схеме находки нет двух независимо доказанных концов. Это явный
предел, не автоматическое совпадение.

Владелец доказан только вместе:

- `link-check.owner.status == "match"`;
- поля `owner` / `extension_name` согласованы (`base` + пустое имя, либо
  `extension` + каноническое `extensions/<Имя>` сборщика или прежнее
  короткое имя-идентификатор);
- относительный путь разобран и владелец пути совпал с полями.

Разбор пути (иерархическая выгрузка, без `..`):

- `Documents/<Док>/Ext/ObjectModule.bsl` → `Document.<Док>.ObjectModule`
- `Documents/<Док>/Ext/ManagerModule.bsl` → `Document.<Док>.ManagerModule`
- `CommonModules/<Имя>/Ext/Module.bsl` → `CommonModule.<Имя>`
- те же три формы под `extensions/<Имя>/`
- `Documents/<Док>.xml` → метаданные `Document.<Док>` (только для объявления регистра)

Иначе путь не даёт субъекта. Конфликт пути и полей владельца ключ не получает
(`owner_path_conflict`). Оба формата имени дают один ключ `extension:<Имя>`
только при точном совпадении с разобранным путём и статусе владельца `match`.
Не принимаются вложенные или произвольные префиксы.

Субъект по классу, все части обязательны:

- `direct_write`: модуль из BSL-пути, процедура-идентификатор, точное имя
  регистра.
- `dynamic_call`: модуль и процедура. Регистр, цитата и строка в ключ не входят.
  Два таких вызова в одной процедуре делят ключ и поэтому не сливаются.
- `register_declaration`: метаданные того же документа и точное имя регистра.
- `subscription_handler`: путь модуля, процедура, `subscription`, `event`,
  источник этого документа (`source` или `matched_source` вида
  `Document.<Имя>` / `cfg:DocumentObject.<Имя>`). `handler_resolution:
  unresolved`, расхождение `handler_module` / `handler_proc` с путём и
  процедурой, чужой источник — ключ не строится. Владелец подписки сам по себе
  не считается владельцем обработчика.

Точное имя регистра — как в текущем контракте XML-доказательства:
`AccumulationRegister` / `InformationRegister` / `AccountingRegister` /
`CalculationRegister` + `.` + идентификатор. Короткое имя (`Остатки`) не
достраивается из `declared_registers` и не является ключом
(`register_name_not_exact`). `AccumulationRegister.Остатки` и
`InformationRegister.Остатки` — разные субъекты.

## Когда ключ не назначается

`semantic_id` остаётся `null`, строка уходит в `review_required`:

- владелец не `match`, не полон или спорит с путём;
- не хватает модуля, процедуры, точного регистра или источника подписки;
- один и тот же полный ключ встретился в снимке больше одного раза, либо
  единственному ключу одной стороны противостоит несколько на другой
  (`ambiguous_key`, `merge_forbidden: true`). Отпечаток группы — не
  идентификатор;
- на другой стороне есть неключевая находка того же класса, у которой
  совпали не меньше двух из {модуль, процедура, точный регистр}
  (`possible_unkeyed_counterpart`). Совпадения нет, исчезновение не объявляется.

Порядковый `id` не участвует ни в ключе, ни в отпечатке доказательства.

## Доказательство

Отдельно от ключа, тем же каноническим JSON:

`evidence_digest = "evv1_" + SHA-256(...)`.

Поля: `algorithm`, `path`, `line_start`, `line_end`, `quote`, `register`,
`procedure`, `link_text_status`, `link_files_status`, `link_owner_status`.
`cited_file_sha256` добавляется только если citation-files этой стороны связан
и содержит путь находки. Статус `match` без дайджеста в этот отпечаток не
подставляется. Статус находки (`draft` / `confirmed` / иное) в отпечаток
не входит и в принятое решение не превращается. `auto_confirmed` всегда 0.

`matched_unchanged_evidence` допустим только у единственной пары с одним
`semantic_id`, равными отпечатками и `text.status`, `files.status`,
`owner.status` ровно `match` на обеих сторонах. Если хотя бы один из этих
шести статусов не `match`, пара остаётся `review_required` /
`unverified_link_status` / `certainty: unknown`, даже если записанные статусы
и цитаты совпали. Это не утверждение о неизменности доказательства.
`semantic_id` у такой пары может быть заполнен.
Одиночная сторона с непроверенным text, files или owner тоже не становится
`new_observation` или `not_observed_in_current_output`.

Даже три записанных `match` не перекрывают противоречие контракта:
неположительный или обратный диапазон, пустая цитата, несогласованная
длина диапазона, неоднозначные переводы строк либо отсутствие пути в
**связанном** citation-files при `files.status=match` дают
`review_required / inconsistent_link_evidence / certainty: unknown`.
Это проверка согласованности записанных артефактов, не новая сверка исходника.
Прежний несвязанный citation-files не подтверждает байты, даже если
сохранённый link-check сообщает `match`.

У проверенной пары отпечатки равны → `matched_unchanged_evidence`; иначе →
`matched_changed_evidence` и отсортированный `evidence_delta`.

`file_bytes_compared` строки истинен только когда у пары обе стороны на месте,
оба citation-files связаны, оба `files.status` равны `match` и оба пути имеют
SHA-256 в своём citation-files. Пустой связанный citation-files и
`files.status=not_listed` дают ложь. Общий флаг отчёта истинен только если
есть хотя бы одна двусторонняя строка и флаг истинен у каждой из них. Он не
утверждает, что сравнивалась вся выгрузка.

Сдвиг строк BSL, комментарий (другие номера строк и/или другой SHA-256
цитируемого файла) и другая цитата меняют доказательство, но не ключ.

## Новое и «больше не найдено»

Только для ключа, единственного на одной стороне и отсутствующего на другой,
и только если вторая сторона не помечена неполной и нет неключевого соседа:

- только текущая → `new_observation`;
- только предыдущая → `not_observed_in_current_output`.

Оба исхода описывают списки находок. `deletion_asserted`,
`code_deletion_asserted` и `movement_deletion_asserted` всегда `false`.
`configuration_absence_unknown` всегда `true`.

Снимок неполный, если `limits.closed_modules` не пуст или любая
`limits.source_gaps[].note` содержит один из маркеров, уже используемых
сборщиком: `truncated: true`, `выдача неполна`, `complete: false`,
`Полнота ответа не установлена`, `Показаны не все совпадения`,
`Список находок неполный`, `неполный`, `полнота требует сверки`,
`не полный граф`, `не доказательство отсутствия`,
`не является утверждением`, `не встретился`.

Тогда асимметричный ключ получает `review_required` /
`incomplete_counterpart_output` / `certainty: unknown`, а не «новое» и не
«больше не найдено». Пустой список пробелов не объявляет индекс полным; он
лишь не содержит этих маркеров. Штатный сборщик такой маркер записывает, и на
его выдаче исчезновение из списка не производится.

## Выход и коды

Новый каталог, в нём только:

- `comparison.json` — `1c-passport-snapshot-comparison` версии 1;
- `comparison.md` — те же факты.

Оба файла создаются через `O_CREAT|O_EXCL`. Повторный каталог не
перезаписывается. Сбой второй записи удаляет файл этого запуска и сам новый
каталог. Входы не изменяются.

| Код | Смысл |
| --- | --- |
| 0 | отчёт написан, сравнение применимо; внутри могут быть `review_required` |
| 2 | отчёт написан, сравнение неприменимо (`applicable: false`) |
| 1 | контракт входа или запись нарушены, нового каталога нет |

## Что этот прототип не делает

Не вызывает MCP, LLM, сеть, Конфигуратор и Rust. Не меняет схемы находок,
link-check, финализатор, сборщик и установщик. Не переносит `accepted` /
`rejected`. Не ставит `status: confirmed`. SHA-256 здесь связывает байты
артефактов, а не смысл BSL и не факт проведения.
