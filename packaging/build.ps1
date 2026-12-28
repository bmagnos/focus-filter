# Makes dist\FocusFilter-Setup.exe from the source code, with one command:
#
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1
#
# Needs 64-bit Python 3.13 and, the first time, the internet. Everything it downloads or makes
# on the way goes to -Work; nothing is installed on this PC. See README.md here.
param(
    [string]$Python = '',     # python.exe to build with; otherwise it is looked for
    [string]$Work = (Join-Path ([IO.Path]::GetTempPath()) 'focusfilter-build'),   # short: Windows' path limit
    [switch]$Test             # dist\FocusFilter-Test-Setup.exe instead, see README.md
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Root = Split-Path $PSScriptRoot
$Dist = Join-Path $Root 'dist'

# Inno Setup makes the setup. Pinned: another file than this one is refused.
$InnoUrl = 'https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/innosetup-6.7.4.exe'
$InnoSha = 'a549929319f9120716677c685535ca4671e4b937b5fdc87e2585f32d8eb30e8c'
$InnoBy  = 'CN=Pyrsys B.V.,*'

# Parts of the browser, pinned in the same way. To take a newer one, change all three.
$Parts = @{
    webview2 = @('1.0.4443.33', 'a570cb0767db31c525040c4f889aa32cedbd71ff92d5fc2e0e98b85f9530d44b',
        'https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/{0}/microsoft.web.webview2.{0}.nupkg')
    ublock   = @('2026.1223.54', '23786d6edc047dbb0705bfa23b1abaea564e0569baa8868599f858c35450ebb5',
        'https://github.com/uBlockOrigin/uBOL-home/releases/download/{0}/uBOLite_{0}.chromium.zip')
}

function Invoke-Tool([string]$What, [string]$File) {
    $ErrorActionPreference = 'Continue'   # messages on stderr are no reason to stop
    & $File @args | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE)." }
}

function Test-Python([string]$File, [string[]]$Before) {
    $ErrorActionPreference = 'Continue'
    try { $v = & $File @Before -c 'import sys; print(sys.version_info[:2] == (3, 13) and sys.maxsize > 2**32, sys.executable, sep=chr(10))' 2>$null }
    catch { return $null }
    if ($LASTEXITCODE -eq 0 -and $v -and $v[0] -eq 'True') { $v[1] }
}

function Find-Python {
    if ($Python) {
        $found = Test-Python $Python
        if (-not $found) { throw "$Python is not a 64-bit Python 3.13." }
        return $found
    }
    foreach ($try in @(@('py', '-3.13'), @('python'), @('python3.13'))) {
        if (-not (Get-Command $try[0] -ErrorAction SilentlyContinue)) { continue }
        $found = Test-Python $try[0] @($try | Select-Object -Skip 1)
        if ($found) { return $found }
    }
    throw 'Python 3.13 (64-bit) was not found. Get it from python.org, or name it with -Python.'
}

# An environment of its own with exactly the pinned packages; made again when the list changes
function Get-Environment {
    $venv = Join-Path $Work 'venv'
    $py = Join-Path $venv 'Scripts\python.exe'
    $lists = (Join-Path $PSScriptRoot 'requirements-build.txt'), (Join-Path $Root 'requirements-run.txt')
    $want = ($lists | ForEach-Object { (Get-FileHash -LiteralPath $_).Hash }) -join ' '
    $done = Join-Path $venv 'done.txt'
    if ((Test-Path -LiteralPath $done) -and (Get-Content -LiteralPath $done) -eq $want) { return $py }
    if (Test-Path -LiteralPath $venv) { Remove-Item -LiteralPath $venv -Recurse -Force }
    $from = Find-Python
    Write-Host "Setting up the build environment with $from"
    Invoke-Tool 'Making the environment' $from -m venv $venv
    Invoke-Tool 'Getting the packages' $py -m pip install --disable-pip-version-check --only-binary :all: -r $lists[0]
    Set-Content -LiteralPath $done $want
    $py
}

function Test-Inno([string]$File) {
    if ((Get-FileHash -LiteralPath $File -Algorithm SHA256).Hash -ne $InnoSha) { throw 'The download of Inno Setup is damaged or not the expected file.' }
    $s = Get-AuthenticodeSignature -LiteralPath $File
    if ($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notlike $InnoBy) { throw 'Inno Setup does not have the expected signature.' }
}

# /PORTABLE=1: no shortcuts, no file types, no entry in the list of apps
function Get-Inno {
    $dir = Join-Path $Work 'inno-6.7.4'
    $iscc = Join-Path $dir 'ISCC.exe'
    if (Test-Path -LiteralPath $iscc) { return $iscc }
    $file = Join-Path $Work 'innosetup-6.7.4.exe'
    if (-not (Test-Path -LiteralPath $file)) {
        Write-Host 'Getting Inno Setup'
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -UseBasicParsing -Uri $InnoUrl -OutFile "$file.part"
        Move-Item -LiteralPath "$file.part" $file -Force
    }
    try { Test-Inno $file } catch { Remove-Item -LiteralPath $file -Force; throw }
    $p = Start-Process $file "/PORTABLE=1 /CURRENTUSER /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /DIR=`"$dir`"" -PassThru -Wait
    if ($p.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $iscc)) { throw "Unpacking Inno Setup failed (exit code $($p.ExitCode))." }
    $iscc
}

# The folder with one of $Parts. Unpacked anew each time: the browser adds files to uBlock's.
function Get-Part([string]$Name) {
    $version, $sha, $url = $Parts[$Name]
    $file = Join-Path $Work "$Name-$version.zip"
    if (-not (Test-Path -LiteralPath $file)) {
        Write-Host "Getting $Name $version"
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -UseBasicParsing -Uri ($url -f $version) -OutFile "$file.part"
        Move-Item -LiteralPath "$file.part" $file -Force
    }
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $sha) {
        Remove-Item -LiteralPath $file -Force
        throw "The download of $Name is damaged or not the expected file."
    }
    $dir = Join-Path $Work $Name
    if (Test-Path -LiteralPath $dir) { Remove-Item -LiteralPath $dir -Recurse -Force }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($file, $dir)
    $dir
}

# The picture on the left of the first and last page
function New-WizardImage([string]$File) {
    Add-Type -AssemblyName System.Drawing
    $b = New-Object Drawing.Bitmap 328, 628
    $g = [Drawing.Graphics]::FromImage($b)
    # the largest picture in the icon is a PNG file, and it is the last one
    $ico = [IO.File]::ReadAllBytes((Join-Path $Root 'launcher\FocusFilter.ico'))
    $at = 6 + 16 * ([BitConverter]::ToUInt16($ico, 4) - 1)
    $png = New-Object IO.MemoryStream $ico, ([BitConverter]::ToInt32($ico, $at + 12)), ([BitConverter]::ToInt32($ico, $at + 8))
    $pic = New-Object Drawing.Bitmap $png
    try {
        $g.Clear([Drawing.Color]::FromArgb(24, 28, 38))
        $g.InterpolationMode = 'HighQualityBicubic'
        $g.DrawImage($pic, 64, 180, 200, 200)
        $b.Save($File, [Drawing.Imaging.ImageFormat]::Png)
    } finally { $pic.Dispose(); $png.Dispose(); $g.Dispose(); $b.Dispose() }
}

try {
    # Builds give way to everything else on this PC. The programs started here inherit it.
    $me = Get-Process -Id $PID
    if ($me.PriorityClass -eq 'Normal') { $me.PriorityClass = 'BelowNormal' }

    $file = Join-Path $Root 'VERSION'
    if (-not (Test-Path -LiteralPath $file)) { throw 'The file VERSION is missing (one line, like 1.0.0).' }
    $version = [IO.File]::ReadAllText($file).Trim()
    if ($version -notmatch '^\d+\.\d+\.\d+$') { throw "VERSION must look like 1.2.3, not '$version'." }

    New-Item -ItemType Directory -Force $Work, $Dist | Out-Null
    $Work = (Resolve-Path -LiteralPath $Work).ProviderPath
    $app = Join-Path $Work 'app'       # what gets installed
    if (Test-Path -LiteralPath $app) { Remove-Item -LiteralPath $app -Recurse -Force }
    New-Item -ItemType Directory $app | Out-Null

    $py = Get-Environment
    $iscc = Get-Inno
    $sdk = Get-Part webview2
    $ublock = Get-Part ublock

    Write-Host "Building the engine $version"
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $env:FOCUSFILTER_VERSION = $version
    Invoke-Tool 'PyInstaller' $py -m PyInstaller --noconfirm --clean --log-level WARN `
        --distpath $app --workpath (Join-Path $Work 'pyinstaller') (Join-Path $PSScriptRoot 'engine.spec')
    $engine = Join-Path $app 'engine\engine.exe'

    # A new Windows has no Visual C++ runtime, and ONNX Runtime crashes with one before 14.40
    foreach ($dll in 'msvcp140.dll', 'msvcp140_1.dll', 'vcruntime140.dll', 'vcruntime140_1.dll') {
        $f = Join-Path $app "engine\_internal\$dll"
        if (-not (Test-Path -LiteralPath $f)) { throw "$dll is not in the build. Install the Visual C++ runtime on this PC." }
        $v = (Get-Item -LiteralPath $f).VersionInfo
        if ($v.FileMajorPart -ne 14 -or $v.FileMinorPart -lt 40) { throw "$dll is too old ($($v.FileVersion)). Update the Visual C++ runtime on this PC." }
    }

    Write-Host 'Checking the engine'
    $before = $env:FOCUSFILTER_USER
    $env:FOCUSFILTER_USER = Join-Path $Work 'check'
    try { Invoke-Tool 'The check of the engine' $engine --check-setup } finally { $env:FOCUSFILTER_USER = $before }

    & (Join-Path $PSHOME 'powershell.exe') -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root 'browser\build.ps1') -Sdk $sdk -Ublock $ublock -Out $app | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'Building FocusFilter.exe failed.' }
    [IO.File]::WriteAllText((Join-Path $app 'VERSION'), "$version`r`n")

    Write-Host 'Making the setup'
    New-WizardImage (Join-Path $Work 'wizard.png')
    $name = if ($Test) { 'FocusFilter-Test-Setup' } else { 'FocusFilter-Setup' }
    $defines = @("/DAppVersion=$version", "/DFiles=$app", "/DPicture=$(Join-Path $Work 'wizard.png')")
    if ($Test) { $defines += '/DTEST=1' }
    Invoke-Tool 'Inno Setup' $iscc /Qp "/O$Dist" "/F$name" @defines (Join-Path $PSScriptRoot 'FocusFilter.iss')
    $out = Get-Item -LiteralPath (Join-Path $Dist "$name.exe")
    Write-Host ("Built {0}  ({1:N1} MB)" -f $out.FullName, ($out.Length / 1MB))
} catch {
    Write-Host "Problem: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
