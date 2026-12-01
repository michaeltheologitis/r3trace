<#
A file's own Authenticode signature, the one embedded in it, for the list of code to
sign and the signature check of .github/workflows/windows-app.yml:

    . .github/windows/own_signature.ps1
    Get-OwnSignature PATH

Get-AuthenticodeSignature can't say: of a file whose hash is also in one of Windows'
catalogues it reports the catalogue's signature, whatever the file holds. Microsoft's
vcruntime140.dll and vcruntime140_1.dll are in one on the runner, so the first signed
build took them for unsigned and put the app's signature where Microsoft's was, and its
check could see neither.
#>

# What signtool verify ends with: verified; not, as for no signature or one that isn't
# valid; and verified with a warning, which /tw gives a signature with no timestamp.
# Its fourth, 3 for failed with an exception, is no verdict: Get-OwnSignature stops at
# it, as at any other code.
$Verified, $NotVerified, $Warned = 0, 1, 2

# The common names of the publishers whose signatures a file may keep: the workflow's
# KEPT_SIGNERS, a name to a line.
$KeptSigners = @($env:KEPT_SIGNERS -split "\r?\n" | Where-Object { $_ })

# The runner image's Windows SDK has signtool, in a folder named for the SDK's version.
$sdk = Join-Path ${env:ProgramFiles(x86)} "Windows Kits\10\bin\*\x64\signtool.exe"
$SignTool = Get-Item $sdk -ErrorAction SilentlyContinue |
  Sort-Object { [version]$_.Directory.Parent.Name } |
  Select-Object -Last 1 -ExpandProperty FullName
if (-not $SignTool) { throw "The runner has no $sdk." }
"Signatures are verified with $SignTool"

# A certificate's common name, CN, by its object identifier: a rule on who signed takes
# the whole of it, where a subject that only holds a name somewhere could be another's.
$commonNameId = "2.5.4.3"
function CommonName($certificate) {
  if (-not $certificate) { return }
  $names = $certificate.SubjectName.EnumerateRelativeDistinguishedNames() |
    Where-Object { -not $_.HasMultipleElements -and $_.GetSingleElementType().Value -eq $commonNameId } |
    ForEach-Object { $_.GetSingleElementValue() }
  $names -join " + "
}

# The certificate that signed the file, read from the signature in the file without
# verifying it, or nothing where it holds none: no catalogue is asked.
function Get-EmbeddedSigner([string]$Path) {
  # .NET would take a relative path from the process's folder, not PowerShell's.
  $file = Convert-Path -LiteralPath $Path
  try {
    $signer = [System.Security.Cryptography.X509Certificates.X509Certificate]::CreateFromSignedFile($file)
    [System.Security.Cryptography.X509Certificates.X509Certificate2]::new($signer)
  } catch [System.Security.Cryptography.CryptographicException] { }
}

# The file's path, signtool's verdict on its own signature with what signtool said, its
# signer, and, for the step to fill, what the step holds against it.
function Get-OwnSignature([string]$Path) {
  # With no catalogue option, verify checks the embedded signature alone (SignTool's
  # documentation). /pa: by the policy for code, not the one for drivers. /tw: warn of
  # a signature with no timestamp. /v: say who signed and when, for a failure's report.
  $said = (& $SignTool verify /pa /tw /v $Path 2>&1 | Out-String).Trim()
  $verdict = $LASTEXITCODE
  # A GitHub step ends with the last exit code, and here a file with no signature is
  # no failure.
  $global:LASTEXITCODE = 0
  if ($verdict -notin $Verified, $NotVerified, $Warned) { throw "signtool ended with $verdict for ${Path}: $said" }
  [pscustomobject]@{ Path = $Path; Verdict = $verdict; Said = $said; Signer = Get-EmbeddedSigner $Path; Problems = @() }
}

# What signtool's verdict holds against the file's own signature, if anything.
function Get-VerdictProblems($Own) {
  if ($Own.Verdict -eq $NotVerified) { "no signature of its own that signtool verifies" }
  if ($Own.Verdict -eq $Warned) { "a signature that signtool warns of, as it does of one with no timestamp" }
}

# A failure's report on a file: its problems, its own signer, signtool's words on its
# own signature, and what Windows says of the file with its catalogues, which may be of
# a catalogue's signature and not of the file's own.
function Show-Problems($Own) {
  "$($Own.Problems -join ', '): $($Own.Path): its own signer is $($Own.Signer.Subject ?? "none that can be read")"
  $Own.Said -split "\r?\n" | ForEach-Object { "    signtool: $_" }
  $windows = Get-AuthenticodeSignature -LiteralPath $Own.Path
  "    Windows, with its catalogues: status $($windows.Status) ($($windows.StatusMessage)), type $($windows.SignatureType), signer $($windows.SignerCertificate.Subject ?? "nobody"), timestamp by $($windows.TimeStamperCertificate.Subject ?? "nobody")"
}
