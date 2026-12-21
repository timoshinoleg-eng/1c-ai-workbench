# Короткий журнал прогона

Дата: 2026-12-21. Хост: Ubuntu, x86_64. База checkout:
`062c8a8569932e5386049c4f5c028f3caf1efb8e`.

## Бинарник свежего MCP

- Исходник: `tools/code-index-mcp` из этого checkout, версия исходников
  0.45.0, пин `a0869e71767207aafa18e9d6c6abaddfb0555589`.
- Команда: `rustup run stable cargo build --release -p bsl-indexer`.
- rustc 1.100.1, cargo 1.100.1. Cargo 1.83.0 сборку отверг.
- `--version`: `code-index 0.45.0`.
- SHA-256 локальной сборки:
  `81db431a0c2e0bcceda2c9f007446e489ae1cda51eb3d2d0a20c35f51d74b1f5`.
- Архив релиза `bsl-indexer-linux-x64.tar.gz` тега `v0.45.0` имеет SHA-256
  `8c3a0498c236fa7f74c91e43b4449e1f2674c25f47da21bf213deb69ddf22477`.
  Бинарник из архива:
  `3e5111152bad5ca5e5f3bef92f8da9876b97e1b0de4606c1467a6b4e86c9bb76`.
  На этой фикстуре JSON `get_object_profile` и `grep_code` локальной сборки
  совпал с JSON релизного бинарника 0.45.0. В пример положен ответ локальной
  сборки.

## Свежий MCP

Команда: `python3 scripts/31_run_passport_demo.py --binary ... --out ...`.

Журнал скрипта:

```text
mirror copied from tests/fixtures/passport-demo-dump
isolated daemon ready
tools/list: ... get_object_profile, get_register_writers, grep_code, grep_text ...
owned daemon stopped
draft imported without confirmation
draft markdown rendered
```

Профиль нашёл `Document.ПеремещениеПроб`, синоним `Перемещение проб`,
модуль базы с пустым `extension_name` и модуль
`extensions/Расш_Пробы`. `writes_to_registers`:
`AccumulationRegister.ОстаткиПроб`, `InformationRegister.ЦеныПроб`.

`grep_code` вернул 7 строк, `truncated: false`. Среди них XML и оба модуля.
Черновик: 9 пунктов, все `status: draft`. Владелец XML-путей не записан.

Повтор с чистого clone коммита `9b794a2bcd5f89e7ea2f205b1fed5956a8bd39ee`:
каталога `target/` не было, сборка той же командой дала тот же SHA-256
бинарника, свежие JSON, черновик и Markdown совпали с
`demo-showcase/passport-mcp/fresh/` байт в байт.

## Повтор по сохранённым ответам

Отдельный сценарий. Импорт `fresh/get_object_profile.tool.json` и
`fresh/grep_code.tool.json` дал тот же `draft.findings.json`. MCP в этом
повторе не вызывался.

## Ручная сверка одной находки

Открыт файл `Documents/ПеремещениеПроб/Ext/ObjectModule.bsl`.

- Строка 1: `Процедура ОбработкаПроведения(Отказ, РежимПроведения)`.
- Строка 3 совпала с цитатой `grep-004`.
- Строка 5: `Выполнить(ИмяМетода);`. Имя цели в тексте нет.

Подтверждена только `grep-004`. Владелец XML не назначался.
`reviewed/reviewed.passport.md` показывает одну подтверждённую запись базы.
Объявление регистра в подтверждённый раздел не попало.

## Regsorm 1.20.5

Статус: выполнен, не `NOT_RUN`.

- Релиз: `https://github.com/Regsorm/code-index-mcp/releases/tag/v1.20.5`.
- Архив `bsl-indexer-linux-x64.tar.gz`, SHA-256
  `1044a1b1f8ec09f72ee843dddfe98c1e8c43757f1c5b822b5a90ef6eb6d8ea53`.
- Бинарник SHA-256
  `7dbe43e0160d6824c856cb322b66f49062786d9cbb9c6c8752c35fd1c8b7c00b`.
- `--version`: `code-index 1.20.5`.

На том же зеркале `get_object_profile` вернул те же модули и те же
`writes_to_registers`. `grep_code` вернул те же 7 строк и добавил поля
`complete`, `file_annotations`, `search_usage`. Импорт этих двух JSON тоже
собрал черновик без подтверждений.

Дополнительно на 1.20.5 вызваны `get_register_writers`, `posting_map` и
`get_line_context`. На закреплённой сборке 0.45.0 инструмента `posting_map`
в `tools/list` нет. Подробности: `REGSORM.md`.
