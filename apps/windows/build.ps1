# Builds Scholar-Setup.exe with the C# compiler included in Windows.
#   .\build.ps1     (webview2\ holds files from the Microsoft.Web.WebView2 NuGet package)
param([string]$WebView2 = "$PSScriptRoot\webview2")
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$csc = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $csc)) { $csc = "$env:WINDIR\Microsoft.NET\Framework\v4.0.30319\csc.exe" }
$out = Join-Path $PSScriptRoot 'out'
if (Test-Path $out) { Remove-Item $out -Recurse -Force }
New-Item -ItemType Directory "$out\app" | Out-Null

$files = @(
    @("$WebView2\lib\net462\Microsoft.Web.WebView2.Core.dll", 'Microsoft.Web.WebView2.Core.dll'),
    @("$WebView2\lib\net462\Microsoft.Web.WebView2.WinForms.dll", 'Microsoft.Web.WebView2.WinForms.dll'),
    @("$WebView2\LICENSE.txt", 'WebView2-LICENSE.txt'))
foreach ($arch in 'x64', 'x86', 'arm64') {
    $files += , @("$WebView2\runtimes\win-$arch\native\WebView2Loader.dll", "runtimes\win-$arch\native\WebView2Loader.dll")
}
foreach ($f in $files) {
    $to = Join-Path "$out\app" $f[1]
    New-Item -ItemType Directory -Force (Split-Path $to) | Out-Null
    Copy-Item $f[0] $to
}
Copy-Item Scholar.exe.config "$out\app\Scholar.exe.config"

$common = '/nologo', '/codepage:65001', '/optimize+', '/target:winexe', '/win32icon:..\icons\Scholar.ico', '/win32manifest:app.manifest'
& $csc @common /platform:anycpu "/out:$out\app\Scholar.exe" "/r:$out\app\Microsoft.Web.WebView2.Core.dll" "/r:$out\app\Microsoft.Web.WebView2.WinForms.dll" Scholar.cs
if ($LASTEXITCODE) { throw 'Scholar.exe did not compile' }

$res = Get-ChildItem "$out\app" -Recurse -File | ForEach-Object {
    $rel = $_.FullName.Substring("$out\app\".Length).Replace('\', '/')
    "/resource:$($_.FullName),app/$rel"
}
& $csc @common /platform:anycpu "/out:$out\Scholar-Setup.exe" @res Setup.cs
if ($LASTEXITCODE) { throw 'Scholar-Setup.exe did not compile' }
Get-Item "$out\app\Scholar.exe", "$out\Scholar-Setup.exe" | Select-Object Name, Length
