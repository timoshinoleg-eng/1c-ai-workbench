# Start Here

Локальная точка входа в 1C AI Workbench: read-only анализ выгрузки конфигурации 1С 8.3 и сборка доказательного паспорта проведения документа.

## Первый запуск установленного пакета

Обычный ярлык открывает папку Workbench, а не редактор или скрипт.
Нужна инструкция `START_HERE.md`, не одноимённый скрипт `START_HERE.ps1`.
Если для Markdown нет просмотрщика, откройте `cmd` в этой папке и введите
`type START_HERE.md`. Если кириллица нечитаема, в этом окне `cmd` введите
`chcp 65001` и повторите чтение. Индексатор не запускается.
До любых действий убедитесь в происхождении, подписи и утверждённом SHA-256
пакета и индексатора; тестовый пакет не является клиентским релизом.

Если PowerShell работает в режиме Restricted, **не меняйте политику**.
Для новой чистой офлайн-установки с версионированным wheelhouse есть отдельный
вход `scripts/setup_offline_fresh.py` через заранее установленный одобренный
CPython 3.11 x64, только если действующая политика разрешает Python и
проверенный индексатор. Порядок, полный вызов и ограничения:
[docs/WINDOWS_EXE_INSTALLER.md](docs/WINDOWS_EXE_INSTALLER.md).
Этот вход не выполняет upgrade/repair и не делает PowerShell-меню доступным.
При блокировке политикой или незавершённой транзакции остановитесь и обратитесь
к администратору; не удаляйте ограничения и журналы.

## PowerShell-меню (только при разрешённой политике)

```powershell
.\START_HERE.ps1
```

Лаунчер открывает меню. Пункты 1 и 12 — настройка окружения (онлайн и офлайн), оба требуют утверждённого SHA-256 индексатора. Пункты 2–8 — проверки, индексация и отчёты. Пункт 9 открывает `docs\FIRST_10_MINUTES.md`, пункт 10 — `docs\MCP_SETUP_ASSISTANT.md`, пункт 11 — офлайн-страницу проверки паспорта `prototypes\workbench-desktop\review.html`. Пункт 0 — выход.

Само открытие PowerShell-меню не изменяет исходную выгрузку: лаунчер отклоняет небезопасные каталоги `generated` и `logs` до того, как станет доступен пункт, который пишет. Если остался файл `.setup-runtime.pending.json`, лаунчер останавливается с сообщением о незавершённой транзакции runtime: не запускайте клиентов и не удаляйте журнал вслепую.

## Паспорт документа: от выгрузки к результату

1. `scripts\35_export_preflight.py` — снимок и сверка выгрузки.
2. `scripts\33_collect_passport_review.py` — черновик находок из сохранённых MCP-ответов.
3. `prototypes\workbench-desktop\review.html` — офлайн-сверка и журнал решений эксперта.
4. `scripts\35_finalize_operator_passport.py` — повторная локальная проверка и итоговый паспорт.

Описание шагов: `docs\EXPORT_PREFLIGHT.md`, `docs\PASSPORT_REVIEW.md`, `docs\OPERATOR_DECISIONS_CONTRACT.md`, `docs\OPERATOR_PASSPORT.md`, `docs\DOCUMENT_PASSPORT.md`.

## Если стенд не готов

- `scripts\06_healthcheck.ps1` — шесть проверок готовности, отчёт в `generated\reports\readiness-report.md`.
- `docs\RECOVERY.md` — что делать, когда healthcheck красный.
- `docs\TROUBLESHOOTING_WINDOWS.md` — типовые проблемы Windows.

## Демонстрация

- `demo-showcase\README_DEMO.md`
- `docs\DEMO_RUNBOOK_SIMPLE.md`
