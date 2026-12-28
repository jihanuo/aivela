param(
  [string]$InstallDir = $(if (Test-Path -LiteralPath (Join-Path $PSScriptRoot '.aivela-installed')) { $PSScriptRoot } else { Join-Path $env:LOCALAPPDATA 'Programs\Aivela' }),
  [switch]$Silent,
  [switch]$NoRegistry
)
$ErrorActionPreference = 'Stop'
$InstallDir = [IO.Path]::GetFullPath($InstallDir).TrimEnd('\')
if (-not (Test-Path -LiteralPath (Join-Path $InstallDir 'Aivela.exe') -PathType Leaf) -or
    -not (Test-Path -LiteralPath (Join-Path $InstallDir 'brain\python\python.exe') -PathType Leaf)) {
  throw 'Not an Aivela installation'
}

if (-not $Silent) {
  Write-Host ""
  Write-Host "Uninstall Aivela (Developer Preview)"
  Write-Host "Install folder: $InstallDir"
  Write-Host "Settings and API keys in %APPDATA%\Aivela and Windows Credential Manager are not deleted."
  $ans = Read-Host "Remove Aivela? [y/N]"
  if (-not $ans -or ($ans.Trim() -notmatch '^(y|yes)$')) {
    Write-Host "Cancelled."
    exit 0
  }
}

$running = Get-Process -Name 'Aivela' -ErrorAction SilentlyContinue
if ($running) {
  Write-Error "Aivela is running. Quit Aivela, then run Uninstall.cmd again."
  exit 2
}

$helper = Join-Path $InstallDir 'Loopback-Aivela.ps1'
if (Test-Path -LiteralPath (Join-Path $InstallDir '.aivela-installed')) {
  $hash = [Security.Cryptography.SHA256]::Create()
  $folder = [IO.Path]::GetFullPath($InstallDir).TrimEnd('\').ToLowerInvariant()
  $id = [BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($folder))).Replace('-','').Substring(0,24)
  if (Get-NetFirewallRule -PolicyStore PersistentStore -Group "Aivela-Loopback-$id" -ErrorAction SilentlyContinue) {
    if (-not (Test-Path -LiteralPath $helper -PathType Leaf)) { throw 'Restore the missing loopback helper before uninstalling.' }
    $proc = Start-Process -WindowStyle Hidden -Wait -PassThru -Verb RunAs -FilePath "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$helper`" -Action Remove"
    if ($proc.ExitCode) {throw 'Loopback removal failed; installation retained'}
    if (Get-NetFirewallRule -PolicyStore PersistentStore -Group "Aivela-Loopback-$id" -ErrorAction SilentlyContinue) {
      throw 'Loopback rules still present; installation retained'
    }
  }
}
$registered = Get-ItemProperty -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Aivela' -ErrorAction SilentlyContinue
if (-not $NoRegistry -and $registered.InstallLocation -eq $InstallDir) {
  Remove-Item -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Aivela' -Recurse -Force -ErrorAction SilentlyContinue
}

$ws = New-Object -ComObject WScript.Shell
$startDir = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
$startLnk = Join-Path $startDir 'Aivela.lnk'
if ((Test-Path $startLnk) -and $ws.CreateShortcut($startLnk).TargetPath -eq (Join-Path $InstallDir 'Aivela.exe')) { Remove-Item -LiteralPath $startLnk -Force }
$desktop = [Environment]::GetFolderPath('Desktop')
if ($desktop) {
  $deskLnk = Join-Path $desktop 'Aivela.lnk'
  if ((Test-Path $deskLnk) -and $ws.CreateShortcut($deskLnk).TargetPath -eq (Join-Path $InstallDir 'Aivela.exe')) { Remove-Item -LiteralPath $deskLnk -Force }
}

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$dstFull = [IO.Path]::GetFullPath($InstallDir).TrimEnd('\')
$curFull = [IO.Path]::GetFullPath($scriptDir).TrimEnd('\')

if ($curFull -ieq $dstFull) { Set-Location -LiteralPath $env:TEMP }
Remove-Item -LiteralPath $dstFull -Recurse -Force
Write-Host "Aivela uninstalled from $dstFull"
exit 0
