# Живое сравнение Workbench 0.45.0 и code-index 1.21.2

Оба ответа получены через локальный stdio на публичной синтетике. Для 0.45.0 использован штатный Workbench из #25; версия движка не подменялась. Сравнение относится к первому ответу `tools/list`, а не к документации или ожидаемым возможностям.

## Первый `tools/list`

| Версия | Инструментов | Нужные этому сценарию возможности |
|---|---:|---|
| Workbench 0.45.0 | 20 | `grep_code` и его `path_glob` доступны; `get_object_profile` и `get_event_subscriptions` отсутствуют |
| code-index 1.21.2 | 43 | `grep_code`, `path_glob`, `get_object_profile` и `get_event_subscriptions` доступны |

Фактические 20 инструментов 0.45.0:

`find_path`, `find_symbol`, `get_call_tree`, `get_callees`, `get_callers`, `get_class`, `get_file_summary`, `get_function`, `get_imports`, `get_stats`, `grep_body`, `grep_code`, `grep_text`, `health`, `list_files`, `read_file`, `search_class`, `search_function`, `search_text`, `stat_file`.

В 1.21.2 присутствуют все эти 20 и ещё 23: `bsl_sql`, `find_data_path`, `find_path_bsl`, `find_references`, `get_data_links`, `get_dcs_schema`, `get_event_subscriptions`, `get_form_handlers`, `get_line_context`, `get_node_structure`, `get_object_profile`, `get_object_structure`, `get_register_writers`, `get_role_rights`, `git_changed_files`, `git_changed_functions`, `git_changes_by_object`, `git_diff`, `git_log`, `git_show_file`, `posting_map`, `query_call_sites`, `search_terms`.

## Контракт `grep_code`

| Поле | 0.45.0 | 1.21.2 |
|---|---|---|
| `inputSchema.properties` | `context_lines`, `language`, `limit`, `path_glob`, `query`, `regex`, `repo` | те же поля плюс `glob`, `max_response_bytes`, `pattern`, `repos` |
| `inputSchema.required` | `repo` | пустой список |
| Основные поля ответа | `files`, `limit`, `shown`, `truncated` | те же поля плюс `complete`, `file_annotations`, `search_usage` |
| Форма MCP | текстовый JSON в `result.content` | текстовый JSON в `result.content` и дублирующий `result.structuredContent` |

На простой синтетике обе версии вернули одинаковые 11 строк с `truncated: false`. Дополнительные поля 1.21.2 не используются как автоматическое подтверждение находок.

## Более 100 совпадений в других документах

В выгрузку добавлен 101 посторонний документ с совпадением по `ОстаткиПроб`.

- **1.21.2, код 0:** профиль и подписка дали три приоритетных пути. Три отдельных `grep_code` с `path_glob` вернули 3, 2 и 2 строки; во всех `truncated: false`, `complete: true`. Найдены кандидаты в базе, расширении и обработчике подписки; глобальный поиск не выполнялся.
- **0.45.0, код 2:** глобальный `grep_code` вернул `limit: 100`, `shown: 100`, `truncated: true`. Профиль и подписки недоступны, поэтому приоритет известных модулей построить нельзя. Сохранён диагностический отчёт: код записи не проверен, а не «не найден».

Если в другой сборке профиль доступен, но `path_glob` отсутствует, команда использует глобальный поиск и явно пишет `выдача неполна`. При любом обрезанном ответе отсутствие кода не утверждается.

Все находки остаются `draft`. Это не полный граф; SHA-256 проверяет только цитируемые файлы, не всю выгрузку.
