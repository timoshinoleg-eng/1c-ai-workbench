# Аудит длинных путей Windows в проверке экспорта — 2026-12-24

## Границы

- Точная база: draft PR #53, commit `4988e67ea254f3bf5a54958663c223a519bc4dd0`,
  tree `f6638bf2b21b8e3966c707050d15f86572f743d8` (PR #52 плюс пять правок CodeQL).
- Работа выполнена в отдельном checkout и отдельной ветке
  `fix/export-safety-long-path-2026-12-24`; push не выполнялся, PR #52, PR #53 и
  `main` не изменялись.
- Реальные выгрузки, живая 1С, сеть и индексатор не запускались. Реестр и Defender
  не изменялись. Синтетические файлы создавались только во временных каталогах
  workspace.

## Причина потери файла

`export_safety.absolute_lexical()` возвращал лексический абсолютный путь, но на
Windows не переводил его в extended-length форму. При `LongPathsEnabled=0` (или
когда процесс не имеет longPathAware-опции) Win32 API для обычного пути длиннее
`MAX_PATH` возвращает `FileNotFoundError`, а `scandir`/`open` — ошибку доступа.

Это давало два разных дефекта:

1. `safe_existing_path()`/`safe_new_path()` проверяли компоненты уже недоступного
   пути и отклоняли его. `link_checker._resolve_inside()` затем не отличал
   обращение к длинному файлу от отсутствующего файла; ссылка получала
   `file_not_found` вместо `match`. `scan_snapshot()` записывал
   `file_unavailable` для длинного подкаталога и не включал файл в манифест.
2. Часть потребителей отбрасывала нормализованный результат:
   `scan_snapshot.walk()` вызывал `safe_existing_path(directory)`, но передавал в
   `os.scandir()` исходный `directory`; `copy_verified_snapshot()` проверял
   `safe_new_path(target)`, но создавал файл по исходному `target`.
   `33_collect_passport_review.py` дополнительно обходил зеркало через
   `mirror.rglob("Module.bsl")` и `Path.is_file()`: на длинном пути проверка
   `is_file()` молча возвращает `False`, поэтому глубокий модуль выпадал из
   планирования grep.

`35_finalize_operator_passport.py` читал findings/journal/manifest/module-map/
preflight через `Path.read_bytes()` и проверял выходные пути через
`Path.resolve()/exists()` до общей нормализации. Это повторяло ту же ошибку для
длинных входных и выходных путей.

## Исправление в общем слое

В `scripts/export_safety.py` добавлена `filesystem_path()`: на Windows абсолютный
путь получает `\\?\` (для UNC — `\\?\UNC\`) и передаётся в файловые API уже в
расширенной форме. Уже расширенный путь и относительный путь не меняются;
`safe_relative()` и формат относительных путей манифеста не затронуты.
`absolute_lexical()` использует эту форму, поэтому её получают все
`safe_existing_path()`/`safe_new_path()` и зависящие от них чтения.

Сохранены: `lstat` каждого компонента, проверка
`FILE_ATTRIBUTE_REPARSE_POINT`/`S_ISLNK`, запрет `..`, `O_NOFOLLOW` на POSIX,
проверка идентичности файла до/после открытия, SHA-256 исходных байтов и
эксклюзивное создание файлов (`O_CREAT | O_EXCL`).

Точечные исправления потребителей:

- `35_export_preflight.py`: результат `safe_existing_path()` теперь присваивается
  перед `os.scandir()`; manifest остаётся относительным.
- `31_check_passport_links.py`: входные пути нормализуются до сравнения с выходом
  и `lexists`, findings читается через `read_verified_file()`, проверка выхода
  продолжает использовать эксклюзивную запись.
- `33_collect_passport_review.py`: `_observed_module_paths()` берёт список
  `Module.bsl` из уже проверенного `manifest_files`, а не делает второй
  `rglob`/`is_file`; длинные пути манифеста сохраняются.
- `35_finalize_operator_passport.py`: все входы читаются через
  `read_verified_file()`, а CLI получает нормализованные входы/выходы через
  `safe_existing_path()`/`safe_new_path()` до проверки и записи. Повторный запуск
  по-прежнему отказывает без перезаписи.
- `export_safety.copy_verified_snapshot()`: присваивается результат
  `safe_new_path(target)`, поэтому зеркало глубокого файла создаётся в
  расширенном пространстве имён.

## RED → GREEN

Контрольный запуск: Windows 11 (`10.0.26300`), Python 3.12.14. Значение
`HKLM\SYSTEM\CurrentControlSet\Control\FileSystem\LongPathsEnabled` на машине
равно 1 и **не изменялось**. В отдельном процессе очищался только кэшированный
в PEB бит `longPathAware` (байт PEB+3, бит `0x80`); после этого
`RtlAreLongPathsEnabled()` возвращал 0. Это воспроизводит файловый отказ
`LongPathsEnabled=0` для конкретного процесса, не меняя реестр и не запуская
неподписанный EXE.

Синтетическая иерархия: кириллические компоненты. До исправления корень был
122 символа, глубокий файл 338 символов; после исправления отдельный прогон
шёл в каталоге длиной 134/350 символов. До исправления: обычный `capture` — `file_unavailable`,
1 файл в манифесте (`Configuration.xml`), глубокий файл отсутствует; явный
`\\?\` — `ok`, 2 файла; обычный `verify` — `file_unavailable` с удалённым
глубоким путём; ссылка на файл — `file_not_found`; зеркало — `UnsafeExportPath`.
После исправления: обычный и extended `capture` — `ok`, 2 файла, манифесты
совпадают; `verify` — `unchanged`; ссылка — `match`; зеркало содержит глубокий
файл с совпавшим SHA-256. SHA-256 исходного файла до/после совпал.

Автотест `tests/test_export_long_paths.py` запускает каждый сценарий в отдельном
процессе через `tests/export_long_path_worker.py`, который очищает только
собственный PEB-бит. Набор покрывает:

- обычный короткий путь (контроль, чтобы не сломать нормальный режим);
- capture/verify и CLI-capture/verify длинного пути, сравнение обычного и
  extended манифестов, сохранность исходных байтов;
- отдельное чтение глубокого файла через `safe_existing_path()`;
- проверку цитаты и привязанного манифеста;
- копирование зеркала глубокого файла и отказ повторного использования каталога;
- действительно занятый другим процессом (share lock) глубокий файл:
  `file_unavailable`, файл не попадает в манифест;
- глубокий junction: `reparse_point_skipped`, цель не читается;
- сборщик паспорта на сохранённых MCP-ответах с длинным корнем и выходом
  (и отдельная проверка списка модулей из манифеста);
- финализатор с длинными входами/выходами, побайтовым сравнением паспорта и
  журнала и отказом перезаписи.

## Результаты и ограничения

Финальный прогон на Windows 11 и Python 3.12.14:

```text
185 passed, 6 skipped in 228.27s
```

Запускались `tests/test_export_preflight.py`, `test_passport_links.py`,
`test_passport_review_materials.py`, `test_operator_passport.py`,
`test_document_passport.py`, `test_passport_import.py`, `test_passport_mcp_stdio.py`,
`test_safe_passport_collection.py` и `test_export_long_paths.py`. Шесть skip — это
Windows-тест создания symlink без нужной привилегии и пять POSIX-only symlink
тестов; junction и reparse-проверка выполнены. POSIX-тесты symlink относятся к
обычному POSIX-пути. `Ruff` и `Black --check` по затронутым файлам проходят.

`NOT_RUN`: живой участок индексатора `run_live_stdio` (запуск `daemon`/`serve`
и передача зеркала индексатору), живая 1С, реальная выгрузка клиента,
инсталлятор/сетевые проверки. Поэтому поведение самого индексатора с длинными
путями не подтверждено этим отчётом.
