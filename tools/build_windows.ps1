param([switch]$SkipEngine, [switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$workspace = Split-Path $PSScriptRoot -Parent
$desktop = Join-Path $PSScriptRoot 'desktop'
$build = Join-Path $workspace 'staging/windows-build'
$python = Join-Path $build 'python/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Create the isolated build environment and install the pinned config/windows-build-requirements.txt first.' }
$env:CARGO_HOME = Join-Path $build 'cargo'
$env:RUSTUP_HOME = Join-Path $build 'rustup'
$env:CARGO_TARGET_DIR = Join-Path $build 'target'
$env:PATH = (Join-Path $env:CARGO_HOME 'bin') + ';' + $env:PATH
if (-not (Test-Path -LiteralPath (Join-Path $env:CARGO_HOME 'bin/cargo.exe'))) { throw 'Install the project-local Rust MSVC toolchain (Rust 1.90 or newer) first.' }
Push-Location $workspace
try {
    if (-not $SkipEngine) {
        & (Join-Path $PSScriptRoot 'prepare_browser_runtime.ps1')
        & $python -m PyInstaller --noconfirm --clean --onefile --name addonwell-engine --paths tools --distpath tools/desktop/src-tauri/binaries --workpath staging/windows-build/pyinstaller --specpath staging/windows-build --exclude-module tkinter --add-data ((Join-Path $workspace 'tools/firefox-runner/catalogue-extension.js') + ';firefox-runner') --add-data ((Join-Path $workspace 'tools/firefox-runner/THIRD-PARTY.md') + ';firefox-runner') --add-data ((Join-Path $workspace 'tools/portable_steward/battle_net_play.ps1') + ';portable_steward') --add-binary ((Join-Path $workspace 'tools/firefox-runner/geckodriver.exe') + ';firefox-runner') --icon (Join-Path $desktop 'src-tauri/icons/icon.ico') tools/desktop_bridge.py
        if ($LASTEXITCODE -ne 0) { throw 'Engine packaging failed.' }
        Move-Item -LiteralPath 'tools/desktop/src-tauri/binaries/addonwell-engine.exe' -Destination 'tools/desktop/src-tauri/binaries/addonwell-engine-x86_64-pc-windows-msvc.exe' -Force
    }
    Push-Location $desktop
    try {
        if ($CheckOnly) { & cargo check --manifest-path src-tauri/Cargo.toml }
        else { & npm.cmd run tauri build -- --bundles nsis }
        if ($LASTEXITCODE -ne 0) { throw 'Native Windows build failed.' }
    } finally { Pop-Location }
    if (-not $CheckOnly) {
        $installers = @(Get-ChildItem -LiteralPath (Join-Path $env:CARGO_TARGET_DIR 'release/bundle/nsis') -Filter '*-setup.exe')
        if ($installers.Count -ne 1) { throw 'Expected one Windows installer.' }
        $previewVersion = (Get-Content -LiteralPath (Join-Path $desktop 'src-tauri/tauri.conf.json') -Raw | ConvertFrom-Json).version
        $destination = Join-Path $workspace "dist/Kitguide-$previewVersion-Windows-Preview-setup.exe"
        New-Item -ItemType Directory -Force (Split-Path $destination -Parent) | Out-Null
        Copy-Item -LiteralPath $installers[0].FullName -Destination $destination -Force
        Get-FileHash -LiteralPath $destination -Algorithm SHA256
    }
} finally { Pop-Location }
