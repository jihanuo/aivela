<#
.SYNOPSIS
  E19 / E20 installation matrix driver (Public/Private x portable/fixed x
  fresh / upgrade / reinstall / repair-refused / repair-approved / uninstall).

.DESCRIPTION
  Default -Mode DryRun reads the system (firewall rules in Aivela-Loopback-*
  groups, firewall profile state, network category, Aivela/python/opencode
  processes, the HKCU uninstall key, the cell target directories), writes a
  snapshot, and asks run.py matrix-plan for matrix.csv, matrix.json,
  rollback.md and P4.1 install.checked / loopback.checked events under -Out.
  Nothing is installed, upgraded, repaired or uninstalled; no rule, registry
  key, service or folder outside -Out is created or changed.

  -Mode Execute is refused unless ALL of these hold:
    * -Authorization points to an authorization.json with schema
      aivela.p4-authorization/1, approval_id, approved_by, an unexpired
      expires_at, disposable_root, approved_cells containing -Cell and the
      allow_loopback_uac flag;
    * -Cell names one cell and -ConfirmCell repeats it;
    * -TargetRoot lies under the authorization's disposable_root and is not the
      default user install, Program Files or a Windows folder;
    * the observed network category equals the cell's network type.
  Even then only the stage's own Install-/Uninstall-/Loopback-Aivela.ps1 are
  invoked with -Silent -NoShortcuts -NoRegistry -NoLaunch; UAC is requested
  only by the official script and only for the repair-approved cell when
  allow_loopback_uac is true. This path has not been exercised: no
  authorization exists for this round.

.PARAMETER Stage        stage directory (aivela.exe beside brain\ and resources\)
.PARAMETER TargetRoot   disposable root for the fixed-directory cells (must exist)
.PARAMETER Out          evidence directory (created if missing)
.PARAMETER Mode         DryRun (default) or Execute
.PARAMETER Authorization  authorization.json (Execute only)
.PARAMETER Cell         cell id to execute (Execute only)
.PARAMETER ConfirmCell  must equal -Cell (Execute only)
.PARAMETER Python       project interpreter (default: .venv\Scripts\python.exe in the repo)
#>
param(
  [Parameter(Mandatory = $true)][string]$Stage,
  [Parameter(Mandatory = $true)][string]$TargetRoot,
  [Parameter(Mandatory = $true)][string]$Out,
  [ValidateSet('DryRun', 'Execute')][string]$Mode = 'DryRun',
  [string]$Authorization = '',
  [string]$Cell = '',
  [string]$ConfirmCell = '',
  [string]$Python = ''
)

$ErrorActionPreference = 'Stop'
$script:Version = 'aivela.p4-matrix.ps1/1'

function Fail([string]$message) {
  [Console]::Error.WriteLine("matrix.ps1: $message")
  exit 3
}

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
if (-not $Python) { $Python = Join-Path $repoRoot '.venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { Fail "python not found: $Python (pass -Python)" }
if (-not (Test-Path -LiteralPath $Stage -PathType Container)) { Fail "stage directory not found: $Stage" }
$Stage = (Resolve-Path -LiteralPath $Stage).Path.TrimEnd('\')
$TargetRoot = [IO.Path]::GetFullPath($TargetRoot).TrimEnd('\')
$Out = [IO.Path]::GetFullPath($Out).TrimEnd('\')
if (-not (Test-Path -LiteralPath $Out -PathType Container)) { New-Item -ItemType Directory -Path $Out | Out-Null }
$runId = "f-$([DateTime]::Now.ToString('yyyyMMddTHHmmss'))-$([Guid]::NewGuid().ToString('N').Substring(0,4))"
$labDir = $PSScriptRoot

# ----------------------------------------------------------------- guard rails
$forbidden = @(
  (Join-Path $env:LOCALAPPDATA 'Programs\Aivela'),
  $env:ProgramFiles,
  ${env:ProgramFiles(x86)},
  $env:SystemRoot,
  (Join-Path $env:LOCALAPPDATA 'Programs\Aivela-R1-Qualification')
) | Where-Object { $_ }
foreach ($dir in $forbidden) {
  $full = [IO.Path]::GetFullPath($dir).TrimEnd('\')
  if ($TargetRoot -ieq $full -or $TargetRoot.StartsWith($full + '\', [StringComparison]::OrdinalIgnoreCase)) {
    Fail "TargetRoot must be a disposable root, not '$dir'"
  }
}
if ($Stage -ieq $TargetRoot -or $TargetRoot.StartsWith($Stage + '\', [StringComparison]::OrdinalIgnoreCase)) {
  Fail 'TargetRoot must not be the stage or inside it'
}

# ----------------------------------------------------------------- read-only snapshot
function Get-AivelaSnapshot {
  $rules = @()
  foreach ($store in @('PersistentStore', 'ActiveStore')) {
    $found = Get-NetFirewallRule -PolicyStore $store -ErrorAction SilentlyContinue |
      Where-Object { $_.Group -like 'Aivela-Loopback-*' -or $_.DisplayName -like 'Aivela-Loopback-*' }
    foreach ($rule in $found) {
      $app = $rule | Get-NetFirewallApplicationFilter
      $addr = $rule | Get-NetFirewallAddressFilter
      $port = $rule | Get-NetFirewallPortFilter
      $rules += [pscustomobject]@{
        name = $rule.Name; group = [string]$rule.Group; program = [string]$app.Program; direction = $rule.Direction.ToString()
        action = $rule.Action.ToString(); profile = $rule.Profile.ToString(); enabled = $rule.Enabled.ToString()
        local = @($addr.LocalAddress); remote = @($addr.RemoteAddress); protocol = [string]$port.Protocol
        edge = $rule.EdgeTraversalPolicy.ToString(); store = $store
      }
    }
  }
  $fw = @{}
  Get-NetFirewallProfile | ForEach-Object { $fw[$_.Name] = [bool]$_.Enabled }
  $net = @(Get-NetConnectionProfile | ForEach-Object { [pscustomobject]@{ alias = $_.InterfaceAlias; category = $_.NetworkCategory.ToString() } })
  $procs = @(Get-CimInstance Win32_Process -Filter "Name='Aivela.exe' OR Name='python.exe' OR Name='opencode.exe'" |
    ForEach-Object { [pscustomobject]@{ pid = $_.ProcessId; parent = $_.ParentProcessId; name = $_.Name; path = $_.ExecutablePath } })
  $reg = Get-ItemProperty -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Aivela' -ErrorAction SilentlyContinue
  $targets = @{}
  foreach ($cell in $script:FixedCells) {
    $t = Join-Path (Join-Path $TargetRoot $cell) 'Aivela'
    $marker = $null
    $markerPath = Join-Path $t '.aivela-installed'
    if (Test-Path -LiteralPath $markerPath -PathType Leaf) { $marker = (Get-Content -LiteralPath $markerPath -TotalCount 1) }
    $targets[$t] = [pscustomobject]@{
      exists = (Test-Path -LiteralPath $t -PathType Container)
      has_exe = (Test-Path -LiteralPath (Join-Path $t 'Aivela.exe') -PathType Leaf)
      marker = $marker
    }
  }
  [pscustomobject]@{
    schema = 'aivela.p4-snapshot/1'; taken_at = [DateTime]::UtcNow.ToString('o'); mode = $Mode; stage = $Stage; target_root = $TargetRoot
    run_id = $runId
    host = [pscustomobject]@{ powershell = $PSVersionTable.PSVersion.ToString(); is_admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator) }
    firewall_profiles = $fw; network_profiles = $net; rules = $rules; processes = $procs
    registry = [pscustomobject]@{ uninstall_key_present = ($null -ne $reg); install_location = $reg.InstallLocation; display_version = $reg.DisplayVersion }
    targets = $targets
  }
}

$script:Scenarios = @('fresh-install', 'upgrade-in-place', 'reinstall-duplicate', 'repair-refused', 'repair-approved-fixed-dir', 'uninstall-and-conflict')
$script:FixedCells = @()
foreach ($network in @('Public', 'Private')) { foreach ($scenario in $Scenarios) { $script:FixedCells += "$network-fixed-$scenario" } }

$snapshot = Get-AivelaSnapshot
# The raw snapshot holds real paths; it stays in %TEMP% and is removed after Python wrote a scrubbed copy.
$tmpSnapshot = Join-Path $env:TEMP ("aivela-p4lab-snapshot-" + [Guid]::NewGuid().ToString('N') + '.json')
$snapshot | ConvertTo-Json -Depth 8 -Compress | Set-Content -LiteralPath $tmpSnapshot -Encoding UTF8
try {
  & $Python -B (Join-Path $labDir 'run.py') --run-id $runId matrix-plan --snapshot $tmpSnapshot --stage $Stage --target-root $TargetRoot --out $Out | Out-Null
  $planExit = $LASTEXITCODE
} finally {
  Remove-Item -LiteralPath $tmpSnapshot -Force -ErrorAction SilentlyContinue
}
if ($planExit -notin @(0, 2)) { Fail "matrix-plan failed with exit code $planExit" }

if ($Mode -eq 'DryRun') {
  $cellCount = $script:FixedCells.Count * 2
  Write-Output ("dry-run complete: {0} cells, none executed; see {1}" -f $cellCount, (Join-Path $Out 'matrix.csv'))
  exit 0
}

# ----------------------------------------------------------------- Execute gate (never reached without an authorization)
if (-not $Authorization -or -not $Cell -or $Cell -ne $ConfirmCell) { Fail 'Execute needs -Authorization, -Cell and a matching -ConfirmCell' }
if (-not (Test-Path -LiteralPath $Authorization -PathType Leaf)) { Fail "authorization file not found: $Authorization" }
try { $auth = Get-Content -LiteralPath $Authorization -Raw | ConvertFrom-Json } catch { Fail 'authorization file is not JSON' }
if ($auth.schema -ne 'aivela.p4-authorization/1') { Fail 'authorization schema must be aivela.p4-authorization/1' }
foreach ($field in @('approval_id', 'approved_by', 'expires_at', 'disposable_root')) {
  if (-not $auth.$field) { Fail "authorization lacks $field" }
}
if ([DateTime]::Parse($auth.expires_at).ToUniversalTime() -le [DateTime]::UtcNow) { Fail 'authorization expired' }
$disposable = [IO.Path]::GetFullPath([string]$auth.disposable_root).TrimEnd('\')
if (-not ($TargetRoot -ieq $disposable -or $TargetRoot.StartsWith($disposable + '\', [StringComparison]::OrdinalIgnoreCase))) { Fail 'TargetRoot is outside the authorized disposable_root' }
if (@($auth.approved_cells) -notcontains $Cell) { Fail "cell $Cell is not in approved_cells" }
if ($script:FixedCells -notcontains $Cell) { Fail "unknown fixed-dir cell $Cell" }
$wantedNetwork = $Cell.Split('-')[0]
$observed = @($snapshot.network_profiles | ForEach-Object { $_.category } | Select-Object -Unique)
if ($observed -notcontains $wantedNetwork) { Fail "network is '$observed', the cell needs '$wantedNetwork'" }

$scenario = $Cell.Substring($Cell.IndexOf('-', 8) + 1)
$installDir = Join-Path (Join-Path $TargetRoot $Cell) 'Aivela'
$ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$common = @('-Silent', '-NoShortcuts', '-NoRegistry', '-NoLaunch', '-InstallDir', $installDir)
$actions = switch ($scenario) {
  'uninstall-and-conflict' { @(@{ file = 'Uninstall-Aivela.ps1'; args = @('-Silent', '-NoRegistry', '-InstallDir', $installDir) }) }
  'repair-approved-fixed-dir' {
    if ([bool]$auth.allow_loopback_uac) { @(@{ file = 'Install-Aivela.ps1'; args = ($common + '-AllowLoopback') }) }
    else { Fail 'cell needs allow_loopback_uac=true in the authorization' }
  }
  default { @(@{ file = 'Install-Aivela.ps1'; args = $common }) }
}
foreach ($action in $actions) {
  $scriptFile = Join-Path $Stage $action.file
  if (-not (Test-Path -LiteralPath $scriptFile -PathType Leaf)) { Fail "stage lacks $($action.file)" }
  $process = Start-Process -FilePath $ps -ArgumentList (@('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $scriptFile) + $action.args) -Wait -PassThru -WindowStyle Hidden
  if ($process.ExitCode -ne 0) { Fail "$($action.file) exited with $($process.ExitCode)" }
}
# Post-check through the same read-only machinery: the after-snapshot is compared by run.py plan-install.
$after = Join-Path $env:TEMP ("aivela-p4lab-after-" + [Guid]::NewGuid().ToString('N') + '.json')
Get-AivelaSnapshot | ConvertTo-Json -Depth 8 -Compress | Set-Content -LiteralPath $after -Encoding UTF8
try {
  & $Python -B (Join-Path $labDir 'run.py') --run-id $runId plan-install --stage $Stage --target $installDir --out $Out --snapshot $after | Out-Null
} finally {
  Remove-Item -LiteralPath $after -Force -ErrorAction SilentlyContinue
}
Write-Output "cell $Cell executed; review $Out"
exit 0
