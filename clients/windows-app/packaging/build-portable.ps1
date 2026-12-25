# Build a self-contained portable Aivela for Windows folder.
#
# The staged folder mirrors the installed layout so everything lives inside
# the app folder (no external D:/tools or environment variables):
#   Aivela.exe              desktop app (GUI subsystem, no console window)
#   WebView2Loader.dll, libunwind.dll, libwinpthread-1.dll, aivela.ico
#   brain\python\           bundled CPython + freefall/aivela packages
#   resources\opencode.exe  bundled agent engine
#   README.txt
#
# The real work is in build-portable.py (runs on any Python 3.11+); this
# wrapper builds the release binary and then calls it.
#
# .EXAMPLE
#   pwsh clients/windows-app/packaging/build-portable.ps1 -OpenCode D:/tools/opencode-1.19.6/opencode.exe
param(
  [string] $Version = "0.2.0",
  [string] $Product = "Aivela",
  [switch] $SkipBuild,
  [string] $OpenCode = $env:AIVELA_OPENCODE_SOURCE,
  [string] $PythonHome = $env:AIVELA_PYTHON_HOME,
  [string] $MingwBin = $env:AIVELA_MINGW_BIN
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$Here = $PSScriptRoot
$Root = (Resolve-Path -LiteralPath (Join-Path $Here "..\..\..")).Path
$Out = Join-Path $Here "out"
$CargoHome = if ($env:CARGO_HOME) { $env:CARGO_HOME } else { Join-Path $HOME ".cargo" }

if (-not $SkipBuild) {
  $PreviousRustFlags = $env:RUSTFLAGS
  try {
    $env:RUSTFLAGS = "--remap-path-prefix=$Root=freefall --remap-path-prefix=$CargoHome=cargo"
    cargo build --locked --release --manifest-path (Join-Path $Root "clients\Cargo.toml") -p freefall-app --bin aivela
    if ($LASTEXITCODE -ne 0) { throw "cargo build of the desktop app failed" }
  } finally {
    $env:RUSTFLAGS = $PreviousRustFlags
  }
}

$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $Py)) { $Py = (Get-Command python -ErrorAction Stop).Source }
$Script = Join-Path $Here "build-portable.py"
$Argv = @($Script, "--out", $Out, "--product", $Product, "--version", $Version,
  "--release-dir", (Join-Path $Root "clients\target\release"))
if ($OpenCode) { $Argv += @("--opencode", $OpenCode) }
if ($PythonHome) { $Argv += @("--python-home", $PythonHome) }
if ($MingwBin) { $Argv += @("--mingw-bin", $MingwBin) }
& $Py @Argv
if ($LASTEXITCODE -ne 0) { throw "portable build failed" }
