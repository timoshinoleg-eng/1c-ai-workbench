# Windows PowerShell MAX_PATH в штатном пути сборщика — 2026-12-24

## Границы

- Точная база: draft PR #57, commit `11b28b311bea6c8e689dfd331955a1e003ec3123`,
  tree `0c32643bc1a46b444dd8e59ae764b2c347c64588`. Python-исправление #57 не
  повторялось и не изменялось.
- Отдельная локальная ветка; `main`, PR #57 и остальные исходные PR не изменялись.
  Push не выполнялся.
- Реальные выгрузки, живая 1С и индексатор не запускались. Реестр, включая
  `LongPathsEnabled`, и Defender не изменялись.
- #63 (`4de14df8c423180ebe72cc3b96864ae051cb20a3`) является отдельным изменением
  очистки временного зеркала. В этом патче нет его кода и нет изменений
  `scripts/33_collect_passport_review.py` или `scripts/export_safety.py`.

## Найденный дефект

Штатный сценарий — обычный пользовательский путь к публичной синтетике через
Windows PowerShell 5.1:

1. `35_export_preflight.py capture` и `verify` через Python #57 уже проходят.
2. `scripts/34_collect_passport_review.ps1` проверяет путь собственными
   .NET Framework вызовами: `Get-SafePathAttributes()` вызывает
   `[IO.File]::GetAttributes()`, затем `[IO.File]::CreateNew` и проверки
   `Test-Path`. При выключенном процессном long-path opt-in эти вызовы для
   нормального пути длиннее `MAX_PATH` возвращают «путь не найден» даже для
   существующего каталога.
3. Поэтому обёртка до запуска сборщика завершалась с кодом 1 и сообщением
   `Нельзя безопасно проверить существующую запись пути.`; `review.md` и
   sidecar не создавались. При обычном `LongPathsEnabled=0` это отказ на
   валидной выгрузке, а не доказательство её недоступности.

## Исправление

В `scripts/34_collect_passport_review.ps1` добавлена небольшая
`ConvertTo-Win32ExtendedPath`: для локального абсолютного пути она возвращает
`\\?\...`, для UNC — `\\?\UNC\...`, уже расширенный путь не меняет.

Расширенная форма используется только для .NET-вызовов проверки/записи:

- `Get-SafePathAttributes()` — `GetAttributes()` и перечисление родителя при
  различении висячей ссылки;
- `Save-ExitCode()` — создание родителя и эксклюзивное `CreateNew`;
- проверка существования корня выгрузки и `review.md` выполняется по
  атрибутам уже проверенного пути вместо `Test-Path`, который не видит
  длинный путь при выключенном long-path opt-in.

Наружу (`REVIEW=`, `EXIT=`, аргументы Python) и в JSON по-прежнему передаётся
обычный путь. Сохранены: запрет drive-relative/ADS/коротких имён 8.3,
проверка каждого предка, отказ на reparse/junction/symlink, запрет результата
внутри выгрузки, `CreateNew` без перезаписи, `COLLECTOR_EXIT` и диагностические
коды сборщика.

## RED → GREEN

Машина: Windows 11 (`10.0.26300`), Windows PowerShell
`5.1.26100.10248`, Python 3.14.7. `HKLM\...\FileSystem\LongPathsEnabled` на
машине равен 1 и **не изменялся**. В отдельном процессе очищался только
кэшированный в PEB бит longPathAware (`PEB+3`, `0x80`); после очистки
`RtlAreLongPathsEnabled()` возвращал 0. Дочерние Python-процессы получали то
же состояние через временный `sitecustomize`.

Публичная синтетика `tests/fixtures/passport-demo-dump` копировалась в каталог
с пробелами и кириллицей: длина корня выгрузки 401 символ, путь выходного
каталога обёртки 412 символов. Путь не содержит коротких имён 8.3.

До патча (RED, лог `red-before-formal.txt`): `windows-argv-long`, `capture-long`,
`verify-long` — PASS; первая же проверка обёртки завершилась `EXIT=1` и
сообщением `Нельзя безопасно проверить существующую запись пути.`; отчёт и
sidecar не созданы. После патча (GREEN, лог `new-ps-longpath-test.txt`) все
восемь проверок драйвера прошли:

`windows-argv-long`, `capture-long`, `verify-long`,
`wrapper-diagnostic-exit2`, `rerun-refused-bytes-unchanged`,
`inside-export-refused`, `junction-output-refused`, `source-change-detected`.

## PASS / FAIL / NOT_RUN

| Проверка | Результат | Свидетельство |
| --- | --- | --- |
| `capture` в Windows PowerShell 5.1, путь 401 символ | PASS | `STATUS=ok`, `FILES=11`, код 0 |
| `verify` в Windows PowerShell 5.1 | PASS | `STATUS=unchanged`, `FILES=11`, код 0 |
| Передача длинных аргументов через `Invoke-Collector` | PASS | точное сравнение `argv`; дочерний Python получил `long_path_enabled=0` |
| Обёртка с отсутствующим индексом | PASS | `EXIT=2`, `REVIEW=`, `review.md`, sidecar `2` |
| Повторный запуск той же обёртки | PASS | код 1, без `REVIEW=`, байты отчёта/sidecar не изменены |
| Результат внутри корня выгрузки | PASS | код 1, отчёт/sidecar внутри выгрузки не созданы |
| Длинный junction в предке выхода | PASS | код 1, reparse отклонён, выгрузка не изменена |
| Изменение исходника после capture | PASS | `verify` — `snapshot_changed`, код 2; обёртка с прежним preflight — код 1 без отчёта |
| Исходные байты после теста | PASS | SHA-256 дерева выгрузки до/после совпал |
| `LongPathsEnabled` до/после | PASS | значение реестра не изменилось |
| Чужое временное дерево | PASS | посторонний `passport-review-foreign-*` не затронут; подробнее в #63 |
| Очистка собственного временного зеркала #63 | PASS отдельно | тесты #63: 9 passed, 3 skipped; код #63 не переписывался |
| Живой stdio способный запуститься индексатор | NOT_RUN | подтверждённого бинарника в workspace нет; не запускался |
| Реальная выгрузка / HP / живая 1С | NOT_RUN | запрещено условиями задачи |

## Команды

```bash
python -m pytest -q -p no:cacheprovider tests/test_export_powershell_long_paths.py
```

Драйвер сам вызывает `%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe`
с `-NoProfile -NonInteractive -ExecutionPolicy Bypass`; внешний `powershell.exe` для
запуска теста не требуется.

Финальный набор затронутых контрактов (`test_export_powershell_long_paths.py`,
`test_export_preflight.py`, `test_export_long_paths.py`,
`test_pilot_ci_contract.py`, `test_mirror_safety_contract.py`,
`test_windows_acceptance_handoff.py`, `test_installer_offline_contract.py`,
`test_setup_runtime_transaction.py`, `test_wheelhouse_generation_contract.py`):
`83 passed, 1 skipped` (skip — GitHub-hosted-only installer test).

Новый тест также добавлен в список `passport-regressions` в
`.github/workflows/ci.yml`; контракт списка проверяет
`tests/test_pilot_ci_contract.py`. На Ubuntu тест помечен skip.

## Ограничения

- Индексатор, его версия, `--version`, запуск daemon/stdio и работа с реальным
  бинарником не проверялись: подтверждённого бинарника нет, `LIVE NOT_RUN`.
  Диагностическая ветка сборщика при отсутствующем бинарнике проверена и
  возвращает код 2 с отчётом.
- Защита от гонки с процессом, имеющим право менять дерево, не входит в эту
  модель; существующие ограничения `local_path_safety`/PR #63 не расширялись.
- Установочный/сервисный контур (`local_path_safety.ps1`) в этот патч не
  входил и не менялся.
