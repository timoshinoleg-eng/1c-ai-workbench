# Локальная проверка scripts\34_collect_passport_review.ps1.
# Запускается из Windows CI после сборки проверенного индексатора.
[CmdletBinding()]
param(
  [string]$Binary = "",
  [string]$WorkRoot = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Launcher = Join-Path $RepoRoot "scripts\34_collect_passport_review.ps1"
# The citation-only golden export has no Configuration.xml. A successful
# get_object_profile requires a genuine Designer metadata header.
$Fixture = Join-Path $RepoRoot "tests\fixtures\collector-wrapper-designer"
$CitationOnlyFixture = Join-Path $RepoRoot "tests\fixtures\document-passport\export"
$Collector = Join-Path $RepoRoot "scripts\33_collect_passport_review.py"
if (-not $Binary) {
  $Binary = Join-Path $RepoRoot "tools\code-index-mcp\target\release\bsl-indexer.exe"
}
if (-not $WorkRoot) {
  $tempRoot = if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { $env:TEMP }
  $WorkRoot = Join-Path $tempRoot ("1с пилот lf " + [guid]::NewGuid().ToString())
}
# Do not turn a runner's 8.3 alias into a product failure or weaken alias safeguards.
if ($WorkRoot -match '(?:^|[\\/])[^\\/]*~[0-9]+(?:[.\\/]|$)') {
  throw "Укажите -WorkRoot с полным длинным путём, без коротких имён 8.3."
}

function Assert-True([bool]$Condition, [string]$Message) {
  if (-not $Condition) {
    throw $Message
  }
}

function Read-Utf8([string]$Path) {
  return [System.IO.File]::ReadAllText($Path, [System.Text.UTF8Encoding]::new($false))
}

function Get-FileSha256([string]$Path) {
  $sha = [System.Security.Cryptography.SHA256]::Create()
  $stream = [System.IO.File]::Open($Path, "Open", "Read", "Read")
  try {
    return ([BitConverter]::ToString($sha.ComputeHash($stream))).Replace("-", "")
  } finally {
    $stream.Dispose()
    $sha.Dispose()
  }
}

function Get-TreeHashes([string]$Root) {
  $map = @{}
  Get-ChildItem -LiteralPath $Root -Recurse -File | Sort-Object FullName | ForEach-Object {
    $rel = $_.FullName.Substring($Root.Length).TrimStart("\").Replace("\", "/")
    $map[$rel] = Get-FileSha256 $_.FullName
  }
  return $map
}

function Assert-SameBytes([byte[]]$Before, [byte[]]$After, [string]$Message) {
  Assert-True ($Before.Length -eq $After.Length) "$Message : длина $($Before.Length) и $($After.Length)"
  for ($i = 0; $i -lt $Before.Length; $i++) {
    if ($Before[$i] -ne $After[$i]) {
      throw "$Message : отличается байт $i"
    }
  }
}

function Assert-SameTree([hashtable]$Before, [hashtable]$After, [string]$Label) {
  Assert-True ($Before.Count -eq $After.Count) "$Label : число файлов изменилось ($($Before.Count) -> $($After.Count))"
  foreach ($key in $Before.Keys) {
    Assert-True ($After.ContainsKey($key)) "$Label : исчез файл $key"
    Assert-True ($Before[$key] -eq $After[$key]) "$Label : изменился файл $key"
  }
}

function Invoke-Launcher {
  param(
    [Parameter(Mandatory = $true)][string]$ExportRoot,
    [Parameter(Mandatory = $true)][string]$Document,
    [Parameter(Mandatory = $true)][string]$BinaryPath,
    [Parameter(Mandatory = $true)][string]$Output,
    [string]$Pattern,
    [string]$Preflight,
    [switch]$PassPattern
  )
  $invokeArgs = @{
    ExportRoot = $ExportRoot
    Document = $Document
    Binary = $BinaryPath
    Output = $Output
    SnapshotDate = "2026-12-21"
  }
  if ($PassPattern) {
    $invokeArgs["Pattern"] = $Pattern
  }
  if ($PSBoundParameters.ContainsKey("Preflight")) {
    $invokeArgs["Preflight"] = $Preflight
  }
  $stdout = @()
  $code = $null
  try {
    $stdout = @(& $Launcher @invokeArgs 2>&1 | ForEach-Object { "$_" })
    $code = $LASTEXITCODE
  } catch {
    $stdout += "$_"
    $code = $LASTEXITCODE
  }
  return @{
    Code = $code
    Stdout = ($stdout -join "`n")
  }
}

# Execute the actual argument quoting and ProcessStartInfo helpers without
# entering the wrapper or starting the indexer. The child records argv exactly.
$tokens = $null
$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Launcher, [ref]$tokens, [ref]$parseErrors)
Assert-True ($parseErrors.Count -eq 0) "Скрипт не проходит синтаксический разбор"
foreach ($name in @("Quote-WindowsArgument", "Invoke-Collector")) {
  $definition = $ast.Find({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name }, $true)
  Assert-True ($null -ne $definition) "Нет функции $name"
  . ([scriptblock]::Create($definition.Extent.Text))
}
$argTemp = Join-Path ([IO.Path]::GetTempPath()) ("wb-argv-" + [guid]::NewGuid().ToString() + ".json")
$probeArguments = @('C:\путь с пробелом\', 'C:\кириллица\значение ', 'a\\"b', '', 'quoted"word', 'tail\\')
try {
  # Windows PowerShell 5.1 emits a top-level JSON array as a single pipeline
  # object, unlike newer versions. Use an object envelope so that the exact
  # child argv is compared without a version-dependent extra array layer.
  $argCode = Invoke-Collector (Get-Command python).Source (@('-c', 'import sys,json; open(sys.argv[1],"x",encoding="utf-8").write(json.dumps({"argv":sys.argv[2:]},ensure_ascii=False))', $argTemp) + $probeArguments)
  Assert-True ($argCode -eq 0) "Проверка argv завершилась кодом $argCode"
  $decoded = ConvertFrom-Json (Read-Utf8 $argTemp)
  Assert-True ($decoded.argv -is [array]) "Дочерний процесс не вернул массив argv."
  $received = $decoded.argv
  Assert-True ($received.Count -eq $probeArguments.Count) "Число аргументов изменилось: ожидалось $($probeArguments.Count), получено $($received.Count)."
  for ($i = 0; $i -lt $received.Count; $i++) {
    Assert-True ($received[$i] -ceq $probeArguments[$i]) "Аргумент $i изменился"
  }
} finally {
  if (Test-Path -LiteralPath $argTemp) { Remove-Item -LiteralPath $argTemp }
}
Write-Output "CASE windows-argv exact"

Assert-True (Test-Path -LiteralPath $Launcher) "Нет лаунчера: $Launcher"
Assert-True (Test-Path -LiteralPath $Fixture) "Нет публичной фикстуры: $Fixture"
Assert-True (Test-Path -LiteralPath $Binary) "Нет штатного bsl-indexer.exe: $Binary"

$launcherText = Read-Utf8 $Launcher
Assert-True (-not $launcherText.Contains("ОстаткиПроб|ЦеныПроб")) "Лаунчер всё ещё содержит демо-фильтр по умолчанию."
Assert-True ($launcherText.Contains('ContainsKey("Pattern")')) "Лаунчер не отличает явный -Pattern от его отсутствия."

# The default comes from the user-visible contract, not brittle Python-source
# formatting. Assert the runtime run.json field against it.
$generalPattern = "(?i:Движения|Регистры|Выполнить|Вычислить)"

function Read-RawGrepResponses([string]$OutputRoot) {
  $raw = Join-Path $OutputRoot "raw"
  $responses = @(Get-ChildItem -LiteralPath $raw -File | Where-Object {
    $_.Name -match '^grep_code(\.target-[0-9]+)?\.stdio\.json$'
  } | Sort-Object Name)
  Assert-True ($responses.Count -gt 0) "Не сохранено ни одного сырого grep_code"
  return (($responses | ForEach-Object { Read-Utf8 $_.FullName }) -join "`n")
}

$version = (& $Binary --version 2>&1 | ForEach-Object { "$_" }) -join "`n"
Assert-True ($version -match "0\.45\.0") "Ожидался штатный Workbench 0.45.0, получено: $version"

$sourceHashes = Get-TreeHashes $Fixture
$export = Join-Path $WorkRoot "выгрузка приход"
$filteredOutput = Join-Path $WorkRoot "результаты явный фильтр"
if (Test-Path -LiteralPath $WorkRoot) {
  throw "Выберите новый WorkRoot для теста; существующие результаты не удаляются."
}
New-Item -ItemType Directory -Force -Path $export | Out-Null
Get-ChildItem -LiteralPath $Fixture -Force | Copy-Item -Destination $export -Recurse -Force
$copiedModule = Join-Path $export "Documents\ПриходТовара\Ext\ObjectModule.bsl"
Assert-True (Test-Path -LiteralPath $copiedModule) "Публичный модуль не скопирован в $copiedModule"
$exportHashes = Get-TreeHashes $export

$candidate = "Движения.ОстаткиТоваров.Добавить"
$promotedOutput = Join-Path $WorkRoot "результаты без фильтра"
$plain = Invoke-Launcher -ExportRoot $export -Document "Document.ПриходТовара" -BinaryPath $Binary -Output $promotedOutput
Assert-True ($plain.Code -eq 0) "Штатный сбор завершился кодом $($plain.Code).`n$($plain.Stdout)"
$grepText = Read-RawGrepResponses $promotedOutput
$runPath = Join-Path $promotedOutput "run.json"
$run = (Read-Utf8 $runPath) | ConvertFrom-Json
$reviewPath = Join-Path $promotedOutput "review.md"
$review = Read-Utf8 $reviewPath
Assert-True ($grepText.Contains($candidate)) "Общий поиск не нашёл $candidate"
Assert-True ($grepText.Contains("Documents/ПриходТовара/Ext/ObjectModule.bsl")) "grep не указывает модуль ПриходТовара"
Assert-True ($run.pattern -eq $generalPattern) "pattern='$($run.pattern)', ожидался '$generalPattern'"
Assert-True ($run.preflight_status -eq "exploratory_unqualified") "Без preflight прогон не должен считаться квалифицированным"
Assert-True ($review.Contains("Document.ПриходТовара")) "Отчёт не называет документ"
Assert-True (-not $review.Contains("ПеремещениеПроб")) "Отчёт подмешал демо-документ"
Assert-True (-not $review.Contains("ОстаткиПроб")) "Отчёт подмешал демо-регистр"
Assert-True ($review.Contains($candidate)) "Холодный запуск не показал код-кандидат в review.md"
Assert-True ($plain.Stdout.Contains("REVIEW=$reviewPath")) "Штатный сбор не напечатал REVIEW"
Assert-True ($plain.Stdout.Contains("EXIT=0")) "Штатный сбор не напечатал EXIT=0"
Write-Output "CASE stock first-attempt exit=0 review=$reviewPath"
Assert-SameTree $exportHashes (Get-TreeHashes $export) "Копия публичной фикстуры"
Assert-SameTree $sourceHashes (Get-TreeHashes $Fixture) "Исходная публичная фикстура"

# Negative: the old citation-only export contains BSL but no configuration
# metadata. It must not yield a normal report for a document without header.
$citationOnlyExport = Join-Path $WorkRoot "выгрузка без метаданных"
New-Item -ItemType Directory -Force -Path $citationOnlyExport | Out-Null
$citationSourceHashes = Get-TreeHashes $CitationOnlyFixture
Get-ChildItem -LiteralPath $CitationOnlyFixture -Force | Copy-Item -Destination $citationOnlyExport -Recurse -Force
$citationHashes = Get-TreeHashes $citationOnlyExport
$citationOnlyOutput = Join-Path $WorkRoot "результаты без метаданных"
$citationOnly = Invoke-Launcher -ExportRoot $citationOnlyExport -Document "Document.ПриходТовара" -BinaryPath $Binary -Output $citationOnlyOutput
Assert-True ($citationOnly.Code -eq 1) "Профиль без метаданных должен быть отклонён: $($citationOnly.Code). $($citationOnly.Stdout)"
Assert-True ($citationOnly.Stdout.Contains("EXIT=1")) "Отказ не напечатал EXIT=1"
Assert-True (-not $citationOnly.Stdout.Contains("REVIEW=")) "Отказ напечатал фиктивный REVIEW"
$citationProfile = Join-Path $citationOnlyOutput "raw\get_object_profile.stdio.json"
Assert-True (Test-Path -LiteralPath $citationProfile) "Не сохранён сырой ответ о профиле."
$citationProfileResponse = (Read-Utf8 $citationProfile) | ConvertFrom-Json
$citationResult = ($citationProfileResponse.result.content[0].text | ConvertFrom-Json).result
Assert-True ($citationResult.found -is [bool] -and -not $citationResult.found) "Ожидался явный found:false от индексатора."
foreach ($filename in @("findings.json", "review.md", "passport.md", "run.json", "link-check.json")) {
  Assert-True (-not (Test-Path -LiteralPath (Join-Path $citationOnlyOutput $filename))) "Отказ создал $filename"
}
Assert-True ((Read-Utf8 ($citationOnlyOutput + ".exit-code.txt")).StartsWith("1")) "Неверный код в sidecar."
Assert-SameTree $citationHashes (Get-TreeHashes $citationOnlyExport) "Срез без метаданных"
Assert-SameTree $citationSourceHashes (Get-TreeHashes $CitationOnlyFixture) "Исходная golden-фикстура"
Write-Output "CASE missing-metadata found=false exit=1 no-review"

$explicit = "ТокенКоторогоНетВФикстуре"
$filtered = Invoke-Launcher -ExportRoot $export -Document "Document.ПриходТовара" -BinaryPath $Binary -Output $filteredOutput -Pattern $explicit -PassPattern
$filteredGrep = Read-RawGrepResponses $filteredOutput
$filteredRun = (Read-Utf8 (Join-Path $filteredOutput "run.json")) | ConvertFrom-Json
Assert-True ($filtered.Code -eq 0) "Явный фильтр завершился кодом $($filtered.Code)"
Assert-True ($filteredRun.pattern -eq $explicit) "Явный фильтр не записан в run.json: '$($filteredRun.pattern)'"
Assert-True (-not $filteredGrep.Contains($candidate)) "Явный фильтр не отключил общий поиск: grep всё ещё содержит код-кандидат"
Assert-SameTree $exportHashes (Get-TreeHashes $export) "Копия публичной фикстуры после явного фильтра"

$promotedSidecar = $promotedOutput + ".exit-code.txt"
$promotedCodeText = Read-Utf8 $promotedSidecar
Assert-True ($promotedCodeText.StartsWith("0")) "Сохранённый код штатного сбора не 0: $promotedCodeText"
$reviewBefore = [System.IO.File]::ReadAllBytes($reviewPath)
$codeBefore = [System.IO.File]::ReadAllBytes($promotedSidecar)
$treeBefore = Get-TreeHashes $promotedOutput
$again = Invoke-Launcher -ExportRoot $export -Document "Document.ПриходТовара" -BinaryPath $Binary -Output $promotedOutput
Assert-True ($again.Code -eq 1) "Повторный запуск завершился кодом $($again.Code)"
Assert-True (-not ($again.Stdout.Contains("REVIEW="))) "Повторный запуск напечатал REVIEW при отсутствии нового отчёта: $($again.Stdout)"
Assert-SameBytes $reviewBefore ([System.IO.File]::ReadAllBytes($reviewPath)) "Повторный запуск изменил review.md"
Assert-SameBytes $codeBefore ([System.IO.File]::ReadAllBytes($promotedSidecar)) "Повторный запуск изменил код предыдущей попытки"
Assert-SameTree $treeBefore (Get-TreeHashes $promotedOutput) "Повторный запуск изменил каталог результата"
Write-Output "CASE rerun exit=1 bytes-unchanged"

$missingBinary = Join-Path $WorkRoot "нет такого индекса.exe"
$diagnosticOutput = Join-Path $WorkRoot "результаты диагностика"
$diagnostic = Invoke-Launcher -ExportRoot $export -Document "Document.ПриходТовара" -BinaryPath $missingBinary -Output $diagnosticOutput
$diagnosticReview = Join-Path $diagnosticOutput "review.md"
Assert-True ($diagnostic.Code -eq 2) "Диагностика завершилась кодом $($diagnostic.Code).`n$($diagnostic.Stdout)"
Assert-True (Test-Path -LiteralPath $diagnosticReview) "Диагностика не сохранила review.md"
Assert-True ($diagnostic.Stdout.Contains("REVIEW=$diagnosticReview")) "Диагностика не показала отчёт"
Assert-True ($diagnostic.Stdout.Contains("EXIT=2")) "Диагностика не напечатала EXIT=2"
Assert-True (-not ($diagnostic.Stdout.Contains("EXIT=0"))) "Диагностика замаскирована под успех"
$diagnosticText = Read-Utf8 $diagnosticReview
Assert-True ($diagnosticText.Contains("индекс недоступен")) "Диагностический отчёт не говорит, что индекс недоступен"
$diagnosticSidecar = Read-Utf8 ($diagnosticOutput + ".exit-code.txt")
Assert-True ($diagnosticSidecar.StartsWith("2")) "Сохранённый диагностический код не 2: $diagnosticSidecar"
Write-Output "CASE diagnostic exit=2 review=$diagnosticReview"

$badExport = Join-Path $WorkRoot "нет такой выгрузки"
$badOutput = Join-Path $WorkRoot "результаты неверный путь"
$invalid = Invoke-Launcher -ExportRoot $badExport -Document "Document.ПриходТовара" -BinaryPath $Binary -Output $badOutput
Assert-True ($invalid.Code -eq 1) "Неверный путь завершился кодом $($invalid.Code)"
Assert-True (-not ($invalid.Stdout.Contains("REVIEW="))) "Неверный путь напечатал фиктивный REVIEW: $($invalid.Stdout)"
Assert-True ($invalid.Stdout.Contains("EXIT=1")) "Неверный путь не напечатал EXIT=1"
Assert-True (-not (Test-Path -LiteralPath $badOutput)) "Неверный путь создал папку результата"
Write-Output "CASE invalid exit=1 no-review"

Push-Location -LiteralPath $export
try {
  $relative = Invoke-Launcher -ExportRoot "." -Document "Document.ПриходТовара" -BinaryPath $Binary -Output "результаты внутри"
  $nested = Invoke-Launcher -ExportRoot "." -Document "Document.ПриходТовара" -BinaryPath $Binary -Output "Documents\..\внутри выгрузки"
} finally {
  Pop-Location
}
Assert-True ($relative.Code -eq 1) "Относительный путь внутри выгрузки завершился кодом $($relative.Code)"
Assert-True (-not ($relative.Stdout.Contains("REVIEW="))) "Относительный путь напечатал REVIEW: $($relative.Stdout)"
Assert-True (-not (Test-Path -LiteralPath (Join-Path $export "результаты внутри"))) "Внутри выгрузки создана папка результата"
Assert-True (-not (Test-Path -LiteralPath (Join-Path $export "результаты внутри.exit-code.txt"))) "Внутри выгрузки создан файл кода"
Assert-True ($nested.Code -eq 1) "Нормализованный относительный путь завершился кодом $($nested.Code)"
Assert-True (-not (Test-Path -LiteralPath (Join-Path $export "внутри выгрузки"))) "Нормализация .. поместила результат в выгрузку"
Assert-True (-not (Test-Path -LiteralPath (Join-Path $export "внутри выгрузки.exit-code.txt"))) "Нормализация .. поместила файл кода в выгрузку"
Assert-SameTree $exportHashes (Get-TreeHashes $export) "Выгрузка изменилась после отказов"
Write-Output "CASE relative-inside exit=1"

# No engine startup is needed for these safety refusals.
$shortAliasOutput = Join-Path $WorkRoot "alias~1"
$shortAlias = Invoke-Launcher -ExportRoot $export -Document "Document.ПриходТовара" -BinaryPath $Binary -Output $shortAliasOutput
Assert-True ($shortAlias.Code -eq 1) "Короткий компонент пути должен быть отклонён"
Assert-True (-not (Test-Path -LiteralPath $shortAliasOutput)) "Короткий компонент создал папку результата"
Assert-True (-not (Test-Path -LiteralPath ($shortAliasOutput + ".exit-code.txt"))) "Короткий компонент создал файл кода"
Write-Output "CASE short-alias exit=1"

$priorOnly = Join-Path $WorkRoot "результаты старый код"
$priorSidecar = $priorOnly + ".exit-code.txt"
[IO.File]::WriteAllBytes($priorSidecar, [byte[]](50, 13, 10))
$priorBytes = [IO.File]::ReadAllBytes($priorSidecar)
$prior = Invoke-Launcher -ExportRoot $export -Document "Document.ПриходТовара" -BinaryPath $Binary -Output $priorOnly
Assert-True ($prior.Code -eq 1) "Существующий sidecar без папки должен блокировать запуск"
Assert-True (-not (Test-Path -LiteralPath $priorOnly)) "Существующий sidecar не заблокировал сбор"
Assert-SameBytes $priorBytes ([IO.File]::ReadAllBytes($priorSidecar)) "Существующий sidecar перезаписан"

$drive = [IO.Path]::GetPathRoot($export)
$rootOutput = Join-Path $WorkRoot "результаты корень диска"
$rootDenied = Invoke-Launcher -ExportRoot $drive -Document "Document.ПриходТовара" -BinaryPath $Binary -Output $rootOutput
Assert-True ($rootDenied.Code -eq 1) "Корень диска должен быть отклонён"
Assert-True (-not (Test-Path -LiteralPath ($rootOutput + ".exit-code.txt"))) "Отказ корня создал sidecar"
Assert-True (-not (Test-Path -LiteralPath $rootOutput)) "Отказ корня создал папку"

# Junction points inside the export: reject without touching source.
$junction = Join-Path $WorkRoot "переход в выгрузку"
New-Item -ItemType Junction -Path $junction -Target $export | Out-Null
try {
  $aliasOutput = Join-Path $junction "результаты"
  $aliasDenied = Invoke-Launcher -ExportRoot $export -Document "Document.ПриходТовара" -BinaryPath $Binary -Output $aliasOutput
  Assert-True ($aliasDenied.Code -eq 1) "Junction в выгрузку не отклонён"
  Assert-True (-not (Test-Path -LiteralPath ($aliasOutput + ".exit-code.txt"))) "Junction позволил запись в выгрузку"
  Assert-SameTree $exportHashes (Get-TreeHashes $export) "Выгрузка через junction"
} finally {
  [IO.Directory]::Delete($junction)
}

# A dangling sidecar link must not create its missing target. Windows may
# restrict symlink creation to elevated/developer-mode sessions; report skip.
$danglingOutput = Join-Path $WorkRoot "результаты висячая ссылка"
$danglingSidecar = $danglingOutput + ".exit-code.txt"
$missingTarget = Join-Path $WorkRoot "отсутствующая цель.txt"
$madeLink = $false
try {
  New-Item -ItemType SymbolicLink -Path $danglingSidecar -Target $missingTarget -ErrorAction Stop | Out-Null
  $madeLink = $true
} catch {
  Write-Output "CASE dangling-sidecar SKIP (создание ссылки недоступно)"
}
if ($madeLink) {
  try {
    $danglingDenied = Invoke-Launcher -ExportRoot $export -Document "Document.ПриходТовара" -BinaryPath $Binary -Output $danglingOutput
    Assert-True ($danglingDenied.Code -eq 1) "Висячая ссылка sidecar не отклонена"
    Assert-True (-not (Test-Path -LiteralPath $missingTarget)) "Висячая ссылка создала целевой файл"
    Assert-True (-not (Test-Path -LiteralPath $danglingOutput)) "Висячая ссылка не заблокировала сбор"
    Write-Output "CASE dangling-sidecar exit=1"
  } finally {
    [IO.File]::Delete($danglingSidecar)
  }
}

# Collector must receive the exact optional report path, not fabricate a report.
$preflightReport = Join-Path $WorkRoot "неверный отчёт preflight.json"
[IO.File]::WriteAllBytes($preflightReport, [byte[]](123,125))
$preflightBytes = [IO.File]::ReadAllBytes($preflightReport)
$preflightOutput = Join-Path $WorkRoot "результаты неверный preflight"
$preflightDenied = Invoke-Launcher -ExportRoot $export -Document "Document.ПриходТовара" -BinaryPath $Binary -Output $preflightOutput -Preflight $preflightReport
Assert-True ($preflightDenied.Code -ne 0) "Невалидный preflight не должен давать успех"
Assert-SameBytes $preflightBytes ([IO.File]::ReadAllBytes($preflightReport)) "Скрипт подменил отчёт preflight"
Assert-True ($plain.Stdout.Contains("MODE=EXPLORATORY")) "Без preflight нет явного сообщения о разведочном запуске"
Assert-SameTree $exportHashes (Get-TreeHashes $export) "Выгрузка после preflight"

Write-Output "SEARCH_OK pattern=$generalPattern review=$reviewPath"
exit 0
