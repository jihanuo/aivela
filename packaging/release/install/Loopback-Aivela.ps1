param([Parameter(Mandatory)][ValidateSet('Add','Remove','Check')][string]$Action)
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath($PSScriptRoot).TrimEnd('\')
if ($root -notmatch '^[A-Za-z]:\\' -or $root -match '[%*?\[\]]') { throw 'Fixed local folder required' }
$hash = [Security.Cryptography.SHA256]::Create()
$id = [BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($root.ToLowerInvariant()))).Replace('-','').Substring(0,24)
$group = "Aivela-Loopback-$id"
$added = @()
try {
    foreach ($relative in @('brain\python\python.exe','resources\opencode.exe')) {
        $exe = Join-Path $root $relative
        $name = "$group-$([IO.Path]::GetFileNameWithoutExtension($exe))"
        $rule = Get-NetFirewallRule -PolicyStore PersistentStore -Name $name -ErrorAction SilentlyContinue
        if ($rule) {
            if ($rule.Group -ne $group -or ($rule | Get-NetFirewallApplicationFilter).Program -ine $exe) {
                throw 'Conflicting firewall rule; no change permitted'
            }
            if ($Action -eq 'Remove') {
                $rule | Remove-NetFirewallRule -ErrorAction Stop
                continue
            }
            $addr = $rule | Get-NetFirewallAddressFilter
            $port = $rule | Get-NetFirewallPortFilter
            if (($addr.RemoteAddress -join ',') -ne '127.0.0.1' -or ($addr.LocalAddress -join ',') -ne '127.0.0.1' -or
                $port.Protocol -ne 'TCP' -or $rule.Direction -ne 'Inbound' -or $rule.Action -ne 'Allow' -or
                $rule.Profile -ne 'Public' -or $rule.Enabled -ne 'True') { throw 'Unexpected rule scope' }
        } elseif ($Action -eq 'Add') {
            if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw 'Incomplete installation' }
            $created = New-NetFirewallRule -PolicyStore PersistentStore -Group $group -Name $name -DisplayName $name -Direction Inbound -Action Allow -Profile Public -Program $exe -Protocol TCP -LocalAddress 127.0.0.1 -RemoteAddress 127.0.0.1 -EdgeTraversalPolicy Block
            $added += $created
        } elseif ($Action -eq 'Check') { throw 'Rule missing' }
    }
} catch {
    foreach ($created in $added) { $created | Remove-NetFirewallRule }
    throw
}
