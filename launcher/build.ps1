# Rebuilds FocusFilter.exe from all .cs files here, with the C# compiler that is part of Windows.
param([string]$Out = (Join-Path (Split-Path $PSScriptRoot) 'FocusFilter.exe'))
$ErrorActionPreference = 'Stop'
$csc = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$version = Join-Path (Split-Path $PSScriptRoot) 'VERSION'
$v = if (Test-Path $version) { (Get-Content $version -Raw).Trim() } else { '0.0.0' }
if ($v -notmatch '^\d+\.\d+\.\d+$') { throw "VERSION should look like 1.2.3, not '$v'." }
$info = Join-Path ([IO.Path]::GetTempPath()) "FocusFilter-version-$PID.cs"
"using System.Reflection; [assembly: AssemblyVersion(`"$v.0`"), AssemblyCompany(`"bmagnos`")]" | Set-Content $info -Encoding UTF8
try {
    & $csc /nologo /target:winexe /platform:anycpu /optimize+ "/out:$Out" /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:System.Web.Extensions.dll "/win32manifest:$(Join-Path $PSScriptRoot 'app.manifest')" "/win32icon:$(Join-Path $PSScriptRoot 'FocusFilter.ico')" $info (Join-Path $PSScriptRoot '*.cs')
    if ($LASTEXITCODE -ne 0) { throw 'Build failed.' }
} finally { Remove-Item $info }
"Built $Out"
