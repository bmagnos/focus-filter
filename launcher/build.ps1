# Rebuilds FocusFilter.exe with the C# compiler that is part of Windows.
$ErrorActionPreference = 'Stop'
$csc = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$out = Join-Path (Split-Path $PSScriptRoot) 'FocusFilter.exe'
& $csc /nologo /target:exe /platform:anycpu /optimize+ "/out:$out" "/win32icon:$(Join-Path $PSScriptRoot 'FocusFilter.ico')" (Join-Path $PSScriptRoot 'FocusFilter.cs')
if ($LASTEXITCODE -ne 0) { throw 'Build failed.' }
"Built $out"
