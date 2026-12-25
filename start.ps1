# Installs focusfilter on a plain Windows laptop, keeps it up to date, and runs it.
# Called by FocusFilter.exe and start.bat.
#
# There is one installed copy per user, in .focusfilter\app, and the desktop shortcut
# starts that one. Every start compares it with the newest version on GitHub and fetches
# the files that changed. Started from any other folder (a fresh or an old download), this
# script installs or updates that same copy and hands over to it. No connection: it starts
# what is there.
#
# Needs nothing installed and no admin rights (except the one Microsoft installer
# noted below). Everything goes in %USERPROFILE%\.focusfilter: delete that
# folder to undo it. Kept out of the repo folder so paths stay short and OneDrive
# doesn't sync a gigabyte of libraries. (Not in AppData: Store-packaged terminals
# redirect writes there, which breaks the Python install.)
#   start.bat                 set up if needed, then run
#   start.bat --setup-only    set up and check, don't run
#   start.bat --here          run this folder as it is: no update, no shortcut (for development)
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
$App    = Join-Path $Base 'app'               # the installed copy
$Source = 'bmagnos/focus-filter'
$Branch = if ($env:FOCUSFILTER_BRANCH) { $env:FOCUSFILTER_BRANCH } else { 'main' }
$Skip   = '^training/'                        # 40 MB that is only needed for retraining
# --installed and --updated are internal: this script handing over to the installed copy
$RunArgs   = @($args | Where-Object { $_ -notin '--setup-only', '--here', '--installed', '--updated' })
$PassArgs  = @($args | Where-Object { $_ -notin '--here', '--installed', '--updated' })
$SetupOnly = $args -contains '--setup-only'
$Here      = $args -contains '--here'
$Installed = $args -contains '--installed'
$HandedOver = $Installed -or ($args -contains '--updated')

function Invoke-Checked([string]$What, [scriptblock]$Do) {
    & $Do
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE)." }
}

function Get-Web([string]$Url, [string]$OutFile) {
    if ($OutFile) { Invoke-WebRequest -UseBasicParsing -TimeoutSec 60 -Uri $Url -OutFile $OutFile; return }
    $c = (Invoke-WebRequest -UseBasicParsing -TimeoutSec 8 -Uri $Url).Content
    if ($c -is [byte[]]) { [Text.Encoding]::UTF8.GetString($c) } else { $c }
}

# The id git gives a file's content, which is what GitHub lists
function Get-BlobId([byte[]]$Bytes) {
    $sha1 = [Security.Cryptography.SHA1]::Create()
    $head = [Text.Encoding]::ASCII.GetBytes("blob $($Bytes.Length)`0")
    [void]$sha1.TransformBlock($head, 0, $head.Length, $null, 0)
    [void]$sha1.TransformFinalBlock($Bytes, 0, $Bytes.Length)
    [BitConverter]::ToString($sha1.Hash).Replace('-', '').ToLower()
}

# Is this file the given version? Windows line ends don't count as a difference.
function Test-SameFile([string]$Path, [string]$Id) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
    $b = [IO.File]::ReadAllBytes($Path)
    if ((Get-BlobId $b) -eq $Id) { return $true }
    if ($Path -match '\.(pt|exe|ico|np[yz]|png|jpg)$') { return $false }
    $latin = [Text.Encoding]::GetEncoding(28591)   # keeps every byte as it is
    (Get-BlobId $latin.GetBytes($latin.GetString($b).Replace("`r`n", "`n"))) -eq $Id
}

# Bring the installed copy up to the newest version. Everything is fetched and checked
# before the first file is replaced, and a failed replacement is undone.
# installed.json lists what was installed, so only our own files are ever removed.
function Update-App {
    $listFile = Join-Path $App 'installed.json'
    Remove-Item (Join-Path $App 'FocusFilter.exe.old') -Force -ErrorAction SilentlyContinue   # from the last update
    $old = $null
    if (Test-Path -LiteralPath $listFile) {
        try { $old = [IO.File]::ReadAllText($listFile) | ConvertFrom-Json } catch { }   # damaged: check every file
    }
    $refs = Get-Web "https://github.com/$Source/info/refs?service=git-upload-pack"
    if ($refs -notmatch "([0-9a-f]{40}) refs/heads/$([regex]::Escape($Branch))\n") { throw 'no version found on GitHub' }
    $new = $Matches[1]
    if ($old -and $old.version -eq $new) {
        $lost = @($old.files | Where-Object { -not (Test-Path -LiteralPath (Join-Path $App $_.path)) })
        if (-not $lost) { Write-Host "focusfilter is up to date ($($new.Substring(0, 7)))."; return $false }
    }
    if ($old) { Write-Host "Updating focusfilter: $($old.version.Substring(0, 7)) -> $($new.Substring(0, 7))..." }
    else { Write-Host "Installing focusfilter $($new.Substring(0, 7)) in $App..." }

    $tree = Get-Web "https://api.github.com/repos/$Source/git/trees/${new}?recursive=1" | ConvertFrom-Json
    if ($tree.truncated) { throw 'the file list from GitHub is incomplete' }
    $files = @($tree.tree | Where-Object { $_.type -eq 'blob' -and $_.path -notmatch $Skip })
    if (-not ($files | Where-Object { $_.path -eq 'run.py' })) { throw 'the file list from GitHub is incomplete' }
    if ($files | Where-Object { $_.path -match '(^|/)\.\.(/|$)|^/|[:\\]' }) { throw 'odd file name in the update' }

    $stage = Join-Path $Base "update-$PID"
    $done = New-Object Collections.ArrayList
    try {
        # 1. fetch what changed, or take it from the folder this was started from
        $todo = @($files | Where-Object { -not (Test-SameFile (Join-Path $App $_.path) $_.sha) })
        foreach ($f in $todo) {
            $tmp = Join-Path $stage $f.path
            New-Item -ItemType Directory -Force (Split-Path $tmp) | Out-Null
            $local = Join-Path $Repo $f.path
            if (Test-SameFile $local $f.sha) {
                [IO.File]::WriteAllBytes($tmp, [IO.File]::ReadAllBytes($local))
            } else {
                $url = (($f.path -split '/') | ForEach-Object { [Uri]::EscapeDataString($_) }) -join '/'
                Get-Web "https://raw.githubusercontent.com/$Source/$new/$url" $tmp
                if (-not (Test-SameFile $tmp $f.sha)) { throw "$($f.path) arrived damaged" }
            }
            if ($f.path -match '\.(bat|ps1)$') {   # these want Windows line ends
                $latin = [Text.Encoding]::GetEncoding(28591)
                $t = $latin.GetString([IO.File]::ReadAllBytes($tmp)).Replace("`r`n", "`n").Replace("`n", "`r`n")
                [IO.File]::WriteAllBytes($tmp, $latin.GetBytes($t))
            }
        }
        # 2. swap. A running exe can't be overwritten, but it can be renamed.
        $was = @{}
        if ($old) { foreach ($f in $old.files) { $was[$f.path] = $f.sha } }
        foreach ($f in $todo) {
            $to = Join-Path $App $f.path
            New-Item -ItemType Directory -Force (Split-Path $to) | Out-Null
            $had = Test-Path -LiteralPath $to
            if ($had) {
                if ($old -and -not ($was[$f.path] -and (Test-SameFile $to $was[$f.path]))) {   # edited or retrained here
                    $keep = Join-Path $Base "replaced\$(Get-Date -Format yyyyMMdd-HHmmss)\$($f.path)"
                    New-Item -ItemType Directory -Force (Split-Path $keep) | Out-Null
                    Copy-Item -LiteralPath $to $keep
                    Write-Host "Your own version of $($f.path) was kept as $keep"
                }
                Remove-Item -LiteralPath "$to.old" -Force -ErrorAction SilentlyContinue
                Move-Item -LiteralPath $to "$to.old" -Force
            }
            [void]$done.Add(@($to, $had))
            Move-Item -LiteralPath (Join-Path $stage $f.path) $to
        }
    } catch {
        for ($i = $done.Count - 1; $i -ge 0; $i--) {
            Remove-Item -LiteralPath $done[$i][0] -Force -ErrorAction SilentlyContinue
            if ($done[$i][1]) { Move-Item -LiteralPath "$($done[$i][0]).old" $done[$i][0] -Force -ErrorAction SilentlyContinue }
        }
        throw
    } finally {
        Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
    }
    foreach ($d in $done) { Remove-Item -LiteralPath "$($d[0]).old" -Force -ErrorAction SilentlyContinue }
    # 3. drop files that are no longer part of it, unless they were edited here
    $now = @($files | ForEach-Object { $_.path })
    foreach ($f in @($old.files | Where-Object { $_ -and $_.path -notin $now })) {
        $p = Join-Path $App $f.path
        if (Test-SameFile $p $f.sha) { Remove-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue }
    }
    $list = @{ version = $new; files = @($files | ForEach-Object { @{ path = $_.path; sha = $_.sha } }) }
    [IO.File]::WriteAllText($listFile, ($list | ConvertTo-Json -Depth 4))
    Write-Host "focusfilter is now up to date ($($new.Substring(0, 7)), $($todo.Count) files changed)."
    return $true
}

# Made (or pointed to the installed copy) whenever the installer runs. Starting from the
# shortcut itself doesn't bring back one the user deleted. Never a reason not to start.
function Add-DesktopShortcut {
    try {
        $exe = Join-Path $Repo 'FocusFilter.exe'
        $note = Join-Path $Base 'shortcut.txt'
        if (-not (Test-Path -LiteralPath $exe)) { return }
        if (-not $Installed -and (Test-Path -LiteralPath $note) -and ([IO.File]::ReadAllText($note) -eq $exe)) { return }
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
    if (-not $Here -and -not $HandedOver) {
        $inApp = $Repo.TrimEnd('\') -eq $App.TrimEnd('\')
        $changed = $false
        try {
            $changed = Update-App
        } catch {
            Write-Host "Couldn't check for updates ($($_.Exception.Message)). Starting the version that's here."
        }
        # go on with the installed copy's own, possibly newer, script
        $next = Join-Path $App 'start.ps1'
        if ((Test-Path -LiteralPath (Join-Path $App 'installed.json')) -and ($changed -or -not $inApp)) {
            $flag = if ($inApp) { '--updated' } else { '--installed' }
            & (Join-Path $PSHOME 'powershell.exe') -NoProfile -ExecutionPolicy Bypass -File $next $flag @PassArgs
            exit $LASTEXITCODE
        }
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
    if (-not $Here) { Add-DesktopShortcut }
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
