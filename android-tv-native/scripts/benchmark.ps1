param(
    [string]$AdbPath = 'adb',
    [string]$Serial = '',
    [ValidatePattern('^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$')]
    [string]$Package = 'com.phimtv.nativeapp',
    [ValidateRange(1, 30)][int]$Iterations = 5,
    [string]$OutputDirectory = ''
)
$ErrorActionPreference = 'Stop'
if (!$OutputDirectory) {
    $OutputDirectory = Join-Path $PSScriptRoot ('../benchmark-results/' + $Package + '-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
}
$deviceArgs = @()
if ($Serial) { $deviceArgs = @('-s', $Serial) }
function Invoke-Device {
    param([string[]]$Arguments)
    $result = & $AdbPath @deviceArgs @Arguments 2>&1
    if ($LASTEXITCODE -ne 0) { throw ($result -join [Environment]::NewLine) }
    return $result
}
$state = Invoke-Device -Arguments @('get-state')
if (($state -join '').Trim() -ne 'device') { throw 'Connect and authorize one Android device, or pass -Serial.' }
$resolved = Invoke-Device -Arguments @('shell', 'cmd', 'package', 'resolve-activity', '--brief', $Package)
$component = $resolved | Where-Object { $_ -match '^[a-zA-Z0-9_.]+/[a-zA-Z0-9_.$]+$' } | Select-Object -Last 1
if (!$component) { throw 'No launcher activity found. Install the selected package first.' }
New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null
$deviceInfo = @(
    'Package: ' + $Package
    'Model: ' + ((Invoke-Device -Arguments @('shell','getprop','ro.product.model')) -join '')
    'Android: ' + ((Invoke-Device -Arguments @('shell','getprop','ro.build.version.release')) -join '')
    'ABI: ' + ((Invoke-Device -Arguments @('shell','getprop','ro.product.cpu.abilist')) -join '')
    Invoke-Device -Arguments @('shell','cat','/proc/meminfo')
)
$deviceInfo | Set-Content -LiteralPath (Join-Path $OutputDirectory 'device.txt') -Encoding utf8
$rows = @()
for ($i = 1; $i -le $Iterations; $i++) {
    Invoke-Device -Arguments @('shell','am','force-stop',$Package) | Out-Null
    $startup = Invoke-Device -Arguments @('shell','am','start','-W','-n',$component.Trim())
    $startup | Set-Content -LiteralPath (Join-Path $OutputDirectory ('startup-' + $i + '.txt')) -Encoding utf8
    $startupText = $startup -join [Environment]::NewLine
    if ($startupText -notmatch '(?m)^Status:\s*ok\s*$') { throw ('Startup failed on iteration ' + $i) }
    $total = [regex]::Match($startupText, '(?m)^TotalTime:\s*(\d+)')
    $wait = [regex]::Match($startupText, '(?m)^WaitTime:\s*(\d+)')
    $rows += [pscustomobject]@{
        Iteration = $i
        TotalTimeMs = if ($total.Success) { [int]$total.Groups[1].Value } else { $null }
        WaitTimeMs = if ($wait.Success) { [int]$wait.Groups[1].Value } else { $null }
    }
    Start-Sleep -Seconds 2
    Invoke-Device -Arguments @('shell','dumpsys','meminfo',$Package) |
        Set-Content -LiteralPath (Join-Path $OutputDirectory ('meminfo-' + $i + '.txt')) -Encoding utf8
}
$rows | Export-Csv -LiteralPath (Join-Path $OutputDirectory 'startup.csv') -NoTypeInformation -Encoding utf8
Invoke-Device -Arguments @('shell','dumpsys','gfxinfo',$Package) |
    Set-Content -LiteralPath (Join-Path $OutputDirectory 'gfxinfo.txt') -Encoding utf8
$rows | Format-Table -AutoSize
Write-Output ('Saved results: ' + [IO.Path]::GetFullPath($OutputDirectory))
