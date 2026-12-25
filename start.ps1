# Sets up focusfilter on a plain Windows laptop, then runs it. Called by FocusFilter.exe and start.bat.
# Needs nothing installed and no admin rights (except the one Microsoft installer
# noted below). Everything goes in %USERPROFILE%\.focusfilter: delete that
# folder to undo it. Kept out of the repo folder so paths stay short and OneDrive
# doesn't sync a gigabyte of libraries. (Not in AppData: Store-packaged terminals
# redirect writes there, which breaks the Python install.)
#   start.bat                 set up if needed, then run
#   start.bat --setup-only    set up and check, don't run
#   start.bat --no-timing     any run.py option works
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'      # the progress bar makes downloads crawl
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$Repo   = $PSScriptRoot
$Base   = if ($env:FOCUSFILTER_HOME) { $env:FOCUSFILTER_HOME } else { Join-Path $env:USERPROFILE '.focusfilter' }
$Venv   = Join-Path $Base 'env'
$Py     = Join-Path $Venv 'Scripts\python.exe'
$Marker = Join-Path $Venv 'setup-done.txt'
$Reqs   = Join-Path $Repo 'requirements-run.txt'
$UvVer  = '0.14.0'
$UvSha  = '4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f'
$PyVer  = 'cpython-3.13.18-windows-x86_64-none'  # x64 also on ARM laptops (emulated)
$RunArgs   = @($args | Where-Object { $_ -ne '--setup-only' })
$SetupOnly = $args -contains '--setup-only'

function Invoke-Checked([string]$What, [scriptblock]$Do) {
    & $Do
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE)." }
}

# Once per folder: made on the first start and again if the folder moved, but not
# brought back if the user deleted it. Never a reason not to start.
function Add-DesktopShortcut {
    try {
        $exe = Join-Path $Repo 'FocusFilter.exe'
        $note = Join-Path $Base 'shortcut.txt'
        if (-not (Test-Path -LiteralPath $exe)) { return }
        if ((Test-Path -LiteralPath $note) -and ([IO.File]::ReadAllText($note) -eq $exe)) { return }
        $desktop = if ($env:FOCUSFILTER_DESKTOP) { $env:FOCUSFILTER_DESKTOP } else { [Environment]::GetFolderPath('Desktop') }  # finds a OneDrive desktop too
        $s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $desktop 'FocusFilter.lnk'))
        $s.TargetPath = $exe
        $s.WorkingDirectory = $Repo
        $s.IconLocation = "$exe,0"
        $s.Description = 'Blocks commercials in live streams'
        $s.Save()
        [IO.File]::WriteAllText($note, $exe)
        Write-Host 'Put a FocusFilter shortcut on the desktop.'
    } catch {
        Write-Host "Couldn't make the desktop shortcut ($($_.Exception.Message)). Starting anyway."
    }
}

try {
    if ([Environment]::OSVersion.Version.Build -lt 19041) {
        throw 'focusfilter needs Windows 10 version 2004 or newer.'
    }
    # hash of the text with LF line ends: a ZIP and a git clone differ only in those
    $text = [IO.File]::ReadAllText($Reqs).Replace("`r`n", "`n")
    $sha = [Security.Cryptography.SHA256]::Create()
    $want = "$PyVer " + [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($text))).Replace('-', '')
    $have = if (Test-Path $Marker) { (Get-Content $Marker -Raw).Trim() } else { '' }
    # an interrupted reinstall by an older version can leave the marker but not the libraries
    $gone = @('av', 'cv2', 'mss', 'numpy', 'psutil', 'torch' | Where-Object { -not (Test-Path (Join-Path $Venv "Lib\site-packages\$_\__init__.py")) })
    if ($have -ne $want -or $gone -or -not (Test-Path $Py)) {
        # updating: a running copy has the old libraries open, so stop it first
        if (Test-Path $Py) {
            & $Py (Join-Path $Repo 'replace_old.py')
            if ($LASTEXITCODE -eq 3) { throw 'An older focusfilter is still running. Close its window and try again.' }
        }
        if (Test-Path $Marker) { Remove-Item $Marker }   # if this gets interrupted, it must start over
        Write-Host 'First-time setup: downloads Python and the libraries (a few hundred MB). Only happens once.'
        New-Item -ItemType Directory -Force $Base | Out-Null

        if (-not (Test-Path (Join-Path $env:SystemRoot 'System32\mfplat.dll'))) {   # Windows "N" editions
            throw 'This Windows edition has no media features. Add them under Settings > Apps > Optional features > "Media Feature Pack", restart, and start focusfilter again.'
        }

        # 1. uv: one small program that fetches Python and the libraries
        $uvDir = Join-Path $Base "uv-$UvVer"
        $uv = Join-Path $uvDir 'uv.exe'
        if (-not (Test-Path $uv)) {
            Write-Host '[1/4] Getting the installer (uv)...'
            $zip = Join-Path $Base 'uv.zip'
            Invoke-WebRequest -UseBasicParsing -OutFile $zip "https://github.com/astral-sh/uv/releases/download/$UvVer/uv-x86_64-pc-windows-msvc.zip"
            if ((Get-FileHash $zip -Algorithm SHA256).Hash -ne $UvSha) {
                Remove-Item $zip
                throw 'The uv download is damaged or was changed. Try again.'
            }
            Expand-Archive $zip $uvDir -Force
            Remove-Item $zip
        }
        $env:UV_PYTHON_INSTALL_DIR = Join-Path $Base 'python'
        $env:UV_CACHE_DIR = Join-Path $Base 'cache'
        $env:UV_PYTHON_PREFERENCE = 'only-managed'

        # 2. our own Python, separate from any other on this PC
        Write-Host '[2/4] Getting Python...'
        Invoke-Checked 'Creating the environment' { & $uv venv --clear --python $PyVer $Venv }

        # 3. libraries
        Write-Host '[3/4] Installing the libraries (the slow part)...'
        Invoke-Checked 'Installing the libraries' { & $uv pip install --python $Py --only-binary :all: -r $Reqs }

        # torch needs Microsoft's C++ runtime, and a recent one: an old install lacks
        # the last two files. Most PCs are fine, a brand new one may have none.
        $sys32 = Join-Path $env:SystemRoot 'System32'
        $dlls = 'msvcp140.dll', 'vcruntime140.dll', 'vcruntime140_1.dll', 'msvcp140_atomic_wait.dll', 'vcruntime140_threads.dll'
        $missing = @($dlls | Where-Object { -not (Test-Path (Join-Path $sys32 $_)) })
        if (-not $missing) {
            $v = (Get-Item (Join-Path $sys32 'msvcp140.dll')).VersionInfo
            if ([version]"$($v.FileMajorPart).$($v.FileMinorPart)" -lt [version]'14.44') { $missing = @('msvcp140.dll (too old)') }
        }
        if ($missing) {
            Write-Host 'Installing the Microsoft Visual C++ runtime. Windows will ask for permission: click Yes.'
            $vc = Join-Path $Base 'vc_redist.x64.exe'
            Invoke-WebRequest -UseBasicParsing -OutFile $vc 'https://aka.ms/vc14/vc_redist.x64.exe'
            if ((Get-AuthenticodeSignature $vc).Status -ne 'Valid') { throw 'The Microsoft runtime download is not validly signed.' }
            $p = Start-Process $vc '/install /passive /norestart' -Verb RunAs -Wait -PassThru
            Remove-Item $vc
            if ($p.ExitCode -notin 0, 1638, 3010) { throw "The Microsoft runtime install failed (exit code $($p.ExitCode))." }
        }

        # 4. load everything once, which also fetches the image model (21 MB)
        Write-Host '[4/4] Checking that it all loads...'
        Push-Location $Repo
        try { Invoke-Checked 'The check' { & $Py check_setup.py } } finally { Pop-Location }
        Set-Content $Marker $want -Encoding ASCII
        Invoke-Checked 'Cleaning up' { & $uv cache clean --quiet }
        Write-Host 'Setup done.'
    }
    Add-DesktopShortcut
    if ($SetupOnly) { exit 0 }
    Set-Location $Repo
    & $Py run.py @RunArgs
    exit $LASTEXITCODE
} catch {
    Write-Host ''
    Write-Host "Problem: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host 'Check the internet connection and start focusfilter again; it picks up where it stopped.'
    exit 1
}
