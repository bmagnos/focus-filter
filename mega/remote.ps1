# Runs the big training on a rented Linux GPU machine, from this laptop.
#   .\mega\remote.ps1 pack                                 build the upload (no machine needed)
#   .\mega\remote.ps1 send   -To user@host [-Port 22] [-Key path\to\key]
#   .\mega\remote.ps1 start  -To user@host [-Name run1] [-Preset mega]
#   .\mega\remote.ps1 status -To user@host [-Name run1]
#   .\mega\remote.ps1 fetch  -To user@host [-Name run1]
#   .\mega\remote.ps1 stop   -To user@host
# The run keeps going when the laptop is off. "start" again after a crash resumes it.
param(
    [Parameter(Mandatory, Position = 0)][ValidateSet('pack', 'send', 'start', 'status', 'fetch', 'stop')][string]$Do,
    [ValidatePattern('^[\w.-]+@[\w.:-]+$')][string]$To,
    [int]$Port = 22,
    [string]$Key,
    [ValidatePattern('^[A-Za-z0-9_-]+$')][string]$Name = 'run1',
    [ValidateSet('smoke', 'standard', 'mega')][string]$Preset = 'mega'
)
$ErrorActionPreference = 'Stop'
$Repo = Split-Path $PSScriptRoot
$Tar = Join-Path $Repo 'focusfilter-mega.tar'
$Dir = 'focusfilter-mega'      # in the remote home folder
if ($Do -ne 'pack' -and -not $To) { throw 'Say which machine: -To user@host' }
$opt = @('-o', 'ServerAliveInterval=30')
if ($Key) { $opt += @('-i', $Key) }

function Invoke-Remote([string]$Cmd) {
    & ssh @opt -p $Port $To $Cmd
    if ($LASTEXITCODE -ne 0) { throw "That failed on the remote machine (exit code $LASTEXITCODE)." }
}
function New-Pack {
    Push-Location $Repo
    try {
        if (-not (Test-Path data_mega)) { throw 'No data_mega folder. Run mega/extract.py first (see mega/README.md).' }
        if (Get-ChildItem data_mega -Filter *.partial) { throw 'Frame extraction is unfinished. Run mega/extract.py again.' }
        # training code and frames only: no videos, sound, models or git history
        & "$env:SystemRoot\System32\tar.exe" -cf $Tar --exclude 'emb_cache*' --exclude 'audio_*' --exclude 'data/videos' --exclude '__pycache__' --exclude 'mega/runs' common.py train.py mega data data_mega
        if ($LASTEXITCODE -ne 0) { throw 'Packing failed.' }
        "Packed {0:N0} MB: {1}" -f ((Get-Item $Tar).Length / 1MB), $Tar
    } finally { Pop-Location }
}

switch ($Do) {
    'pack' { New-Pack }
    'send' {
        # the first machine we rented had a 16 GB disk: find out before uploading
        Invoke-Remote "mkdir -p $Dir && cd $Dir && n=`$(df -BG --output=avail . | tail -1 | tr -dc 0-9) && echo Disk free: `$n GB && if [ `$n -lt 30 ]; then echo Too small: rent again with a container disk of 60 GB; exit 1; fi"
        New-Pack
        & scp @opt -P $Port $Tar "${To}:$Dir/pack.tar"
        if ($LASTEXITCODE -ne 0) { throw 'Upload failed.' }
        Invoke-Remote "cd $Dir && rm -rf data data_mega && tar -xf pack.tar && rm pack.tar && ls"
        Invoke-Remote "du -sh $Dir | cut -f1"
        "Sent. Next: .\mega\remote.ps1 start -To $To"
    }
    'start' {
        Invoke-Remote "cd $Dir && mkdir -p mega/runs && (setsid nohup bash mega/go.sh $Name $Preset > mega/runs/go.log 2>&1 < /dev/null &) ; sleep 5; cat mega/runs/go.log"
        "Started. It carries on by itself. Check with: .\mega\remote.ps1 status -To $To -Name $Name"
    }
    'status' { Invoke-Remote "cd $Dir && tail -n 12 mega/runs/go.log; echo; nvidia-smi --query-gpu=index,utilization.gpu,memory.used --format=csv,noheader" }
    'fetch' {
        $out = Join-Path $Repo "mega\runs\$Name"
        New-Item -ItemType Directory -Force $out | Out-Null
        foreach ($f in 'progress.txt', 'report.md', 'candidate.pt') {
            & scp @opt -P $Port "${To}:$Dir/mega/runs/$Name/$f" $out
            if ($LASTEXITCODE -ne 0) { Write-Warning "$f isn't there yet." }
        }
        "Results are in $out"
    }
    'stop' { Invoke-Remote "pkill -f '[m]ega/go.sh'; pkill -f '[m]ega/sweep.py'; echo stopped" }
}
