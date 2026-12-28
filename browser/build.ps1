# Builds FocusFilter.exe, and the parts of the browser in engine\browser next to it.
# packaging\build.ps1 calls it, with the two downloads that it needs:
#   -Sdk     unpacked Microsoft.Web.WebView2 package from nuget.org
#   -Ublock  unpacked uBlock Origin Lite (chromium) from github.com/uBlockOrigin/uBOL-home
# It uses the C# compiler that is part of Windows (C# 5).
param([Parameter(Mandatory)][string]$Sdk, [Parameter(Mandatory)][string]$Ublock, [Parameter(Mandatory)][string]$Out)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
$parts = Join-Path $Out 'engine\browser'
if (Test-Path -LiteralPath $parts) { Remove-Item -LiteralPath $parts -Recurse -Force }
New-Item -ItemType Directory -Force "$parts\licenses\webview2" | Out-Null
$lib = Join-Path $Sdk 'lib\net462'
Copy-Item "$lib\Microsoft.Web.WebView2.Core.dll", "$lib\Microsoft.Web.WebView2.WinForms.dll", "$Sdk\runtimes\win-x64\native\WebView2Loader.dll", "$PSScriptRoot\ahead.js", "$PSScriptRoot\clean.js" $parts
Copy-Item "$PSScriptRoot\start" $parts -Recurse
Copy-Item "$Sdk\LICENSE.txt", "$Sdk\NOTICE.txt" "$parts\licenses\webview2"
Copy-Item $Ublock "$parts\ubol" -Recurse       # its licence, the GPLv3, is in there

$v = [IO.File]::ReadAllText((Join-Path $root 'VERSION')).Trim()
$info = Join-Path ([IO.Path]::GetTempPath()) "FocusFilter-version-$PID.cs"
"using System.Reflection; [assembly: AssemblyVersion(`"$v.0`"), AssemblyCompany(`"bmagnos`")]" | Set-Content $info -Encoding UTF8
$csc = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
try {
    & $csc /nologo /target:winexe /platform:x64 /optimize+ "/out:$Out\FocusFilter.exe" /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:System.Web.Extensions.dll "/r:$parts\Microsoft.Web.WebView2.Core.dll" "/r:$parts\Microsoft.Web.WebView2.WinForms.dll" "/win32manifest:$root\launcher\app.manifest" "/win32icon:$root\launcher\FocusFilter.ico" $info "$PSScriptRoot\Program.cs" "$PSScriptRoot\Browser.cs" "$root\launcher\Updater.cs"
    if ($LASTEXITCODE -ne 0) { throw 'Build failed.' }
} finally { Remove-Item $info }
"Built $Out\FocusFilter.exe"
