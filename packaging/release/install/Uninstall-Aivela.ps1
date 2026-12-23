param(
  [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\Aivela'),
  [switch]$Silent,
  [switch]$NoRegistry
)
$ErrorActionPreference = 'Stop'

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

if (-not $NoRegistry) {
  Remove-Item -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Aivela' -Recurse -Force -ErrorAction SilentlyContinue
}

$ws = New-Object -ComObject WScript.Shell
$startDir = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
$startLnk = Join-Path $startDir 'Aivela.lnk'
if (Test-Path $startLnk) { Remove-Item -Path $startLnk -Force -ErrorAction SilentlyContinue }
$desktop = [Environment]::GetFolderPath('Desktop')
if ($desktop) {
  $deskLnk = Join-Path $desktop 'Aivela.lnk'
  if (Test-Path $deskLnk) { Remove-Item -Path $deskLnk -Force -ErrorAction SilentlyContinue }
}

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$dstFull = [IO.Path]::GetFullPath($InstallDir).TrimEnd('\')
$curFull = [IO.Path]::GetFullPath($scriptDir).TrimEnd('\')

if ($curFull -ieq $dstFull) {
  $cmd = 'timeout /t 2 /nobreak >nul & rmdir /s /q "' + $dstFull + '"'
  Start-Process -WindowStyle Hidden -FilePath 'cmd.exe' -ArgumentList '/c', $cmd
  Write-Host "Aivela uninstalled. The install folder will be removed in a moment."
} else {
  Remove-Item -Path $dstFull -Recurse -Force -ErrorAction SilentlyContinue
  Write-Host "Aivela uninstalled from $dstFull"
}
exit 0
