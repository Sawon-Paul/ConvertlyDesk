# Installs the built package for testing, checks it from inside its container, removes it.
# Needs Developer Mode (Settings > System > Advanced). Close the app first.
param([string]$Samples, [switch]$Keep)
$ErrorActionPreference = 'Stop'
$build = if ($env:UNICONV_BUILD) { $env:UNICONV_BUILD } else { "$env:LOCALAPPDATA\UniversalConverterBuild" }
$manifest = Join-Path $build 'package\AppxManifest.xml'
$name = ([xml](Get-Content $manifest -Encoding UTF8)).Package.Identity.Name
Add-AppxPackage -Register $manifest
$pkg = Get-AppxPackage -Name $name
"installed: $($pkg.PackageFullName)"
try {
    $exe = Join-Path $pkg.InstallLocation 'UniversalConverter.exe'
    $work = Join-Path $pkg.InstallLocation '..\installed_test'
    New-Item -ItemType Directory -Force $work | Out-Null
    $result = Join-Path $work 'result.txt'
    if (Test-Path $result) { Remove-Item $result }
    $script = Join-Path $PSScriptRoot 'installed_check.py'
    Invoke-CommandInDesktopPackage -PackageFamilyName $pkg.PackageFamilyName -AppId App -Command $exe `
        -Args "`"$script`" `"$work`" `"$Samples`""
    $end = (Get-Date).AddMinutes(15)
    while (-not ((Test-Path $result) -and (Select-String -Quiet 'FINISHED' $result)) -and (Get-Date) -lt $end) { Start-Sleep 1 }
    Get-Content $result -Encoding UTF8
    Start-Process "shell:AppsFolder\$($pkg.PackageFamilyName)!App"
    Start-Sleep 6
    $w = Get-Process UniversalConverter -ErrorAction SilentlyContinue | Where-Object MainWindowTitle
    if ($w) { "window opens from the Start menu: yes ($($w.MainWindowTitle))"; $w | ForEach-Object { $_.CloseMainWindow() | Out-Null } }
    else { 'window opens from the Start menu: NO' }
} finally {
    if (-not $Keep) { Start-Sleep 3; Remove-AppxPackage $pkg.PackageFullName; 'removed again' }
}
