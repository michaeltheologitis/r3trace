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
$Verified, $NotVerified, $Warned = 0, 1, 2

# The runner image's Windows SDK has signtool, in a folder named for the SDK's version.
$sdk = Join-Path ${env:ProgramFiles(x86)} "Windows Kits\10\bin\*\x64\signtool.exe"
$SignTool = Get-Item $sdk -ErrorAction SilentlyContinue |
  Sort-Object { [version]$_.Directory.Parent.Name } |
  Select-Object -Last 1 -ExpandProperty FullName
if (-not $SignTool) { throw "The runner has no $sdk." }

# The certificate that signed the file, read from the signature in the file, or nothing
# where it holds none: no catalogue is asked.
function Get-EmbeddedSigner([string]$Path) {
  try {
    $signer = [System.Security.Cryptography.X509Certificates.X509Certificate]::CreateFromSignedFile($Path)
    [System.Security.Cryptography.X509Certificates.X509Certificate2]::new($signer)
  } catch [System.Security.Cryptography.CryptographicException] { }
}

# The file's path, signtool's verdict on its own signature with what signtool said, and
# its signer.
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
  [pscustomobject]@{ Path = $Path; Verdict = $verdict; Said = $said; Signer = Get-EmbeddedSigner $Path }
}
