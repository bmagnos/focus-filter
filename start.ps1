# Installs focusfilter on a plain Windows laptop, keeps it up to date, and runs it.
# Called by FocusFilter.exe and start.bat.
#
# There is one installed copy per user, in .focusfilter\app, and the desktop shortcut
# starts that one. Every start compares it with the newest version on GitHub and fetches
# the files that changed. Started from any other folder (a fresh or an old download), this
# script installs or updates that same copy and hands over to it. No connection: it starts
# what is there.
#
# Damage is repaired on the way: FocusFilter.exe replaces a cut-off copy of this script,
# this script replaces app files that are missing or don't have the right content, and if
# the program can't start, Python and the libraries are installed again.
#
# Needs nothing installed and no admin rights (except the one Microsoft installer
# noted below). Everything goes in %USERPROFILE%\.focusfilter: delete that
# folder to undo it. Kept out of the repo folder so paths stay short and OneDrive
# doesn't sync the libraries. (Not in AppData: Store-packaged terminals
# redirect writes there, which breaks the Python install.)
# From the first numbered release on, that release takes over: see Move-ToNewApp.
#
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
$NewApp = if ($env:FOCUSFILTER_INSTALL) { $env:FOCUSFILTER_INSTALL } else { Join-Path $env:LOCALAPPDATA 'Programs\FocusFilter' }
$User   = if ($env:FOCUSFILTER_USER) { $env:FOCUSFILTER_USER } else { Join-Path $Base 'user' }
$Move   = Join-Path $Base 'migrate'           # what is needed to clean up after moving to a release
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
    if ($Path -match '\.(pt|onnx|exe|ico|np[yz]|png|jpg)$') { return $false }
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
        try { $old = [IO.File]::ReadAllText($listFile) | ConvertFrom-Json } catch { }
        # damaged list: treat it as a new install, which checks every file
        if ($old -and -not ("$($old.version)" -match '^[0-9a-f]{40}$' -and $old.files -and
                            -not ($old.files | Where-Object { -not $_.path -or "$($_.sha)" -notmatch '^[0-9a-f]{40}$' }))) { $old = $null }
    }
    # left behind by an update that was cut off
    Get-ChildItem $Base -Directory -Filter 'update-*' -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '^update-(\d+)$' -and -not (Get-Process -Id $Matches[1] -ErrorAction SilentlyContinue) } |
        ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
    $refs = Get-Web "https://github.com/$Source/info/refs?service=git-upload-pack"
    if ($refs -notmatch "([0-9a-f]{40}) refs/heads/$([regex]::Escape($Branch))\n") { throw 'no version found on GitHub' }
    $new = $Matches[1]
    if ($old -and $old.version -eq $new) {
        $files = @($old.files)
        $bad = @($files | Where-Object { -not (Test-SameFile (Join-Path $App $_.path) $_.sha) })
        if (-not $bad) { Write-Host "focusfilter is up to date ($($new.Substring(0, 7)))."; return $false }
        Write-Host "Repairing $($bad.Count) missing or damaged files..."
    } else {
        if ($old) { Write-Host "Updating focusfilter: $($old.version.Substring(0, 7)) -> $($new.Substring(0, 7))..." }
        else { Write-Host "Installing focusfilter $($new.Substring(0, 7)) in $App..." }
        $tree = Get-Web "https://api.github.com/repos/$Source/git/trees/${new}?recursive=1" | ConvertFrom-Json
        if ($tree.truncated) { throw 'the file list from GitHub is incomplete' }
        $files = @($tree.tree | Where-Object { $_.type -eq 'blob' -and $_.path -notmatch $Skip })
    }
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
                if ($old -and -not ($was[$f.path] -and (Test-SameFile $to $was[$f.path]))) {   # edited, retrained or damaged
                    $keep = Join-Path $Base "replaced\$(Get-Date -Format yyyyMMdd-HHmmss)\$($f.path)"
                    New-Item -ItemType Directory -Force (Split-Path $keep) | Out-Null
                    Copy-Item -LiteralPath $to $keep
                    Write-Host "$($f.path) had been changed. That version was kept as $keep"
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

# Python and the libraries, if they aren't there yet or not the right ones.
# -Again: they are, but don't work, so get everything new.
function Install-Libraries([switch]$Again) {
    # hash of the text with LF line ends: a ZIP and a git clone differ only in those
    $text = [IO.File]::ReadAllText($Reqs).Replace("`r`n", "`n")
    $sha = [Security.Cryptography.SHA256]::Create()
    $want = "$PyVer " + [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($text))).Replace('-', '')
    $have = if (Test-Path $Marker) { (Get-Content $Marker -Raw).Trim() } else { '' }
    # an interrupted reinstall by an older version can leave the marker but not the libraries
    $gone = @('comtypes', 'cv2', 'mss', 'numpy', 'onnxruntime', 'PIL', 'psutil', 'pycaw', 'pynput', 'soundcard' | Where-Object { -not (Test-Path (Join-Path $Venv "Lib\site-packages\$_\__init__.py")) })
    if ($Again -or $have -ne $want -or $gone -or -not (Test-Path $Py)) {
        # updating: a running copy has the old libraries open, so stop it first
        if (Test-Path $Py) {
            try { & $Py (Join-Path $Repo 'replace_old.py') } catch { $global:LASTEXITCODE = 1 }   # Python itself is broken
            if ($LASTEXITCODE -eq 3) { throw 'An older focusfilter is still running. Close its window and try again.' }
        }
        $first = -not (Test-Path $Py)
        if (Test-Path $Marker) { Remove-Item $Marker }   # if this gets interrupted, it must start over
        if ($first) { Write-Host 'First-time setup: downloads Python and the libraries (a few hundred MB). Only happens once.' }
        elseif (-not $Again -and $have -and $have -ne $want) { Write-Host 'This version of focusfilter needs other libraries than the last one. Downloading them now: a few minutes, only this once.' }
        else { Write-Host 'Some libraries are missing or damaged. Downloading them again: a few minutes.' }
        New-Item -ItemType Directory -Force $Base | Out-Null
        if ($Again) { Remove-Downloads }

        if (-not (Test-Path (Join-Path $env:SystemRoot 'System32\mfplat.dll'))) {   # Windows "N" editions
            throw 'This Windows edition has no media features. Add them under Settings > Apps > Optional features > "Media Feature Pack", restart, and start focusfilter again.'
        }

        # 1. uv: one small program that fetches Python and the libraries
        $uvDir = Join-Path $Base "uv-$UvVer"
        $uv = Join-Path $uvDir 'uv.exe'
        if (Test-Path $uv) {   # cut off while unpacking, or damaged?
            $works = $false
            try { $works = "$(& $uv --version)" -match [regex]::Escape($UvVer) } catch { }
            if (-not $works) { Remove-Item $uvDir -Recurse -Force }
        }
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

        # onnxruntime needs Microsoft's C++ runtime, and a recent one: an old install lacks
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

        # 4. load everything once
        Write-Host '[4/4] Checking that it all loads...'
        Push-Location $Repo
        try { Invoke-Checked 'The check' { & $Py check_setup.py } } finally { Pop-Location }
        Set-Content $Marker $want -Encoding ASCII
        Invoke-Checked 'Cleaning up' { & $uv cache clean --quiet }
        Write-Host 'Setup done.'
    }
}

# Whatever a repair must not reuse
function Remove-Downloads {
    foreach ($d in 'python', 'cache', "uv-$UvVer") {
        $p = Join-Path $Base $d
        if (Test-Path $p) { Remove-Item $p -Recurse -Force }
    }
}

function Test-Setup {
    $ErrorActionPreference = 'Continue'   # messages on stderr are no reason to stop
    try { & $Py (Join-Path $Repo 'check_setup.py') *> $null; return $LASTEXITCODE -eq 0 } catch { return $false }
}

# Other copies of focusfilter on this PC: where the desktop shortcuts and our note point,
# and what lies in Downloads, Desktop and Documents. Never a git clone (someone works on
# it), the installed copy, or the folder this was just started from.
function Find-OldCopies {
    $dirs = New-Object Collections.ArrayList
    $note = Join-Path $Base 'shortcut.txt'
    if (Test-Path -LiteralPath $note) { [void]$dirs.Add((Split-Path ([IO.File]::ReadAllText($note).Trim()))) }
    $roots = @()
    if ($env:FOCUSFILTER_SEARCH) { $roots = @($env:FOCUSFILTER_SEARCH) }       # for tests
    elseif (-not $env:FOCUSFILTER_HOME) {
        $key = Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders' -ErrorAction SilentlyContinue
        $roots = @($key.'{374DE290-123F-4565-9164-39C4925E467B}', [Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('MyDocuments'))
    }
    foreach ($r in $roots) {
        if (-not $r -or -not (Test-Path -LiteralPath $r)) { continue }
        foreach ($l in @(Get-ChildItem -LiteralPath $r -Filter '*.lnk' -File -ErrorAction SilentlyContinue)) {
            $t = (New-Object -ComObject WScript.Shell).CreateShortcut($l.FullName).TargetPath
            if ($t -like '*\FocusFilter.exe') { [void]$dirs.Add((Split-Path $t)) }
        }
        foreach ($f in @(Get-ChildItem -LiteralPath $r -Filter 'FocusFilter.exe' -File -Recurse -Depth 3 -ErrorAction SilentlyContinue)) {
            [void]$dirs.Add($f.DirectoryName)
        }
    }
    $keep = @($App, $env:FOCUSFILTER_FROM | Where-Object { $_ } | ForEach-Object { $_.TrimEnd('\') })
    foreach ($d in @($dirs | Where-Object { $_ } | ForEach-Object { $_.TrimEnd('\') } | Sort-Object -Unique)) {
        $run = Join-Path $d 'run.py'
        if ($d -in $keep -or (Test-Path -LiteralPath (Join-Path $d '.git')) -or -not (Test-Path -LiteralPath $run) -or
            -not (Test-Path -LiteralPath (Join-Path $d 'start.ps1'))) { continue }
        if ([IO.File]::ReadAllText($run) -match 'The live blocker\.') { $d }
    }
}

# Put them in the Recycle Bin. Corrections saved there move to the installed copy. A folder
# with anything in it that isn't ours stays, but starts the installed copy from then on.
function Remove-OldCopies {
    try { $found = @(Find-OldCopies) } catch { return }
    if (-not $found) { return }
    $ours = @(([IO.File]::ReadAllText((Join-Path $App 'installed.json')) | ConvertFrom-Json).files | ForEach-Object { $_.path })
    foreach ($d in $found) {
        try {
            $all = @(Get-ChildItem -LiteralPath $d -Recurse -Force)
            $other = @($all | Where-Object { -not $_.PSIsContainer } | ForEach-Object { $_.FullName.Substring($d.Length + 1).Replace('\', '/') } |
                Where-Object { $_ -notin $ours -and $_ -notmatch '^(data|training|audio_cache|replay_cache)/|(^|/)__pycache__/|^broadcasts/tv_2008\.|^(region\.json|replay_cache\.npz|model_prev\.pt)$' })
            $links = @($all | Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint -and $_.PSIsContainer })
            $fixed = -not $d.StartsWith('\\') -and (New-Object IO.DriveInfo $d.Substring(0, 1)).DriveType -eq 'Fixed'   # others have no Recycle Bin
            if ($other -or $links -or -not $fixed) {
                $a = Join-Path $App 'start.ps1'; $b = Join-Path $d 'start.ps1'
                if ((Get-FileHash -LiteralPath $a).Hash -eq (Get-FileHash -LiteralPath $b).Hash) { continue }   # said so before
                Copy-Item -LiteralPath $a $b -Force
                $why = if ($other) { "it also contains $($other[0])" } else { 'it is on another kind of drive' }
                Write-Host "Left the old copy in $d ($why). It now starts the installed version."
                continue
            }
            & $Py (Join-Path $Repo 'replace_old.py') $d      # stop it if it runs from there
            if ($LASTEXITCODE -ne 0) { throw 'it is still running' }
            $data = Join-Path $d 'data'
            if (Test-Path -LiteralPath $data) {
                foreach ($f in @(Get-ChildItem -LiteralPath $data -Recurse -File -Force)) {
                    $to = Join-Path $App ('data' + $f.FullName.Substring($data.Length))
                    if (Test-Path -LiteralPath $to) {     # same day in both: keep both
                        if ((Get-FileHash -LiteralPath $to).Hash -eq (Get-FileHash -LiteralPath $f.FullName).Hash) { continue }
                        $to = Join-Path $App ("data\from_old_$(Get-Date -Format yyyyMMdd)" + $f.FullName.Substring($data.Length))
                    }
                    New-Item -ItemType Directory -Force (Split-Path $to) | Out-Null
                    Copy-Item -LiteralPath $f.FullName $to
                }
            }
            Add-Type -AssemblyName Microsoft.VisualBasic
            [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($d, 'OnlyErrorDialogs', 'SendToRecycleBin')
            Write-Host "Moved the old copy in $d to the Recycle Bin."
            $up = Split-Path $d                           # unzipping often makes a folder in a folder
            if ((Split-Path $up -Leaf) -like 'focus-filter*' -and -not (Get-ChildItem -LiteralPath $up -Force)) { Remove-Item -LiteralPath $up }
        } catch {
            Write-Host "Couldn't remove the old copy in $d ($($_.Exception.Message))."
        }
    }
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

# The start menu, and an entry under Settings > Apps, so it can be removed like any other
function Add-WindowsEntry {
    if ($env:FOCUSFILTER_HOME) { return }     # a test
    try {
        $exe = Join-Path $App 'FocusFilter.exe'
        $key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\FocusFilter'
        if (Test-Path $key) { return }
        $s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath('Programs')) 'FocusFilter.lnk'))
        $s.TargetPath = $exe
        $s.WorkingDirectory = $App
        $s.Description = 'Blocks commercials in live streams'
        $s.Save()
        New-Item -Path $key -Force | Out-Null
        $values = @{ DisplayName = 'FocusFilter'; DisplayIcon = $exe; Publisher = 'bmagnos'; InstallLocation = $App
                     UninstallString = "`"$exe`" --uninstall"; URLInfoAbout = "https://github.com/$Source" }
        foreach ($v in $values.Keys) { New-ItemProperty -Path $key -Name $v -Value $values[$v] -Force | Out-Null }
        foreach ($v in 'NoModify', 'NoRepair') { New-ItemProperty -Path $key -Name $v -Value 1 -PropertyType DWord -Force | Out-Null }
    } catch {
        Write-Host "Couldn't add it to the list of apps ($($_.Exception.Message)). Starting anyway."
    }
}

# Was this started by a FocusFilter.exe from before it had a window? The new one takes over.
function Test-OldLauncher {
    if ($env:FOCUSFILTER_UI -or -not $HandedOver) { return $false }
    $id = $PID
    try {
        foreach ($i in 1..3) {
            $id = (Get-CimInstance Win32_Process -Filter "ProcessId=$id").ParentProcessId
            if ((Get-Process -Id $id).Name -like 'FocusFilter*') { return $true }
        }
    } catch { }
    return $false
}

# ---- Moving to the numbered releases ----
# Releases are a normal Windows app with its own setup, in $NewApp, and the user's files in
# $User. When there is one, this installs it, copies the user's files, starts it and makes
# sure that it runs. Only then does the old installation go, after this window has closed.
# Whatever fails before that: the old installation is untouched and starts as always.

# The new app's processes that are running
function Get-NewProcess([string[]]$Name) {
    foreach ($p in @(Get-Process -Name $Name -ErrorAction SilentlyContinue)) {
        if ("$($p.Path)".StartsWith($NewApp.TrimEnd('\') + '\', 'OrdinalIgnoreCase')) { $p }
    }
}

# Lets the new app stop itself, so that the sound comes back. True if nothing of it is left.
function Stop-NewApp([string]$Exe, [string]$Arguments) {
    $p = Start-Process (Join-Path $NewApp $Exe) $Arguments -PassThru -WindowStyle Hidden -WorkingDirectory $Base
    [void]$p.Handle
    if (-not $p.WaitForExit(150000)) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue; return $false }
    $p.ExitCode -eq 0 -and -not @(Get-NewProcess 'FocusFilter', 'engine')
}

function Test-NewApp([string]$Version) {
    foreach ($f in 'FocusFilter.exe', 'engine\engine.exe', 'VERSION') {
        if (-not (Test-Path -LiteralPath (Join-Path $NewApp $f) -PathType Leaf)) { return $false }
    }
    [IO.File]::ReadAllText((Join-Path $NewApp 'VERSION')).Trim() -eq $Version
}

function Get-Hash([string]$Path) {
    $sha = [Security.Cryptography.SHA256]::Create()
    $s = [IO.File]::OpenRead($Path)
    try { [BitConverter]::ToString($sha.ComputeHash($s)).Replace('-', '') } finally { $s.Dispose(); $sha.Dispose() }
}

# Copies the user's files out of the old app and checks every copy. Files that were changed
# or added there go to .focusfilter\replaced. Returns what was copied; -Done is such a list
# from before, those files are not copied again.
function Copy-UserFiles($Done) {
    $was = @{}
    foreach ($d in @($Done)) { if ($d) { $was[$d.path] = $d } }
    $ours = @{}
    try {
        foreach ($f in ([IO.File]::ReadAllText((Join-Path $App 'installed.json')) | ConvertFrom-Json).files) { $ours[$f.path] = $f.sha }
    } catch { }   # damaged list: everything counts as the user's
    $day = Get-Date -Format yyyyMMdd
    foreach ($f in @(Get-ChildItem -LiteralPath $App -Recurse -File -Force)) {
        $rel = $f.FullName.Substring($App.TrimEnd('\').Length + 1)
        $path = $rel.Replace('\', '/')
        if ($path -match '(^|/)__pycache__/|^paintings/.*\.tmp$|^(replay_cache|audio_cache)/|^(installed\.json|replay_cache\.npz)$|\.old$') { continue }
        $mine = $path -match '^(data|paintings)/|^region\.json$'
        if (-not $mine -and $ours[$path] -and (Test-SameFile $f.FullName $ours[$path])) { continue }
        $hash = Get-Hash $f.FullName
        if ($was[$path] -and $was[$path].hash -eq $hash -and (Test-Path -LiteralPath $was[$path].to)) { $was[$path]; continue }
        $to = if ($mine) { Join-Path $User $rel } else { Join-Path $Base "replaced\$day-old-app\$rel" }
        if ($path -match '^data/' -and (Test-Path -LiteralPath $to) -and (Get-Hash $to) -ne $hash) {   # keep both
            $n = 1
            do {
                $to = Join-Path $User ("data\from_old_$day" + $(if ($n -gt 1) { "_$n" }) + $rel.Substring(4)); $n++
            } while ((Test-Path -LiteralPath $to) -and (Get-Hash $to) -ne $hash)
        }
        if (-not (Test-Path -LiteralPath $to) -or (-not $mine -and (Get-Hash $to) -ne $hash)) {
            New-Item -ItemType Directory -Force (Split-Path $to) | Out-Null
            Copy-Item -LiteralPath $f.FullName "$to.part" -Force
            if ((Get-Hash "$to.part") -ne $hash) { throw "$path could not be copied" }
            Move-Item -LiteralPath "$to.part" $to -Force
        }   # else: there already, and for paintings and the region the new app's own one counts
        @{ path = $path; hash = $hash; to = $to }
    }
}

# Where shortcuts to FocusFilter can be: desktop, start menu, taskbar
function Get-ShortcutFolders {
    if ($env:FOCUSFILTER_DESKTOP) { return @($env:FOCUSFILTER_DESKTOP, (Join-Path $env:FOCUSFILTER_DESKTOP 'Programs')) }   # a test
    @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'),
      (Join-Path $env:APPDATA 'Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar'))
}

# Starts the new app and watches that it and its engine stay up. -Open: it is open
# already, then a second start only shows its window and ends.
function Start-NewApp([switch]$Open) {
    $names = 'FOCUSFILTER_UI', 'FOCUSFILTER_UI_HWND', 'FOCUSFILTER_FROM', 'FOCUSFILTER_USER', 'PYTHONIOENCODING', 'PYTHONUNBUFFERED'
    $keep = @{}
    foreach ($n in $names) { $keep[$n] = [Environment]::GetEnvironmentVariable($n) }
    $how = @{ FilePath = (Join-Path $NewApp 'FocusFilter.exe'); WorkingDirectory = $NewApp; PassThru = $true }
    if ($RunArgs) { $how.ArgumentList = @($RunArgs | ForEach-Object { if ("$_" -match '\s') { "`"$_`"" } else { "$_" } }) }
    try {
        foreach ($n in $names) { [Environment]::SetEnvironmentVariable($n, $null) }
        if ($env:FOCUSFILTER_HOME -or $keep['FOCUSFILTER_USER']) { $env:FOCUSFILTER_USER = $User }
        $p = Start-Process @how
        [void]$p.Handle   # or it has no exit code later
    } finally {
        foreach ($n in $names) { [Environment]::SetEnvironmentVariable($n, $keep[$n]) }
    }
    $since = $null
    foreach ($i in 1..240) {   # the first start of a new program can be slow
        Start-Sleep -Milliseconds 500
        $engine = @(Get-NewProcess 'engine')
        if ($p.HasExited) {
            if ($Open -and $engine -and $p.ExitCode -eq 0) { return }
            throw "it stopped (exit code $($p.ExitCode))"
        }
        if ($engine -and -not $since) { $since = Get-Date }
        if ($since -and -not $engine) { throw 'its engine stopped' }
        if ($since -and ((Get-Date) - $since).TotalSeconds -ge 30) { return }
    }
    throw 'its engine did not start'
}

# True if the new app is running and this script is finished
function Move-ToNewApp {
    # a test must say where everything goes
    if ($env:FOCUSFILTER_HOME -and -not ($env:FOCUSFILTER_INSTALL -and $env:FOCUSFILTER_DESKTOP -and $env:FOCUSFILTER_RELEASES)) { return $false }
    try {
        $from = if ($env:FOCUSFILTER_RELEASES) { $env:FOCUSFILTER_RELEASES.TrimEnd('/') } else { "https://api.github.com/repos/$Source" }
        if ($env:FOCUSFILTER_RELEASES -and $from -notmatch '^http://(127\.0\.0\.1|localhost)(:\d+)?$') { return $false }
        $r = Get-Web "$from/releases/latest" | ConvertFrom-Json
        if ($r.draft -or $r.prerelease -or "$($r.tag_name)" -notmatch '^v(\d+\.\d+\.\d+)$') { return $false }
        $version = $Matches[1]
    } catch { return $false }   # no release yet, or no connection
    $failed = Join-Path $Base 'migrate-failed.txt'
    if ((Test-Path -LiteralPath $failed) -and (Get-Item -LiteralPath $failed).LastWriteTime -gt (Get-Date).AddDays(-1) -and
        "$(Get-Content -LiteralPath $failed -TotalCount 1)" -eq $version) { return $false }   # not a long download at every start

    $lock = New-Object Threading.Mutex($false, 'Local\FocusFilterMigrate')
    $mine = $false
    $links = @{}
    $setup = $null
    $running = $true
    try {
        try { $mine = $lock.WaitOne(0) } catch [Threading.AbandonedMutexException] { $mine = $true }
        if (-not $mine) { return $false }
        foreach ($d in 'app', 'env', 'python', 'cache') {   # these go: nothing to keep may be in there
            $d = (Join-Path $Base $d) + '\'
            if ("$User\".StartsWith($d, 'OrdinalIgnoreCase') -or "$NewApp\".StartsWith($d, 'OrdinalIgnoreCase')) { throw 'the folders overlap' }
        }
        $running = [bool]@(Get-NewProcess 'FocusFilter', 'engine')
        $note = Join-Path $Base 'migrated.txt'
        $before = if (Test-Path -LiteralPath $note) { [IO.File]::ReadAllText($note).Trim() } else { '' }
        $there = $before -and (Test-Path -LiteralPath (Join-Path $NewApp 'VERSION')) -and
            (Test-NewApp ([IO.File]::ReadAllText((Join-Path $NewApp 'VERSION')).Trim()))
        # moved before, and an old download was opened again: the new app updates itself
        if (-not $there) {
            if ($running) {   # installed by hand, and open
                Write-Host 'Closing the open FocusFilter...'
                if (-not (Stop-NewApp 'FocusFilter.exe' '--quit')) { throw 'the new version is running and could not be closed' }
                $running = $false
            }
            Write-Host "Updating focusfilter to version $version..."
            Add-Type -Path (Join-Path $App 'launcher\Updater.cs') -ReferencedAssemblies 'System.Web.Extensions'
            $setup = [Updater]::Download('0.0.0', $null)
            $version = $setup.Version
            foreach ($d in Get-ShortcutFolders) {   # as they are, in case it doesn't work out
                $l = Join-Path $d 'FocusFilter.lnk'
                $links[$l] = if (Test-Path -LiteralPath $l) { [IO.File]::ReadAllBytes($l) } else { $null }
            }
            Write-Host 'Installing it...'
            $a = '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS=no'   # no /RELAUNCH: the files come first
            if ($env:FOCUSFILTER_INSTALL) { $a += " /DIR=`"$NewApp`"" }
            $p = Start-Process $setup.File $a -PassThru -WorkingDirectory $Base
            [void]$p.Handle
            if (-not $p.WaitForExit(900000)) {
                & (Join-Path $env:SystemRoot 'System32\taskkill.exe') /T /F /PID $p.Id | Out-Null
                throw 'the setup did not finish'
            }
            if ($p.ExitCode -ne 0) { throw "the setup failed (exit code $($p.ExitCode))" }
            if (-not (Test-NewApp $version)) { throw 'the setup left it incomplete' }
        }
        if (Test-Path $Py) {   # nothing may write to the old files any more
            & $Py (Join-Path $App 'replace_old.py') $App | ForEach-Object { Write-Host $_ }
            if ($LASTEXITCODE -ne 0) { throw 'the old version is still running' }
        }
        Write-Host 'Copying your corrections and paintings...'
        $files = @(Copy-UserFiles)
        Write-Host 'Starting the new version...'
        Start-NewApp -Open:$running
    } catch {
        $why = $_.Exception.GetBaseException().Message
        try {
            if (-not $running) {
                if (@(Get-NewProcess 'engine')) { [void](Stop-NewApp 'engine\engine.exe' '--stop-others') }
                foreach ($p in @(Get-NewProcess 'FocusFilter', 'engine')) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
            }
            foreach ($l in $links.Keys) {
                if ($links[$l]) { [IO.File]::WriteAllBytes($l, $links[$l]) }
                elseif (Test-Path -LiteralPath $l) { Remove-Item -LiteralPath $l -Force }
            }
            [IO.File]::WriteAllText($failed, "$version`r`n$why")
        } catch { }
        Write-Host "Couldn't move to the new version ($why). Starting the version that's here."
        return $false
    } finally {
        if ($setup) { $setup.Dispose() }
        if ($mine) { $lock.ReleaseMutex() }
        $lock.Dispose()
    }
    # The old files are in use until this window has closed, so another process removes them
    try {
        New-Item -ItemType Directory -Force $Move | Out-Null
        $script = Join-Path $Move 'start.ps1'
        Copy-Item -LiteralPath (Join-Path $App 'start.ps1') $script -Force
        $state = @{ version = $version; wait = @($PID, $env:FOCUSFILTER_UI | Where-Object { $_ }); files = $files }
        [IO.File]::WriteAllText((Join-Path $Move 'state.json'), ($state | ConvertTo-Json -Depth 4))
        Start-Process (Join-Path $PSHOME 'powershell.exe') "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$script`" --finish" -WindowStyle Hidden -WorkingDirectory $Base
    } catch { Write-Host "Couldn't remove the old version ($($_.Exception.Message))." }
    return $true
}

# Links to other folders are removed, never followed
function Remove-Tree([string]$Path) {
    $d = New-Object IO.DirectoryInfo $Path
    if (-not $d.Exists) { return }
    if (-not ($d.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        foreach ($x in $d.GetDirectories()) { Remove-Tree $x.FullName }
        foreach ($f in $d.GetFiles()) { $f.Attributes = 'Normal'; $f.Delete() }
    }
    $d.Attributes = 'Directory'
    [IO.Directory]::Delete($Path)
}

# start.ps1 --finish, from .focusfilter\migrate: removes the old installation. It can be
# started again if it was cut off.
function Complete-Migration {
    $state = [IO.File]::ReadAllText((Join-Path $Move 'state.json')) | ConvertFrom-Json
    foreach ($id in @($state.wait)) { try { [void](Get-Process -Id $id -ErrorAction Stop).WaitForExit(60000) } catch { } }
    $gone = Join-Path $Base 'removed'
    $until = (Get-Date).AddMinutes(30)
    $lock = New-Object Threading.Mutex($false, 'Local\FocusFilterUpdate')   # not during an update of the old one
    while ($true) {
        $mine = $false
        $moved = New-Object Collections.ArrayList
        try {
            try { $mine = $lock.WaitOne(10000) } catch [Threading.AbandonedMutexException] { $mine = $true }
            if (-not $mine) { throw 'busy' }
            if (-not (Test-Path -LiteralPath (Join-Path $NewApp 'engine\engine.exe')) -or
                -not (Test-Path -LiteralPath (Join-Path $NewApp 'FocusFilter.exe'))) { return }   # removed again: keep the old one
            # anything that was added since is copied too
            if (Test-Path -LiteralPath $App) { $state.files = @(Copy-UserFiles $state.files) }
            foreach ($d in Get-ShortcutFolders) {
                foreach ($l in @(Get-ChildItem -LiteralPath $d -Filter '*.lnk' -File -ErrorAction SilentlyContinue)) {
                    $s = (New-Object -ComObject WScript.Shell).CreateShortcut($l.FullName)
                    if ($s.TargetPath -ne (Join-Path $App 'FocusFilter.exe')) { continue }
                    $s.TargetPath = Join-Path $NewApp 'FocusFilter.exe'
                    $s.WorkingDirectory = $NewApp
                    $s.IconLocation = "$($s.TargetPath),0"
                    $s.Save()
                }
            }
            # Renaming fails if anything in a folder is in use, so it is all of them or none
            New-Item -ItemType Directory -Force $gone | Out-Null
            $dirs = @('app', 'env', 'python', 'cache') + @(Get-ChildItem -LiteralPath $Base -Directory -Filter 'uv-*' | ForEach-Object { $_.Name })
            foreach ($d in $dirs) {
                $a = Join-Path $Base $d; $b = Join-Path $gone "$d-$([Guid]::NewGuid().ToString('N'))"
                if (-not (Test-Path -LiteralPath $a)) { continue }
                [IO.Directory]::Move($a, $b)
                [void]$moved.Add(@($a, $b))
            }
            break
        } catch {
            foreach ($m in $moved) { try { [IO.Directory]::Move($m[1], $m[0]) } catch { } }
            if ((Get-Date) -gt $until) { return }
        } finally {
            if ($mine) { $lock.ReleaseMutex() }
        }
        Start-Sleep -Seconds 5
    }
    [IO.File]::WriteAllText((Join-Path $Base 'migrated.txt'), $state.version)
    foreach ($f in 'shortcut.txt', 'migrate-failed.txt') { Remove-Item (Join-Path $Base $f) -Force -ErrorAction SilentlyContinue }
    if (-not $env:FOCUSFILTER_HOME) {     # not in a test
        $key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\FocusFilter'
        if ((Get-ItemProperty $key -ErrorAction SilentlyContinue).InstallLocation -eq $App) { Remove-Item $key -Recurse -Force -ErrorAction SilentlyContinue }
    }
    foreach ($i in 1..10) {
        try { Remove-Tree $gone; break } catch { if ($i -eq 10) { throw }; Start-Sleep -Seconds 5 }
    }
    Remove-Tree $Move   # last: as long as it is there, this can be started again
}

try {
    if ($args -contains '--finish') { Complete-Migration; exit 0 }
    if ([Environment]::OSVersion.Version.Build -lt 19041) {
        throw 'focusfilter needs Windows 10 version 2004 or newer.'
    }
    if (-not $Here -and -not $HandedOver) {
        $inApp = $Repo.TrimEnd('\') -eq $App.TrimEnd('\')
        $changed = $false
        # two starts at once: the second waits for the first one's update
        $lock = New-Object Threading.Mutex($false, 'Local\FocusFilterUpdate')
        $mine = $false
        try {
            try { $mine = $lock.WaitOne(120000) } catch [Threading.AbandonedMutexException] { $mine = $true }
            if (-not $mine) { throw 'another update is still running' }
            $changed = Update-App
        } catch {
            Write-Host "Couldn't check for updates ($($_.Exception.Message)). Starting the version that's here."
        } finally {
            if ($mine) { $lock.ReleaseMutex() }
            $lock.Dispose()
        }
        # go on with the installed copy's own, possibly newer, script
        $next = Join-Path $App 'start.ps1'
        if ((Test-Path -LiteralPath (Join-Path $App 'installed.json')) -and ($changed -or -not $inApp)) {
            $flag = if ($inApp) { '--updated' } else { '--installed' }
            $env:FOCUSFILTER_FROM = $Repo
            & (Join-Path $PSHOME 'powershell.exe') -NoProfile -ExecutionPolicy Bypass -File $next $flag @PassArgs
            exit $LASTEXITCODE
        }
    }
    # before the libraries: a release brings its own
    if (-not $Here -and -not $SetupOnly -and $RunArgs -notcontains '--help' -and
        $Repo.TrimEnd('\') -eq $App.TrimEnd('\') -and (Move-ToNewApp)) { exit 0 }
    Install-Libraries
    if (-not $Here -and -not $SetupOnly -and $Repo.TrimEnd('\') -eq $App.TrimEnd('\')) { Remove-OldCopies }   # before the note is changed
    if (-not $Here) { Add-DesktopShortcut }
    if (-not $Here -and $Repo.TrimEnd('\') -eq $App.TrimEnd('\')) { Add-WindowsEntry }
    if ($SetupOnly) { exit 0 }
    if ($RunArgs -notcontains '--help' -and (Test-OldLauncher)) {
        Start-Process (Join-Path $App 'FocusFilter.exe')
        exit 0
    }
    Set-Location $Repo
    $code = 1
    try { & $Py run.py @RunArgs; $code = $LASTEXITCODE } catch { Write-Host $_.Exception.Message }
    if ($code -eq 1 -and -not (Test-Setup)) {
        Write-Host 'The installation is damaged. Installing Python and the libraries again...'
        [void](Get-Web "https://github.com/$Source/info/refs?service=git-upload-pack")   # no connection: keep what is there
        Install-Libraries -Again
        & $Py run.py @RunArgs
        $code = $LASTEXITCODE
    }
    exit $code
} catch {
    Write-Host ''
    Write-Host "Problem: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host 'Check the internet connection and start focusfilter again; it picks up where it stopped.'
    exit 1
}
# end of start.ps1
