param(
  [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\Aivela'),
  [switch]$Silent,
  [switch]$NoLaunch,
  [switch]$AllowLoopback,
  [switch]$NoShortcuts,
  [switch]$NoRegistry
)
$ErrorActionPreference = 'Stop'

$src = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not (Test-Path (Join-Path $src 'Aivela.exe'))) {
  Write-Error "Aivela.exe not found beside this installer. Extract the whole ZIP first, then run Install.cmd."
  exit 1
}
$version = '0.2.0-dev-preview'
$vf = Join-Path $src 'VERSION.txt'
if (Test-Path $vf) {
  $first = Get-Content $vf -TotalCount 1
  if ($first) { $version = $first.Trim() }
}

if (-not $Silent) {
  Write-Host ""
  Write-Host "Aivela $version - Windows x64 Developer Preview"
  Write-Host "Install folder: $InstallDir"
  Write-Host "This is an unsigned developer preview. Windows may show a SmartScreen warning."
  Write-Host ""
  $ans = Read-Host "Install Aivela for the current user? [Y/n]"
  if ($ans -and ($ans.Trim() -notmatch '^(y|yes)$')) {
    Write-Host "Cancelled."
    exit 0
  }
}

$running = Get-Process -Name 'Aivela' -ErrorAction SilentlyContinue
if ($running) {
  Write-Error "Aivela is running. Quit Aivela, then run Install.cmd again."
  exit 2
}

$srcFull = [IO.Path]::GetFullPath($src).TrimEnd('\')
$dstFull = [IO.Path]::GetFullPath($InstallDir).TrimEnd('\')

if ($srcFull -ieq $dstFull) {
  Write-Host "Already inside the install folder; skipping file copy."
} else {
  if ((Test-Path -LiteralPath $dstFull) -and (Get-ChildItem -LiteralPath $dstFull -Force | Select-Object -First 1) -and
      -not (Test-Path -LiteralPath (Join-Path $dstFull 'Aivela.exe') -PathType Leaf)) {
    throw 'Choose an empty folder or an existing Aivela installation.'
  }
  New-Item -ItemType Directory -Force -Path $dstFull | Out-Null
  Write-Host "Copying Aivela to $dstFull ..."
  Copy-Item -Path (Join-Path $srcFull '*') -Destination $dstFull -Recurse -Force
}

Set-Content -LiteralPath (Join-Path $dstFull '.aivela-installed') -Value $version
function Test-AivelaLocalStartup {
  $output = & (Join-Path $dstFull 'brain\python\python.exe') -I -B (Join-Path $dstFull 'check_loopback.py') --json
  if (-not $output) { throw 'Local startup diagnostic could not run' }
  $report = $output | ConvertFrom-Json
  Write-Host $output
  if ($LASTEXITCODE -eq 0) { return $true }
  if ($report.checks.'brain/python/python.exe' -eq 'TimeoutError' -or
      $report.checks.'resources/opencode.exe' -eq 'listening_but_unreachable') { return $false }
  throw 'Local startup failed. Run Check-Loopback.cmd for details.'
}
if (-not $Silent -and -not $AllowLoopback -and -not (Test-AivelaLocalStartup)) {
  Write-Host 'Local connection timed out. This optional repair requires UAC and is removed on uninstall.'
  $answer = Read-Host 'Allow Public inbound TCP from 127.0.0.1 to 127.0.0.1 only for installed Python and OpenCode? [y/N]'
  $AllowLoopback = $answer -match '^(y|yes)$'
  if (-not $AllowLoopback) { $NoLaunch = $true; Write-Warning 'Startup skipped. Run Check-Loopback.cmd before launching.' }
}
if ($AllowLoopback) {
  $helper = Join-Path $dstFull 'Loopback-Aivela.ps1'
  $proc = Start-Process -WindowStyle Hidden -Wait -PassThru -Verb RunAs -FilePath "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$helper`" -Action Add"
  if ($proc.ExitCode) {throw 'Loopback provisioning failed'}
  & $helper -Action Check
  if (-not (Test-AivelaLocalStartup)) { throw 'Local connection still blocked after repair' }
}
if (-not $NoShortcuts) {
  $ws = New-Object -ComObject WScript.Shell
  $target = Join-Path $dstFull 'Aivela.exe'
  $icon = Join-Path $dstFull 'aivela.ico'
  $startDir = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
  New-Item -ItemType Directory -Force -Path $startDir | Out-Null
  $lnk = $ws.CreateShortcut((Join-Path $startDir 'Aivela.lnk'))
  $lnk.TargetPath = $target
  $lnk.WorkingDirectory = $dstFull
  $lnk.IconLocation = $icon
  $lnk.Description = 'Aivela - Advanced Computer Use Agent'
  $lnk.Save()
  $desktop = [Environment]::GetFolderPath('Desktop')
  if ($desktop) {
    $dlnk = $ws.CreateShortcut((Join-Path $desktop 'Aivela.lnk'))
    $dlnk.TargetPath = $target
    $dlnk.WorkingDirectory = $dstFull
    $dlnk.IconLocation = $icon
    $dlnk.Description = 'Aivela - Advanced Computer Use Agent'
    $dlnk.Save()
  }
}

if (-not $NoRegistry) {
  $reg = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Aivela'
  New-Item -Path $reg -Force | Out-Null
  Set-ItemProperty -Path $reg -Name DisplayName -Value 'Aivela (Developer Preview)'
  Set-ItemProperty -Path $reg -Name DisplayVersion -Value $version
  Set-ItemProperty -Path $reg -Name Publisher -Value 'Aivela contributors'
  Set-ItemProperty -Path $reg -Name InstallLocation -Value $dstFull
  Set-ItemProperty -Path $reg -Name DisplayIcon -Value (Join-Path $dstFull 'aivela.ico')
  Set-ItemProperty -Path $reg -Name UninstallString -Value ('"' + (Join-Path $dstFull 'Uninstall.cmd') + '"')
  Set-ItemProperty -Path $reg -Name NoModify -Value 1 -Type DWord
  Set-ItemProperty -Path $reg -Name NoRepair -Value 1 -Type DWord
}

Write-Host "Installed Aivela $version to $dstFull"
if (-not $NoLaunch) {
  Write-Host "Starting Aivela ..."
  Start-Process -FilePath (Join-Path $dstFull 'Aivela.exe') -WorkingDirectory $dstFull
}
exit 0
