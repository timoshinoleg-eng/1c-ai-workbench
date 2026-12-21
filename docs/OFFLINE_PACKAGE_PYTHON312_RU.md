# Офлайн-пакет для Windows x64 и Python 3.12

Этот документ описывает только штатный путь `scripts\setup.ps1 -Offline`.
Он не создаёт новый установщик, не публикует релиз и не заменяет проверку на
чистой Windows. Бинарники и wheel-файлы остаются в `dist` и не коммитятся.

## Граница проверки

Успешная сетевая подготовка wheelhouse не означает успешную офлайн-установку.
Полный PASS допустим только на независимой чистой Windows x64 с 64-bit CPython
3.12, новым профилем без pip cache, каталогом с пробелами и кириллицей и
фактически отключенной сетью. Прокси на закрытый порт или `--no-index` сами по
себе являются лишь изоляцией на уровне процесса/pip, а не доказательством
отсутствия сети у ОС.

Входные pin и происхождение артефактов находятся в
`configs\offline-package-python312.json`. Манифест отдельно фиксирует SHA базового
коммита, production lock, все сгенерированные списки wheelhouse и источник EXE.
Источник CI-артефакта индексатора — коммит
`8c0e19624ac43c02e8aec1b472ed59b75d1249d0`, а не базовый коммит этой ветки.

## 1. Сетевая подготовка

Нужны Windows x64, CPython 3.12 x64 и доступ к PyPI. Использовать чистый
LF-checkout (`core.autocrlf=false`): pin рассчитан по каноническому содержимому
Git, и CRLF-копия должна остановиться на первой же сверке lock. Выполнить из
корня проверяемой ветки:

```powershell
$ErrorActionPreference = "Stop"
$Root = (Get-Location).Path
$Pin = Get-Content -Raw ".\configs\offline-package-python312.json" | ConvertFrom-Json
$LockHash = (Get-FileHash ".\requirements-production.lock" -Algorithm SHA256).Hash.ToLowerInvariant()
if ($LockHash -ne $Pin.production_lock.sha256) { throw "Production lock pin mismatch" }

.\scripts\23_prepare_offline_wheelhouse.ps1 -WorkbenchRoot $Root -PythonExe "python"
$Package = Join-Path $Root "dist\offline-package-python312"
New-Item -ItemType Directory -Force -Path $Package | Out-Null
Copy-Item -Recurse -Force ".\dist\offline-wheelhouse" (Join-Path $Package "offline-wheelhouse")
$SourceZip = Join-Path $Package "workbench-source.zip"
git archive --format=zip --output="$SourceZip" HEAD
```

`23_prepare_offline_wheelhouse.ps1` использует `--require-hashes`,
`--only-binary=:all:` и только `requirements-production.lock`. Результат содержит:

- `SHA256SUMS.txt` — полный список файлов wheelhouse и их SHA-256;
- `wheelhouse-metadata.json` — CPython ABI, архитектуру, wheel count и SHA lock;
- `THIRD_PARTY_PYTHON.json` — имя, версию, wheel filename и SHA каждого пакета;
- `THIRD_PARTY_NOTICES.txt` — лицензионные уведомления.

Сверить подготовленный wheelhouse с проверяемым манифестом:

```powershell
$Wheelhouse = Join-Path $Package "offline-wheelhouse"
$Metadata = Get-Content -Raw (Join-Path $Wheelhouse "wheelhouse-metadata.json") | ConvertFrom-Json
if ($Metadata.python_abi -ne "cp312" -or $Metadata.architecture -ne "windows-x64") { throw "Wrong wheelhouse target" }
if ($Metadata.lock_sha256 -ne $Pin.production_lock.sha256) { throw "Wheelhouse lock mismatch" }
if ($Metadata.wheel_count -ne $Pin.wheelhouse.wheel_count) { throw "Wheel count mismatch" }
foreach ($Pair in @(
  @("checksum_manifest", "checksum_manifest_sha256"),
  @("metadata", "metadata_sha256"),
  @("versions_and_wheel_hashes", "versions_and_wheel_hashes_sha256"),
  @("notices", "notices_sha256")
)) {
  $Name = $Pin.wheelhouse.($Pair[0])
  $Expected = $Pin.wheelhouse.($Pair[1])
  $Actual = (Get-FileHash (Join-Path $Wheelhouse $Name) -Algorithm SHA256).Hash.ToLowerInvariant()
  if ($Actual -ne $Expected) { throw "Manifest hash mismatch: $Name" }
}
```

### Индексатор: подтверждённый CI-артефакт

Скачать артефакт `bsl-indexer-windows-x64` из успешного CI-run
`50826215651` (artifact ID `17448422943`) через авторизованный GitHub UI/API.
Не использовать `v0.9.0-pilot`: фактическая версия его EXE — `code-index 0.42.2`.

После скачивания ZIP:

```powershell
$IndexerZip = "<путь>\bsl-indexer-windows-x64.zip"
$ZipHash = (Get-FileHash -LiteralPath $IndexerZip -Algorithm SHA256).Hash.ToLowerInvariant()
if ($ZipHash -ne $Pin.indexer.archive_sha256) { throw "Indexer ZIP checksum mismatch" }
$IndexerInput = Join-Path $Package "indexer"
Expand-Archive -LiteralPath $IndexerZip -DestinationPath $IndexerInput -Force
$Binary = Join-Path $IndexerInput "bsl-indexer.exe"
$ChecksumFile = Join-Path $IndexerInput "bsl-indexer.exe.sha256"
$IndexerSha256 = ((Get-Content -Raw -LiteralPath $ChecksumFile) -split "\s+")[0].ToLowerInvariant()
$BinaryHash = (Get-FileHash -LiteralPath $Binary -Algorithm SHA256).Hash.ToLowerInvariant()
if ($BinaryHash -ne $IndexerSha256) { throw "Indexer EXE checksum mismatch" }
$IndexerVersion = (& $Binary --version | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $IndexerVersion -ne $Pin.indexer.expected_version) { throw "Indexer version mismatch" }
Copy-Item -LiteralPath $IndexerZip -Destination (Join-Path $Package "bsl-indexer-windows-x64.zip") -Force
```

SHA EXE получается из checksum-файла внутри ZIP, целостность которого уже
проверена по дайджесту GitHub, и дополнительно сохраняется вместе с пакетом:

```powershell
[ordered]@{
  schema_version = 1
  source_commit = (git rev-parse HEAD).Trim()
  production_lock_sha256 = $LockHash
  wheelhouse_sha256sums = $Pin.wheelhouse.checksum_manifest_sha256
  indexer_origin = $Pin.indexer.origin
  indexer_workflow_run_id = $Pin.indexer.workflow_run_id
  indexer_artifact_id = $Pin.indexer.artifact_id
  indexer_source_commit = $Pin.indexer.source_commit
  indexer_archive_sha256 = $ZipHash
  indexer_binary_sha256 = $BinaryHash
  indexer_version = $IndexerVersion
} | ConvertTo-Json | Set-Content -Encoding utf8 (Join-Path $Package "package-manifest.json")
```

Передать на тестовую машину нужно `workbench-source.zip`, `offline-wheelhouse`,
ZIP индексатора и `package-manifest.json`. EXE и wheel-файлы не добавлять в Git.

## 2. Чистая офлайн-установка

До этого шага скопировать пакет, затем отключить сетевой адаптер независимой VM.
Не использовать живой HP-стенд. Пример целевого каталога специально содержит
пробелы и кириллицу:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
$ErrorActionPreference = "Stop"
$Target = "C:\offline проверка\чистый пакет"
$Package = "<перенесённый пакет>"
New-Item -ItemType Directory -Force -Path $Target | Out-Null
Expand-Archive -LiteralPath (Join-Path $Package "workbench-source.zip") -DestinationPath $Target
Copy-Item -Recurse -Force (Join-Path $Package "offline-wheelhouse") (Join-Path $Target "offline-wheelhouse")
$ReleaseDir = Join-Path $Target "tools\code-index-mcp\target\release"
New-Item -ItemType Directory -Force -Path $ReleaseDir | Out-Null
$IndexerInput = Join-Path $Target "generated\verified-indexer"
Expand-Archive -LiteralPath (Join-Path $Package "bsl-indexer-windows-x64.zip") -DestinationPath $IndexerInput -Force
Copy-Item -LiteralPath (Join-Path $IndexerInput "bsl-indexer.exe") -Destination $ReleaseDir

$PackageManifest = Get-Content -Raw (Join-Path $Package "package-manifest.json") | ConvertFrom-Json
$IndexerSha256 = $PackageManifest.indexer_binary_sha256
Set-Location -LiteralPath $Target
$env:PIP_NO_CACHE_DIR = "1"
.\scripts\setup.ps1 -Offline -Wheelhouse ".\offline-wheelhouse" -IndexerSha256 $IndexerSha256
```

Без `-SkipBinaryDownload` штатный setup проверяет SHA-256 уже размещённого EXE и
точное `--version`. При отсутствии EXE `-Offline` завершается без попытки
скачивания. pip получает `--no-index --find-links` и не обновляется.

## 3. Smoke #36 и содержательный запрос

После успешного setup:

```powershell
.\scripts\35_smoke_python_mcp.ps1 -WorkbenchRoot $Target -TimeoutSec 30
if ($LASTEXITCODE -ne 0) { throw "Python MCP smoke failed" }
```

Для help-index допустим NOT_RUN только при отсутствии публичной `.hbk`-фикстуры;
остальные FAIL недопустимы. Затем отдельный запрос к Rust-индексу только на
публичной фикстуре:

```powershell
$Fixture = Join-Path $Target "generated\offline-public-fixture"
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Fixture) | Out-Null
Copy-Item -Recurse -Force ".\tests\fixtures\code-index-045" $Fixture
$Binary = Join-Path $Target "tools\code-index-mcp\target\release\bsl-indexer.exe"
& $Binary index $Fixture --force
if ($LASTEXITCODE -ne 0) { throw "Fixture indexing failed" }
$Query = (& $Binary query "РассчитатьСумму" --path $Fixture --language bsl --json | Out-String) | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or @($Query.functions).Count -ne 1 -or $Query.functions[0].name -ne "РассчитатьСумму") {
  throw "Meaningful index query failed"
}
```

## 4. Отдельные негативные проверки

Каждую проверку выполнять в отдельной новой копии исходного архива с новым
`.venv`; бинарник можно пропустить через `-SkipBinaryDownload`, поскольку здесь
проверяется только ранний отказ wheelhouse.

### Отсутствует wheel

В копии wheelhouse удалить один `.whl`, оставив его строку в `SHA256SUMS.txt`:

```powershell
.\scripts\setup.ps1 -Offline -SkipBinaryDownload -Wheelhouse ".\offline-wheelhouse"
```

Ожидается ненулевой результат до pip install и сообщение
`Wheelhouse file listed in manifest is missing: <путь>`. Это PASS негативного
теста, а не PASS установки.

### Несовпадение SHA-256

В другой копии изменить один байт любого `.whl`, не меняя `SHA256SUMS.txt`, и
повторить ту же команду. Ожидается ненулевой результат до pip install и сообщение
`Wheelhouse checksum mismatch for <имя>`. Это PASS негативного теста.

## 5. Протокол результата

Для каждого пункта записать HEAD SHA, команду, фактические `PASS`, `FAIL` или
`NOT_RUN`, версию ОС/Python/PowerShell, отсутствие исходного `.venv` и pip cache,
а также фактический способ изоляции. Если сеть была заблокирована только
переменными окружения или pip, итог всей чистой офлайн-проверки остаётся
`NOT_RUN`, а не полным PASS.
