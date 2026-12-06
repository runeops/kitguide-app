$ErrorActionPreference = 'Stop'
$workspace = Split-Path $PSScriptRoot -Parent
$record = (Get-Content -LiteralPath (Join-Path $workspace 'config/browser-runtime.json') -Raw | ConvertFrom-Json).geckodriver
$destination = Join-Path $workspace 'tools/firefox-runner/geckodriver.exe'
$scratch = Join-Path $workspace 'staging/windows-build/browser-runtime'
New-Item -ItemType Directory -Force $scratch | Out-Null
$archive = Join-Path $scratch 'geckodriver.zip'
if (-not (Test-Path -LiteralPath $archive) -or (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $record.sha256) {
    Invoke-WebRequest -Uri $record.url -OutFile $archive
}
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $record.sha256) { throw 'The official browser helper checksum did not match.' }
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [IO.Compression.ZipFile]::OpenRead($archive)
try {
    $entry = $zip.GetEntry('geckodriver.exe')
    if (-not $entry -or $zip.Entries.Count -ne 1) { throw 'Unexpected browser helper archive.' }
    [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $destination, $true)
} finally { $zip.Dispose() }
Write-Output ('Verified Mozilla geckodriver ' + $record.version)
