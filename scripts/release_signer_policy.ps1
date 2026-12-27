# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT
#
# Shared release-signature identity gate. This file does not create, import,
# acquire, or disable anything. An empty policy fails closed.

function ConvertTo-ReleaseSignerPolicy {
  [CmdletBinding()]
  param(
    [Parameter(Mandatory = $true)]
    [AllowEmptyString()]
    [string]$Json
  )

  try {
    $policy = ConvertFrom-Json -InputObject $Json -ErrorAction Stop
  } catch {
    throw "Release signer policy is not valid JSON: $($_.Exception.Message)"
  }
  if ($null -eq $policy -or $policy.schema_version -ne 1) {
    throw 'Release signer policy must have schema_version=1.'
  }
  $allowed = @($policy.allowed_signers)
  if ($allowed.Count -lt 1) {
    throw 'Release signer policy has no allowed signers; signing is fail-closed.'
  }
  $seen = @{}
  $normalized = @()
  foreach ($entry in $allowed) {
    if ($null -eq $entry) {
      throw 'Release signer policy contains a null signer entry.'
    }
    $subject = [string]$entry.subject
    $issuer = [string]$entry.issuer
    $thumbprint = [string]$entry.thumbprint
    if ([string]::IsNullOrWhiteSpace($subject) -or
        [string]::IsNullOrWhiteSpace($issuer) -or
        $thumbprint -notmatch '^[0-9a-fA-F]{40}$') {
      throw 'Every allowed signer needs non-empty subject, issuer and a 40-hex thumbprint.'
    }
    $key = $thumbprint.ToUpperInvariant()
    if ($seen.ContainsKey($key)) {
      throw "Duplicate allowed signer thumbprint: $key"
    }
    $seen[$key] = $true
    $normalized += [pscustomobject]@{
      subject = $subject
      issuer = $issuer
      thumbprint = $key
    }
  }
  return [pscustomobject]@{
    schema_version = 1
    allowed_signers = @($normalized)
  }
}

function Read-ReleaseSignerPolicy {
  [CmdletBinding()]
  param(
    [Parameter(Mandatory = $true)]
    [string]$Path
  )

  if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
    throw "Release signer policy is missing: $Path"
  }
  $json = [System.IO.File]::ReadAllText((Resolve-Path -LiteralPath $Path).Path)
  return ConvertTo-ReleaseSignerPolicy -Json $json
}

function Assert-ReleaseCertificate {
  [CmdletBinding()]
  param(
    [Parameter(Mandatory = $true)]
    $Certificate,
    [Parameter(Mandatory = $true)]
    $Policy,
    [string]$Label = 'certificate'
  )

  if ($null -eq $Certificate -or
      [string]::IsNullOrWhiteSpace([string]$Certificate.Subject) -or
      [string]::IsNullOrWhiteSpace([string]$Certificate.Issuer) -or
      [string]::IsNullOrWhiteSpace([string]$Certificate.Thumbprint)) {
    throw "$Label has no usable certificate identity."
  }
  $allowed = @($Policy.allowed_signers | Where-Object {
      ([string]$_.subject -ceq [string]$Certificate.Subject) -and
      ([string]$_.issuer -ceq [string]$Certificate.Issuer) -and
      ([string]$_.thumbprint -ieq [string]$Certificate.Thumbprint)
    })
  if ($allowed.Count -ne 1) {
    throw "$Label $($Certificate.Subject) / $($Certificate.Thumbprint) is not in the allowed release signer policy."
  }
  return [pscustomobject]@{
    subject = [string]$allowed[0].subject
    issuer = [string]$allowed[0].issuer
    thumbprint = [string]$allowed[0].thumbprint
  }
}

function Assert-ReleaseSigner {
  [CmdletBinding()]
  param(
    [Parameter(Mandatory = $true)]
    $Signature,
    [Parameter(Mandatory = $true)]
    $Policy,
    [string]$Label = 'artifact'
  )

  if ($null -eq $Signature -or [string]$Signature.Status -ne 'Valid') {
    throw "$Label has an invalid Authenticode signature."
  }
  if ($null -eq $Signature.SignerCertificate -or
      $null -eq $Signature.TimeStamperCertificate) {
    throw "$Label must have a signer certificate and an RFC 3161 timestamp."
  }
  return Assert-ReleaseCertificate -Certificate $Signature.SignerCertificate -Policy $Policy -Label "$Label signer"
}
