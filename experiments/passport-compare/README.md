# Эксперимент: сравнение двух снимков паспорта

Изолированный read-only CLI. Не входит в продукт, сборщик, финализатор, Rust,
установщик и UI. Журнал решений не читается. Автоподтверждений нет.

Спецификация: [SPEC.md](SPEC.md).

```bash
python experiments/passport-compare/compare_passport_snapshots.py \
  --previous-findings previous.findings.json \
  --previous-link-check previous.link-check.json \
  --previous-manifest previous.citation-files.json \
  --current-findings current.findings.json \
  --current-link-check current.link-check.json \
  --current-manifest current.citation-files.json \
  --output-dir /новый/каталог
```

Код 0 — отчёт применим (внутри могут быть строки `review_required`).
Код 2 — отчёт написан, пара неприменима (чужой документ, чужой link-check,
чужой срез манифеста, подменённый манифест, несвязанный link-check).
Код 1 — схема, путь или запись; новый каталог не остаётся.
Повтор в тот же каталог — код 1, прежние байты не меняются.

Проверка:

```bash
python -m unittest experiments.passport-compare.tests.test_compare_passport_snapshots -v
```

## Предел применимости

Сравнение списков находок, а не конфигурации и не проведения. `not_observed_in_current_output` значит только «ключа нет в текущем JSON» и только если текущий снимок сам не помечен неполным и ссылка text/files/owner проверена (`match`). Непроверенная ссылка остаётся `review_required` и не называется неизменным доказательством. Файл citation-files не является квалифицированным манифестом всей выгрузки: SHA-256 шести входов пишутся в отчёт как байты этих файлов. `file_bytes_compared` истинен только у пары, где оба связанных citation-files реально содержат SHA-256 пути. Штатный сборщик пишет, что выдача не является доказательством отсутствия пути; на таких артефактах исчезновение остаётся `review_required` / `unknown`. SHA-256 не доказывает смысл. Реальная БП, Windows и платный пилот этим прогоном не принимаются.
