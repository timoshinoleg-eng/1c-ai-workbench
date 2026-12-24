[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)]
  [string]$JobPath
)

$ErrorActionPreference = "Stop"
$job = ConvertFrom-Json ([IO.File]::ReadAllText($JobPath, [Text.UTF8Encoding]::new($false)))
$launcher = $job.launcher
if (-not $launcher) {
  $launcher = [IO.Path]::Combine($job.repo, "scripts\34_collect_passport_review.ps1")
}
$preflight = [IO.Path]::Combine($job.repo, "scripts\35_export_preflight.py")
$python = (Get-Command python -ErrorAction Stop).Source
$script:passed = 0

function Assert-True([bool]$Condition, [string]$Message) {
  if (-not $Condition) { throw $Message }
}

function Get-Win32ExtendedPath([string]$Path) {
  if ($Path.StartsWith('\\?\')) { return $Path }
  if ($Path.StartsWith('\\')) { return '\\?\UNC\' + $Path.Substring(2) }
  if ($Path -match '^[A-Za-z]:\\') { return '\\?\' + $Path }
  throw "Expected an absolute local path: $Path"
}

function Read-TextFile([string]$Path) {
  return [IO.File]::ReadAllText((Get-Win32ExtendedPath $Path), [Text.Encoding]::UTF8)
}

function Get-FileBase64([string]$Path) {
  return [Convert]::ToBase64String([IO.File]::ReadAllBytes((Get-Win32ExtendedPath $Path)))
}

function Get-TreeDigest([string]$Root) {
  $extRoot = Get-Win32ExtendedPath $Root
  $files = [IO.Directory]::GetFiles($extRoot, "*", [IO.SearchOption]::AllDirectories)
  [Array]::Sort($files, [StringComparer]::Ordinal)
  $sha = [Security.Cryptography.SHA256]::Create()
  $stream = New-Object IO.MemoryStream
  try {
    foreach ($file in $files) {
      $relative = $file.Substring($extRoot.Length).Replace('\', '/')
      $nameBytes = [Text.Encoding]::UTF8.GetBytes($relative)
      $stream.Write($nameBytes, 0, $nameBytes.Length)
      $stream.WriteByte(10)
      $data = [IO.File]::ReadAllBytes($file)
      $stream.Write($data, 0, $data.Length)
      $stream.WriteByte(10)
    }
    return [BitConverter]::ToString($sha.ComputeHash($stream.ToArray())).Replace("-", "")
  } finally {
    $stream.Dispose()
    $sha.Dispose()
  }
}

function Invoke-Launcher {
  param(
    [Parameter(Mandatory = $true)][string]$ExportRoot,
    [Parameter(Mandatory = $true)][string]$Document,
    [Parameter(Mandatory = $true)][string]$BinaryPath,
    [Parameter(Mandatory = $true)][string]$Output,
    [string]$PreflightPath
  )
  $invokeArgs = @{
    ExportRoot = $ExportRoot
    Document = $Document
    Binary = $BinaryPath
    Output = $Output
    SnapshotId = "ps51-long-path-synthetic"
    SnapshotDate = "2026-12-24"
  }
  if ($PreflightPath) {
    $invokeArgs["Preflight"] = $PreflightPath
  }
  $stdout = @()
  $code = $null
  try {
    $stdout = @(& $launcher @invokeArgs 2>&1 | ForEach-Object { "$_" })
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

function Write-Pass([string]$Name) {
  $script:passed++
  Write-Output ("CASE " + $Name + " PASS")
}

$tokens = $null
$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($launcher, [ref]$tokens, [ref]$parseErrors)
Assert-True ($parseErrors.Count -eq 0) "PowerShell parse failed for the launcher."
foreach ($name in @("Quote-WindowsArgument", "Invoke-Collector")) {
  $definition = $ast.Find(
    {
      param($node)
      $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name
    },
    $true
  )
  Assert-True ($null -ne $definition) "Missing launcher function: $name"
  . ([scriptblock]::Create($definition.Extent.Text))
}

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class WorkbenchPs51LongPathPeb {
  [DllImport("ntdll.dll")] public static extern IntPtr RtlGetCurrentPeb();
  [DllImport("ntdll.dll")] public static extern byte RtlAreLongPathsEnabled();
  public static int Clear() {
    IntPtr peb = RtlGetCurrentPeb();
    byte before = Marshal.ReadByte(peb, 3);
    Marshal.WriteByte(peb, 3, (byte)(before & 0x7f));
    return before;
  }
}
"@

$pebBefore = [WorkbenchPs51LongPathPeb]::RtlAreLongPathsEnabled()
$bitfield = [WorkbenchPs51LongPathPeb]::Clear()
$pebAfter = [WorkbenchPs51LongPathPeb]::RtlAreLongPathsEnabled()
Assert-True ($pebAfter -eq 0) "The process-local long-path opt-in bit was not cleared."
Assert-True ($PSVersionTable.PSVersion.Major -eq 5 -and $PSVersionTable.PSVersion.Minor -eq 1) "Windows PowerShell 5.1 is required."
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)

$probeCode = "import sys,json,ctypes; open(sys.argv[1],'x',encoding='utf-8').write(json.dumps({'argv':sys.argv[2:],'long_path_enabled':int(ctypes.WinDLL('ntdll').RtlAreLongPathsEnabled())},ensure_ascii=False))"
$probeArguments = @($job.export_root, $job.declaration, $job.capture_output, "C:\путь с пробелом\")
$argCode = Invoke-Collector $python (@("-c", $probeCode, $job.argv_output) + $probeArguments)
Assert-True ($argCode -eq 0) "The argv probe exited with $argCode."
$decoded = ConvertFrom-Json (Read-TextFile $job.argv_output)
Assert-True ($decoded.long_path_enabled -eq 0) "The Python argv probe still had long-path opt-in."
$received = @($decoded.argv)
Assert-True ($received.Count -eq $probeArguments.Count) "The long-path argv count changed."
for ($index = 0; $index -lt $received.Count; $index++) {
  Assert-True ($received[$index] -ceq $probeArguments[$index]) "The long-path argv item $index changed."
}
Write-Pass "windows-argv-long"

$captureCode = Invoke-Collector $python @(
  $preflight, "capture",
  "--export-root", $job.export_root,
  "--declaration", $job.declaration,
  "--output", $job.capture_output
)
Assert-True ($captureCode -eq 0) "capture exited with $captureCode."
Assert-True ([IO.File]::Exists((Get-Win32ExtendedPath $job.capture_output))) "capture did not create its report."
$captureReport = ConvertFrom-Json (Read-TextFile $job.capture_output)
Assert-True ($captureReport.status -eq "ok") "capture status is not ok."
Assert-True ($captureReport.completeness_confirmed -eq $true) "capture is not confirmed."
Assert-True ($captureReport.file_count -eq 11) "capture file count is not 11."
Write-Pass "capture-long"

$verifyCode = Invoke-Collector $python @(
  $preflight, "verify",
  "--export-root", $job.export_root,
  "--baseline", $job.capture_output,
  "--output", $job.verify_output
)
Assert-True ($verifyCode -eq 0) "verify exited with $verifyCode."
$verifyReport = ConvertFrom-Json (Read-TextFile $job.verify_output)
Assert-True ($verifyReport.status -eq "unchanged") "verify status is not unchanged."
Assert-True ($verifyReport.completeness_confirmed -eq $true) "verify is not confirmed."
Write-Pass "verify-long"

$exportDigest = Get-TreeDigest $job.export_root

$first = Invoke-Launcher -ExportRoot $job.export_root -Document $job.document -BinaryPath $job.missing_binary -Output $job.wrapper_output -PreflightPath $job.capture_output
Assert-True ($first.Code -eq 2) "The diagnostic wrapper exited with $($first.Code).`n$($first.Stdout)"
Assert-True ($first.Stdout.Contains("EXIT=2")) "The wrapper did not print EXIT=2."
Assert-True (-not $first.Stdout.Contains("EXIT=0")) "The wrapper printed EXIT=0 for the missing indexer."
Assert-True ($first.Stdout.Contains("REVIEW=")) "The wrapper did not print REVIEW."
$reviewPath = [IO.Path]::Combine($job.wrapper_output, "review.md")
$sidecarPath = $job.wrapper_output + ".exit-code.txt"
Assert-True ([IO.File]::Exists((Get-Win32ExtendedPath $reviewPath))) "The wrapper did not create review.md."
Assert-True ([IO.File]::Exists((Get-Win32ExtendedPath $sidecarPath))) "The wrapper did not create its exit-code sidecar."
Assert-True ((Read-TextFile $sidecarPath).Trim() -eq "2") "The sidecar does not contain code 2."
$run = ConvertFrom-Json (Read-TextFile ([IO.Path]::Combine($job.wrapper_output, "run.json")))
Assert-True ($run.preflight_status -eq "verified_against_operator_declaration") "The wrapper did not bind the preflight."
Assert-True ($run.automatic_confirmations -eq 0) "Unexpected automatic confirmations."
Assert-True ($run.whole_export_verified -eq $false) "Unexpected whole-export confirmation."
Assert-True ((Get-TreeDigest $job.export_root) -eq $exportDigest) "The first wrapper run changed the export."
Write-Pass "wrapper-diagnostic-exit2"

$reviewBefore = Get-FileBase64 $reviewPath
$sidecarBefore = Get-FileBase64 $sidecarPath
$filesBefore = @([IO.Directory]::GetFiles((Get-Win32ExtendedPath $job.wrapper_output), "*", [IO.SearchOption]::AllDirectories))
$again = Invoke-Launcher -ExportRoot $job.export_root -Document $job.document -BinaryPath $job.missing_binary -Output $job.wrapper_output -PreflightPath $job.capture_output
Assert-True ($again.Code -eq 1) "The repeated wrapper run exited with $($again.Code)."
Assert-True (-not $again.Stdout.Contains("REVIEW=")) "The repeated wrapper run printed REVIEW."
Assert-True ((Get-FileBase64 $reviewPath) -eq $reviewBefore) "The repeated run changed review.md."
Assert-True ((Get-FileBase64 $sidecarPath) -eq $sidecarBefore) "The repeated run changed its exit-code sidecar."
$filesAfter = @([IO.Directory]::GetFiles((Get-Win32ExtendedPath $job.wrapper_output), "*", [IO.SearchOption]::AllDirectories))
Assert-True ($filesAfter.Count -eq $filesBefore.Count) "The repeated run changed the result tree."
Assert-True ((Get-TreeDigest $job.export_root) -eq $exportDigest) "The repeated wrapper run changed the export."
Write-Pass "rerun-refused-bytes-unchanged"

$insideOutput = [IO.Path]::Combine($job.export_root, "результаты внутри")
$inside = Invoke-Launcher -ExportRoot $job.export_root -Document $job.document -BinaryPath $job.missing_binary -Output $insideOutput -PreflightPath $job.capture_output
Assert-True ($inside.Code -eq 1) "An output inside the export exited with $($inside.Code)."
Assert-True (-not $inside.Stdout.Contains("REVIEW=")) "An output inside the export printed REVIEW."
Assert-True (-not [IO.Directory]::Exists((Get-Win32ExtendedPath $insideOutput))) "An output inside the export was created."
Assert-True (-not [IO.File]::Exists((Get-Win32ExtendedPath ($insideOutput + ".exit-code.txt")))) "An exit-code sidecar was created inside the export."
Assert-True ((Get-TreeDigest $job.export_root) -eq $exportDigest) "The refused inside-export run changed the export."
Write-Pass "inside-export-refused"

Assert-True ([IO.Directory]::Exists((Get-Win32ExtendedPath $job.junction_link))) "The long-path junction was not created."
$junctionOutput = [IO.Path]::Combine($job.junction_link, "результаты через ссылку")
$throughJunction = Invoke-Launcher -ExportRoot $job.export_root -Document $job.document -BinaryPath $job.missing_binary -Output $junctionOutput -PreflightPath $job.capture_output
Assert-True ($throughJunction.Code -eq 1) "An output through a junction exited with $($throughJunction.Code)."
Assert-True (-not $throughJunction.Stdout.Contains("REVIEW=")) "An output through a junction printed REVIEW."
Assert-True (-not [IO.Directory]::Exists((Get-Win32ExtendedPath $junctionOutput))) "A junction output was created."
Assert-True (-not [IO.File]::Exists((Get-Win32ExtendedPath ([IO.Path]::Combine($job.export_root, "результаты через ссылку.exit-code.txt"))))) "The junction allowed a sidecar into the export."
Assert-True ((Get-TreeDigest $job.export_root) -eq $exportDigest) "The junction refusal changed the export."
Write-Pass "junction-output-refused"

$originalSource = [IO.File]::ReadAllBytes((Get-Win32ExtendedPath $job.source_file))
[IO.File]::WriteAllBytes((Get-Win32ExtendedPath $job.source_file), [byte[]]($originalSource + [byte]10))
try {
  $changedVerifyCode = Invoke-Collector $python @(
    $preflight, "verify",
    "--export-root", $job.export_root,
    "--baseline", $job.capture_output,
    "--output", $job.changed_verify_output
  )
  Assert-True ($changedVerifyCode -eq 2) "verify after source change exited with $changedVerifyCode."
  $changedReport = ConvertFrom-Json (Read-TextFile $job.changed_verify_output)
  Assert-True ($changedReport.status -eq "snapshot_changed") "Changed verify status is not snapshot_changed."
  Assert-True ($changedReport.completeness_confirmed -eq $false) "Changed verify confirmed the snapshot."

  $changed = Invoke-Launcher -ExportRoot $job.export_root -Document $job.document -BinaryPath $job.missing_binary -Output $job.changed_wrapper_output -PreflightPath $job.capture_output
  Assert-True ($changed.Code -eq 1) "The wrapper accepted a changed source with a bound preflight."
  Assert-True (-not $changed.Stdout.Contains("REVIEW=")) "The changed-source wrapper printed REVIEW."
  Assert-True (-not [IO.Directory]::Exists((Get-Win32ExtendedPath $job.changed_wrapper_output))) "The changed-source wrapper created a result tree."
  Write-Pass "source-change-detected"
} finally {
  [IO.File]::WriteAllBytes((Get-Win32ExtendedPath $job.source_file), $originalSource)
}
Assert-True ((Get-TreeDigest $job.export_root) -eq $exportDigest) "The source was not restored byte-for-byte."

Write-Output ("PS_LONG_PATH_OK passed=$($script:passed) peb_before=$pebBefore peb_after=$pebAfter bitfield=$bitfield")
exit 0
