# Диагностика локального паспорта

В отдельной сессии PowerShell перед штатными вызовами 35_export_preflight.py,
33_collect_passport_review.py, 31_check_passport_links.py и
35_finalize_operator_passport.py установите `$env:WORKBENCH_PHASES = '1'`.
Для каждой команды используйте отдельный новый каталог вне выгрузки и новые
пути результатов. Пример для независимой сверки с существующим capture
(переменные задаёт оператор, каталог $run должен быть новым и приватным).

```powershell
New-Item -ItemType Directory -Path $run -ErrorAction Stop | Out-Null
$env:WORKBENCH_PHASES = '1'
try {
    python scripts/35_export_preflight.py verify --export-root $dump --baseline $capture --output "$run/verify.json" 2> "$run/verify.stderr"
    $code = $LASTEXITCODE
    Get-Content "$run/verify.stderr" | Where-Object { $_ -match '^\{"schema": "workbench.phase.v1"' } |
        ForEach-Object { $_ | ConvertFrom-Json } | Format-Table phase,event,elapsed_ns,error_type
    if ($code -ne 0) { throw "verify exit $code" }
} finally {
    Remove-Item Env:WORKBENCH_PHASES -ErrorAction SilentlyContinue
}
```

При обычном запуске событий нет. Сохраняйте stderr каждого процесса отдельно.
В нём также бывают обычные сообщения с путями и текстом ошибок. Не публикуйте
его без проверки. JSON-события содержат только служебные поля. В PowerShell 5.1
обработка native stderr может добавить оформление. Для точного потока запускайте
из cmd.exe с `set WORKBENCH_PHASES=1` и перенаправлением 2> в новый файл.

* at_ns — монотонные часы процесса. elapsed_ns — включённое время, наносекунды.
  Сопоставляйте start с return/complete либо error по вложенности. Не суммируйте
  пересекающиеся интервалы. Например, verify включает `_load_baseline`, `scan_snapshot`,
  проверку путей и при квалификации `_capture` с ещё одним `scan_snapshot`.
  Разница после вычитания прямых дочерних фаз включает сравнение и сериализацию
  манифеста. check_links включает verify, finalize включает свежий check_links.
* live/limits содержит daemon_seconds и rpc_seconds. Эти бюджеты действуют
  на готовность и каждый отдельный ответ. Они не ограничивают обход и копирование.
  daemon-ready/not_ready означает выход из ожидания без готовности, в том числе
  при выходе процесса. rpc-*/timeout означает истечение бюджета ответа.
  Незакрытый start локализует прерванный этап. Сверьте со штатной диагностикой.
* return фиксирует возврат функции, в том числе отказ по контракту. Всегда
  проверяйте exit code, status и полноту. Нельзя переиспользовать успешную
  проверку вместо следующей. Сравнивайте одинаковые канонические SHA, число
  файлов, размеры, версии Python, диски, глубину пути, лимиты, режим защиты
  и нагрузку. Запишите отдельно ручное время, длительность процесса и фоновые
  операции. Чередуйте версии в одинаковом окружении с новыми зеркалами.
