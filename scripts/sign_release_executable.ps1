# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT
#
# Sign one already-built PE file with a certificate from the protected Windows
# certificate store. No certificate is created, purchased or imported here.

[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)]
  [string]$Path,
  [Parameter(Mandatory = $true)]
  [string]$SignCertificateThumbprint,
  [string]$SignToolPath,
  [string]$TimestampUrl = "http://timestamp.digicert.com",
  [string]$PolicyPath
)

$ErrorActionPreference = "Stop"
$resolved = (Resolve-Path -LiteralPath $Path -PathType Leaf).Path
$thumbprint = ($SignCertificateThumbprint -replace '\s', '').ToUpperInvariant()
if ($thumbprint -notmatch '^[0-9A-F]{40}$') {
  throw 'SignCertificateThumbprint must be 40 hexadecimal characters.'
}

$policy = $null
if (-not [string]::IsNullOrWhiteSpace($PolicyPath)) {
  . (Join-Path $PSScriptRoot 'release_signer_policy.ps1')
  $policy = Read-ReleaseSignerPolicy -Path $PolicyPath
  $certificate = Get-Item -LiteralPath ("Cert:\CurrentUser\My\$thumbprint") -ErrorAction SilentlyContinue
  if ($null -eq $certificate -or $certificate.Thumbprint -ine $thumbprint) {
    throw "Signing certificate $thumbprint is not present in the current-user certificate store."
  }
  if (-not $certificate.HasPrivateKey) {
    throw "Signing certificate $thumbprint has no private key."
  }
  $null = Assert-ReleaseCertificate -Certificate $certificate -Policy $policy -Label "signing certificate for $(Split-Path -Leaf $resolved)"
}

$signTool = $SignToolPath
if ([string]::IsNullOrWhiteSpace($signTool)) {
  $command = Get-Command signtool.exe -ErrorAction SilentlyContinue
  if ($command) {
    $signTool = $command.Source
  } else {
    $kitsRoot = Join-Path ${env:ProgramFiles(x86)} 'Windows Kits\10\bin'
    if (Test-Path -LiteralPath $kitsRoot) {
      $candidate = Get-ChildItem -LiteralPath $kitsRoot -Filter signtool.exe -File -Recurse -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -match '\\x64\\signtool\.exe$' } |
        Sort-Object FullName -Descending |
        Select-Object -First 1
      if ($candidate) { $signTool = $candidate.FullName }
    }
  }
}
if ([string]::IsNullOrWhiteSpace($signTool) -or -not (Test-Path -LiteralPath $signTool -PathType Leaf)) {
  throw 'signtool.exe not found. Install the Windows SDK or pass -SignToolPath.'
}

& $signTool sign /sha1 $thumbprint /fd SHA256 /tr $TimestampUrl /td SHA256 $resolved
if ($LASTEXITCODE -ne 0) {
  throw "signtool failed for $resolved with exit code $LASTEXITCODE"
}
$signature = Get-AuthenticodeSignature -LiteralPath $resolved
if ($signature.Status -ne 'Valid' -or -not $signature.TimeStamperCertificate) {
  throw "Signed file has an invalid signature or no RFC 3161 timestamp: $resolved"
}
if ($null -ne $policy) {
  Assert-ReleaseSigner -Signature $signature -Policy $policy -Label (Split-Path -Leaf $resolved) | Out-Null
}
