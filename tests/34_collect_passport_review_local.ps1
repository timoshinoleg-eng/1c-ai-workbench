# Локальная проверка scripts\34_collect_passport_review.ps1.
# В CI не входит: workflows этот файл не запускают.
[CmdletBinding()]
param(
  [string]$Binary = "",
  [string]$WorkRoot = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Launcher = Join-Path $RepoRoot "scripts\34_collect_passport_review.ps1"
$Fixture = Join-Path $RepoRoot "tests\fixtures\document-passport\export"
$Collector = Join-Path $RepoRoot "scripts\33_collect_passport_review.py"
if (-not $Binary) {
  $Binary = Join-Path $RepoRoot "tools\code-index-mcp\target\release\bsl-indexer.exe"
}
if (-not $WorkRoot) {
  $WorkRoot = Join-Path $env:TEMP "1с пилот lf"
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

Assert-True (Test-Path -LiteralPath $Launcher) "Нет лаунчера: $Launcher"
Assert-True (Test-Path -LiteralPath $Fixture) "Нет публичной фикстуры: $Fixture"
Assert-True (Test-Path -LiteralPath $Binary) "Нет штатного bsl-indexer.exe: $Binary"

$launcherText = Read-Utf8 $Launcher
Assert-True (-not $launcherText.Contains("ОстаткиПроб|ЦеныПроб")) "Лаунчер всё ещё содержит демо-фильтр по умолчанию."
Assert-True ($launcherText.Contains('ContainsKey("Pattern")')) "Лаунчер не отличает явный -Pattern от его отсутствия."

$collectorText = Read-Utf8 $Collector
Assert-True ($collectorText -match '--pattern", default="([^"]+)"') "В сборщике не найден общий шаблон поиска."
$generalPattern = $Matches[1]
Assert-True ($generalPattern -ne "ОстаткиПроб|ЦеныПроб|Выполнить") "Общий шаблон сборщика совпал с демо-фильтром."

$version = (& $Binary --version 2>&1 | ForEach-Object { "$_" }) -join "`n"
Assert-True ($version -match "0\.45\.0") "Ожидался штатный Workbench 0.45.0, получено: $version"

$sourceHashes = Get-TreeHashes $Fixture
$export = Join-Path $WorkRoot "выгрузка приход"
$filteredOutput = Join-Path $WorkRoot "результаты явный фильтр"
if (Test-Path -LiteralPath $WorkRoot) {
  Remove-Item -LiteralPath $WorkRoot -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $export | Out-Null
Get-ChildItem -LiteralPath $Fixture -Force | Copy-Item -Destination $export -Recurse -Force
$copiedModule = Join-Path $export "Documents\ПриходТовара\Ext\ObjectModule.bsl"
Assert-True (Test-Path -LiteralPath $copiedModule) "Публичный модуль не скопирован в $copiedModule"
$exportHashes = Get-TreeHashes $export

$candidate = "Движения.ОстаткиТоваров.Добавить"
$reviewPath = $null
$promotedOutput = $null
$promoted = $false
foreach ($attempt in 1..12) {
  $output = Join-Path $WorkRoot ("результаты без фильтра {0}" -f $attempt)
  $plain = Invoke-Launcher -ExportRoot $export -Document "Document.ПриходТовара" -BinaryPath $Binary -Output $output
  $grepPath = Join-Path $output "raw\grep_code.stdio.json"
  $runPath = Join-Path $output "run.json"
  Assert-True (Test-Path -LiteralPath $grepPath) "Попытка $attempt не сохранила grep_code"
  $grepText = Read-Utf8 $grepPath
  Assert-True ($grepText.Contains($candidate)) "Попытка $attempt : общий поиск не нашёл $candidate"
  Assert-True ($grepText.Contains("Documents/ПриходТовара/Ext/ObjectModule.bsl")) "Попытка $attempt : grep не указывает модуль ПриходТовара"
  $run = (Read-Utf8 $runPath) | ConvertFrom-Json
  Assert-True ($run.pattern -eq $generalPattern) "Попытка $attempt : pattern='$($run.pattern)', ожидался '$generalPattern'"
  $review = Read-Utf8 (Join-Path $output "review.md")
  Assert-True ($review.Contains("Document.ПриходТовара")) "Попытка $attempt : отчёт не называет документ"
  Assert-True (-not $review.Contains("ПеремещениеПроб")) "Попытка $attempt подмешала демо-документ"
  Assert-True (-not $review.Contains("ОстаткиПроб")) "Попытка $attempt подмешала демо-регистр"
  if ($review.Contains($candidate)) {
    $reviewPath = Join-Path $output "review.md"
    $promotedOutput = $output
    $promoted = $true
    Assert-True ($plain.Code -eq 0) "Штатный сбор показал код-кандидат, но код процесса $($plain.Code)"
    Assert-True ($plain.Stdout.Contains("REVIEW=$reviewPath")) "Штатный сбор не напечатал REVIEW"
    Assert-True ($plain.Stdout.Contains("EXIT=0")) "Штатный сбор не напечатал EXIT=0"
    Write-Output "CASE stock attempt=$attempt exit=0 review=$reviewPath"
    break
  }
  Write-Output "ATTEMPT $attempt grep found candidate; review waits for profile tools"
}
Assert-True $promoted "Двенадцать запусков без -Pattern нашли строку в grep_code, но review.md так и не показал код-кандидат."
Assert-SameTree $exportHashes (Get-TreeHashes $export) "Копия публичной фикстуры"
Assert-SameTree $sourceHashes (Get-TreeHashes $Fixture) "Исходная публичная фикстура"

$explicit = "ТокенКоторогоНетВФикстуре"
$filtered = Invoke-Launcher -ExportRoot $export -Document "Document.ПриходТовара" -BinaryPath $Binary -Output $filteredOutput -Pattern $explicit -PassPattern
$filteredGrep = Read-Utf8 (Join-Path $filteredOutput "raw\grep_code.stdio.json")
$filteredRun = (Read-Utf8 (Join-Path $filteredOutput "run.json")) | ConvertFrom-Json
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

Write-Output "SEARCH_OK pattern=$generalPattern review=$reviewPath"
exit 0
