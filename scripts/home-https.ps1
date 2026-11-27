param(
    [ValidateSet('Prepare','Install','Run','Status','Firewall','Uninstall','Export','RestrictBackend','VerifyLifecycle')][string]$Action='Status',
    [string]$Address='',
    [int]$Port=9443,
    [switch]$KeepPlaintextBlock
)
$ErrorActionPreference='Stop'
$repo=Split-Path $PSScriptRoot -Parent
$state=Join-Path $repo 'data\home-https'
$binary=Join-Path $state 'caddy.exe'
$config=Join-Path $state 'Caddyfile'
$taskName='EmptyOS Home HTTPS'
$ruleName='EmptyOS-Home-HTTPS'
$blockName='EmptyOS-Home-HTTPS-PlaintextBlock'
$blockDescription="EmptyOS home HTTPS plaintext protection: $state"
$scriptPath=$PSCommandPath
function Protect-OwnedStorage([string]$Path) {
    $items=[Collections.Generic.List[System.IO.FileSystemInfo]]::new()
    $pending=[Collections.Generic.Queue[string]]::new()
    $pending.Enqueue($Path)
    while($pending.Count -gt 0){
        $item=Get-Item -LiteralPath $pending.Dequeue() -Force
        if($item.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Certificate storage must not contain links or junctions'}
        $items.Add($item)
        if($item.PSIsContainer){foreach($child in Get-ChildItem -LiteralPath $item.FullName -Force){$pending.Enqueue($child.FullName)}}
    }
    $owner=[Security.Principal.WindowsIdentity]::GetCurrent().User
    $system=[Security.Principal.SecurityIdentifier]::new('S-1-5-18')
    foreach($item in $items){
        if($item.PSIsContainer){
            $acl=[Security.AccessControl.DirectorySecurity]::new()
            $flags=[Security.AccessControl.InheritanceFlags]'ContainerInherit,ObjectInherit'
        } else {
            $acl=[Security.AccessControl.FileSecurity]::new()
            $flags=[Security.AccessControl.InheritanceFlags]::None
        }
        $acl.SetOwner($owner)
        $acl.SetAccessRuleProtection($true,$false)
        foreach($sid in @($owner,$system)){
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl',$flags,'None','Allow'))
        }
        Set-Acl -LiteralPath $item.FullName -AclObject $acl
        $actual=Get-Acl -LiteralPath $item.FullName
        $rules=$actual.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])
        foreach($rule in $rules){if($rule.IdentityReference.Value -notin @($owner.Value,$system.Value)){throw 'Unexpected certificate storage access rule'}}
    }
}
function Assert-Endpoint {
    $endpoint=Get-Content -LiteralPath (Join-Path $state 'endpoint.json') -Raw | ConvertFrom-Json
    $script:Address=$endpoint.address
    $script:Port=[int]$endpoint.port
    $script:local=Get-NetIPAddress -AddressFamily IPv4 -IPAddress $Address -ErrorAction Stop
    if (@($local).Count -ne 1) { throw 'Expected one matching home network interface' }
}
function Ensure-PlaintextBlock {
    $homeBytes=([Net.IPAddress]::Parse($Address)).GetAddressBytes()
    $physical=@(foreach($adapter in Get-NetAdapter -Physical | Where-Object Status -eq 'Up'){
        foreach($candidateAddress in Get-NetIPAddress -AddressFamily IPv4 -InterfaceIndex $adapter.ifIndex -ErrorAction SilentlyContinue){
            $candidateBytes=([Net.IPAddress]::Parse($candidateAddress.IPAddress)).GetAddressBytes()
            $same=$true
            for($bit=0;$bit -lt $local.PrefixLength;$bit++){
                $index=[int][Math]::Floor($bit/8)
                $mask=1 -shl (7-($bit%8))
                if(($candidateBytes[$index] -band $mask) -ne ($homeBytes[$index] -band $mask)){$same=$false;break}
            }
            if($same){$adapter.Name;break}
        }
    })
    if($physical.Count -eq 0){throw 'No active physical home network interface found'}
    $existing=Get-NetFirewallRule -Name $blockName -ErrorAction SilentlyContinue
    if($existing){
        $ports=$existing | Get-NetFirewallPortFilter
        $addresses=$existing | Get-NetFirewallAddressFilter
        $interfaces=$existing | Get-NetFirewallInterfaceFilter
        $program=$existing | Get-NetFirewallApplicationFilter
        if($existing.Description -ne $blockDescription -or [string]$existing.Action -ne 'Block' -or [string]$existing.Direction -ne 'Inbound' -or [string]$existing.Enabled -ne 'True' -or [string]$existing.Profile -ne 'Any' -or [string]$ports.Protocol -notin @('TCP','6') -or [string]$ports.LocalPort -ne '9000' -or [string]$ports.RemotePort -ne 'Any' -or [string]$program.Program -ne 'Any' -or (Compare-Object @($addresses.LocalAddress) @('Any')) -or (Compare-Object @($addresses.RemoteAddress) @('LocalSubnet')) -or (Compare-Object @($interfaces.InterfaceAlias) $physical)){
            throw 'Existing plaintext rule does not match this installation and its exact interface/subnet scope'
        }
        Write-Output 'Verified existing owned plaintext block; retained throughout lifecycle verification'
        return
    }
    Write-Output "Block inbound TCP 9000 from LocalSubnet on physical interfaces: $($physical -join ', '); all profiles; loopback and Tailscale interfaces excluded"
    New-NetFirewallRule -Name $blockName -DisplayName 'EmptyOS Home Plaintext HTTP Block' -Description $blockDescription -Direction Inbound -Action Block -Protocol TCP -LocalPort 9000 -RemoteAddress LocalSubnet -InterfaceAlias $physical -Profile Any | Out-Null
}
switch($Action) {
    'RestrictBackend' {
        python (Join-Path $PSScriptRoot 'home_https.py') restrict-backend
        if($LASTEXITCODE -ne 0){throw 'Backend configuration update failed'}
    }
    'Prepare' {
        # No built-in address: reuse the endpoint prepared earlier, else the operator names it.
        if(-not $Address -and (Test-Path -LiteralPath (Join-Path $state 'endpoint.json'))){
            $requestedPort=$Port
            Assert-Endpoint
            # Assert-Endpoint restores the stored port too; an explicitly passed -Port still wins.
            if($PSBoundParameters.ContainsKey('Port')){$script:Port=$requestedPort}
        }
        if(-not $Address){throw "Pass -Address <this PC's home LAN IPv4 address> the first time"}
        $null=Get-NetIPAddress -AddressFamily IPv4 -IPAddress $Address -ErrorAction Stop
        $null=New-Item -ItemType Directory -Path $state -Force
        Protect-OwnedStorage $state
        python (Join-Path $PSScriptRoot 'home_https.py') prepare --address $Address --port $Port
        if($LASTEXITCODE -ne 0){throw 'Preparation failed'}
        & $binary validate --config $config --adapter caddyfile
        if($LASTEXITCODE -ne 0){throw 'Invalid Caddy configuration'}
    }
    'Run' {
        Assert-Endpoint
        $process=Start-Process -FilePath $binary -ArgumentList "run --config `"$config`" --adapter caddyfile" -WindowStyle Hidden -RedirectStandardError (Join-Path $state 'caddy.log') -RedirectStandardOutput (Join-Path $state 'caddy.stdout.log') -Wait -PassThru
        exit $process.ExitCode
    }
    'Install' {
        Assert-Endpoint
        if(Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue){throw 'Task already exists; inspect Status first'}
        if(Get-NetTCPConnection -LocalPort $Port -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -gt 0 -and $_.RemotePort -eq 0 }){throw 'HTTPS port already in use'}
        if(Get-NetTCPConnection -LocalPort 19443 -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -gt 0 -and $_.RemotePort -eq 0 }){throw 'Loopback proxy control port already in use'}
        $who=[Security.Principal.WindowsIdentity]::GetCurrent().Name
        $actionDef=New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -WindowStyle Hidden -File `"$scriptPath`" -Action Run"
        $trigger=New-ScheduledTaskTrigger -AtLogOn -User $who
        $principal=New-ScheduledTaskPrincipal -UserId $who -LogonType Interactive -RunLevel Limited
        $settings=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
        Register-ScheduledTask -TaskName $taskName -Action $actionDef -Trigger $trigger -Principal $principal -Settings $settings | Out-Null
        Start-ScheduledTask -TaskName $taskName
    }
    'Firewall' {
        Assert-Endpoint
        $profile=Get-NetConnectionProfile -InterfaceIndex $local.InterfaceIndex
        if($profile.NetworkCategory -ne 'Private'){throw 'Home interface must be a trusted Private network'}
        $description="TCP $Address`:$Port; interface $($local.InterfaceAlias); Private profile; LocalSubnet only"
        Write-Output $description
        if(Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue){throw 'Rule already exists; inspect it before replacing'}
        Ensure-PlaintextBlock
        New-NetFirewallRule -Name $ruleName -DisplayName 'EmptyOS Home HTTPS' -Description $description -Direction Inbound -Action Allow -Protocol TCP -LocalAddress $Address -LocalPort $Port -RemoteAddress LocalSubnet -InterfaceAlias $local.InterfaceAlias -Profile Private -Program $binary | Out-Null
    }
    'Export' {
        python (Join-Path $PSScriptRoot 'home_https.py') export
        if($LASTEXITCODE -ne 0){throw 'Connection export failed'}
    }
    'Status' {
        if(Test-Path -LiteralPath (Join-Path $state 'endpoint.json')){Assert-Endpoint; Write-Output "Home endpoint: https://$Address`:$Port ($($local.InterfaceAlias))"}
        Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue | Select-Object TaskName,State
        Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue | Select-Object Name,Enabled,Profile
        Get-NetFirewallRule -Name $blockName -ErrorAction SilentlyContinue | Select-Object Name,Enabled,Profile
        if(Test-Path -LiteralPath $config){
            python (Join-Path $PSScriptRoot 'home_https.py') status
            if($LASTEXITCODE -ne 0){throw 'Home HTTPS health check failed'}
        }
    }
    'Uninstall' {
        $admin=[Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
        if((@(Get-NetFirewallRule -Name $ruleName,$blockName -ErrorAction SilentlyContinue).Count -gt 0) -and -not $admin.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'Run Uninstall as administrator so the task and owned firewall rules can be removed'}
        $block=Get-NetFirewallRule -Name $blockName -ErrorAction SilentlyContinue
        if($block -and $block.Description -ne $blockDescription){throw 'Plaintext block rule belongs to a different installation'}
        $task=Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        if($task){
            if($task.Actions.Arguments -notlike "*`"$scriptPath`" -Action Run*"){throw 'Task belongs to a different installation'}
            $listener=Get-NetTCPConnection -LocalPort 19443 -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -gt 0 -and $_.RemotePort -eq 0 }
            if($listener){
                foreach($socket in $listener){if($socket.LocalAddress -ne '127.0.0.1' -or (Get-Process -Id $socket.OwningProcess).Path -ne $binary){throw 'Proxy control port belongs to a different process'}}
                & $binary stop --address 127.0.0.1:19443
                if($LASTEXITCODE -ne 0){throw 'Could not stop this installation through its local control port'}
            }
            Stop-ScheduledTask -TaskName $taskName
            Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
        }
        $rule=Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue
        if($rule){
            $app=$rule | Get-NetFirewallApplicationFilter
            if($app.Program -ne $binary){throw 'Firewall rule belongs to a different installation'}
            $rule | Remove-NetFirewallRule
        }
        if($block -and -not $KeepPlaintextBlock){$block | Remove-NetFirewallRule}
        Write-Output 'Proxy task and HTTPS allow rule removed. Certificates retained for future reinstall.'
    }
    'VerifyLifecycle' {
        $admin=[Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
        if(-not $admin.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'Run lifecycle verification as administrator'}
        Assert-Endpoint
        Ensure-PlaintextBlock
        & $scriptPath -Action Uninstall -KeepPlaintextBlock
        & $scriptPath -Action Prepare -Address $Address -Port $Port
        & $scriptPath -Action Install
        & $scriptPath -Action Firewall
        Start-Sleep -Seconds 3
        & $scriptPath -Action Status
    }
}
