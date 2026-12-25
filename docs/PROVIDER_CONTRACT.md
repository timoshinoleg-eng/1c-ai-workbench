<!--
SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
SPDX-License-Identifier: MIT
-->

# Контрактный прототип подключения модели

Это проверяемый mock-прогон, не живая приёмка. Живые статусы в
`docs/PROVIDER_ACCEPTANCE.md` остаются `NOT_RUN`. Gemini в этот прототип не входит.
Индексатор, паспорт, интерфейс и установщик не меняются. Облачный режим в примере
конфига выключен.

## Штатный клиент

В репозитории модель вызывает цикл
`tools/cockpit-app/src-tauri/src/llm.rs`. Он читает `LlmConfig`: `api_key`,
`base_url`, `model`. Запрос — `POST {base_url}/chat/completions` с
`Authorization: Bearer`, полями `model`, `messages`, `tools`, `tool_choice=auto`
и `temperature=0.2`. Ответ инструмента возвращается с `tool_call_id`.

Этот цикл не обменивает ключ авторизации GigaChat на токен доступа, не шлёт
`functions` и не повторяет запрос после 401. Подставить GigaChat одним
`base_url` нельзя. Совместимость с OpenAI у GigaChat частичная: страница
[Совместимость с OpenAI](https://developers.sber.ru/docs/ru/gigachat/guides/compatible-openai)
прямо говорит об ограничениях, а пример функций использует `functions`, не `tools`.

DeepSeek использует OpenAI-совместимый формат, но для штатного цикла
одной подстановки конфига недостаточно для проверенного tool roundtrip.
[Первый вызов](https://api-docs.deepseek.com/) задаёт `base_url`
`https://api.deepseek.com`, ключ и модель. Для вызова инструмента официальный
пример использует `tools` и возвращает результат с тем же `tool_call_id`:
[Tool Calls](https://api-docs.deepseek.com/guides/tool_calls/). Это совпадает
с макетом тела штатного цикла. Отдельный клиент DeepSeek не добавляется.
Совместимость не универсальная: у DeepSeek есть ещё форматы Anthropic и
Responses, а пример вызова инструмента выключает `thinking`. В действующем
API thinking включён по умолчанию ([Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion/)).
Штатный цикл не посылает `thinking`, не сохраняет `reasoning_content` и
теряет поле `type` при пересборке tool calls. До живой проверки эти
ограничения должны быть сняты или нужен проверенный внешний MCP-клиент.
Конфиг mock-прогона задаёт `thinking: disabled`, как в примере Tool Calls.
Обмен ключа на токен и повтор после 401 в контракте DeepSeek нет:
401 останавливает запрос.

## Что делает обвязка GigaChat

Конфиги с подставными значениями: `configs/providers/gigachat.example.json` и
`configs/providers/deepseek.example.json`. В обоих `cloud_mode` равен `false`.
Секрета в файлах нет. DeepSeek в этом прогоне использует то же тело
`tools` / `tool_call_id`, что и штатный цикл, и не получает обвязку GigaChat.

Прогон `scripts/provider_contract` не является вторым продуктовым клиентом.
Он проверяет контракт, который штатный цикл не закрывает:

1. `POST https://ngw.devices.sberbank.ru:9443/api/v2/oauth` с
   `Authorization: Basic <ключ авторизации>`, заголовком `RqUID` и `scope`.
   Страница совместимости в Python-примере пишет `Bearer` для того же обмена.
   Контракт берёт `Basic` из
   [Авторизация](https://developers.sber.ru/docs/ru/gigachat/api/authorization)
   (обновлено 4 декабря 2026).
2. Токен доступа действует 30 минут. Чат идёт на
   `https://api.giga.chat/v1/chat/completions` с `Authorization: Bearer <токен>`.
   Адрес `gigachat.devices.sberbank.ru` по этой странице перестаёт обрабатываться
   с 25 декабря 2026.
3. Вызов функции: массив `functions` и `function_call: auto`. В ответе
   `finish_reason: function_call`, `functions_state_id` и `function_call`.
   Результат возвращается сообщением `role: function`. Идентификатор состояния
   и `function_call.id`, если он пришёл, уходят обратно без замены.
   Официальный ответ v1 может не содержать `function_call.id`: отсутствие
   принимается, идентификатор не создаётся искусственно. Это проверяет
   отдельный синтетический регрессионный тест.
4. HTTP 401 на чате означает пустой или просроченный токен
   ([описание ошибок](https://developers.sber.ru/docs/ru/gigachat/api/errors-description)).
   Официальный SDK при 401 и наличии ключа получает новый токен
   ([Python SDK](https://developers.sber.ru/docs/ru/gigachain/tools/python/gigachat)).
   Прогон обновляет токен один раз и повторяет тот же запрос один раз. Второй
   401 останавливает прогон. 401 на обмене ключа чат не вызывает.
5. Проверка TLS не отключается. Для живого GigaChat нужен корневой сертификат
   НУЦ Минцифры: [сертификаты](https://developers.sber.ru/docs/ru/gigachat/certificates).

Один разрешённый инструмент — `read_fixture_line`. Он читает строку
`tests/fixtures/code-index-045` и возвращает владельца `base`, путь, номер
строки и текст. Задан конкретный относительный путь и строка, но не цитата.
Неизвестный инструмент, другая строка, повторный вызов или отсутствие
фактического вызова не считаются успешными. Итог требует точного равенства
четырёх полей `owner`, `path`, `line`, `text`, а не совпадения подстрок.
При выключенном облачном режиме запрос не уходит даже на локальный mock.

## Команда без внешней сети

```powershell
python scripts/31_run_provider_contract.py
```

Команда поднимает mock на `127.0.0.1`, подставляет синтетический ключ и не
читает `GIGACHAT_AUTHORIZATION_KEY` и `DEEPSEEK_API_KEY`. Не-loopback адрес
отклоняется. Для каждого провайдера отчёт отдельно пишет `MOCK_PASS` или
`MOCK_FAIL` и всегда `LIVE_NOT_RUN`. Ключ и токен не должны попасть в отчёт.

## Будущий живой прогон

Этот репозиторий живой прогон не выполняет: штатный runner принудительно
использует loopback и синтетический ключ. Оператор делает его отдельно через
проверенный клиент, только на публичной фикстуре `tests/fixtures/code-index-045`.

1. Сначала без модели: `python scripts/28_verify_mcp_stdio.py --binary <бинарник>`.
   Нужны `FIRST_LIST_PROFILE True`, `READ_SOURCE_LINE_PASS` и
   `PROFILE_CONTENT_PASS`. Иначе остановиться.
2. Скопировать пример конфига вне репозитория и включить облако только в этой
   копии. Секрет задать в окружении, не в файле и не в промпте.
   - GigaChat: `GIGACHAT_AUTHORIZATION_KEY` — ключ авторизации из кабинета,
     не токен доступа. Scope примера — `GIGACHAT_API_PERS`; для другого
     договора scope меняется явно. Установить сертификат НУЦ и не отключать
     проверку TLS.
   - DeepSeek: `DEEPSEEK_API_KEY`. В клиенте указать
     `https://api.deepseek.com` и модель `deepseek-flash`. Отдельный адрес
     для обмена токена не нужен.
3. Успех — не HTTP 200. В трассе есть вызов инструмента, а в ответе владелец,
   путь, номер строки и точная цитата совпадают с эталоном, снятым из исходника
   до промпта. Полный критерий двух вызовов остаётся в
   `docs/PROVIDER_ACCEPTANCE.md`. Ошибка авторизации, ошибка MCP и неверный
   ответ записываются раздельно. На другого провайдера молча не переключаться.
