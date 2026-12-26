# Prepares a release on this PC: checks the repo, builds the setup and its checksum, and
# prints the commands that publish it. It never publishes anything itself.
# See docs\RELEASING.md.
#
#   powershell -ExecutionPolicy Bypass -File tools\release.ps1
#
# More patterns that must never go out (names, addresses) can be put in the file
# private-patterns.txt in the .git folder, one regular expression per line. That file is
# never part of the repo.
$ErrorActionPreference = 'Stop'
$Root = Split-Path $PSScriptRoot
$Setup = Join-Path $Root 'dist\FocusFilter-Setup.exe'

function Invoke-Git {
    $ErrorActionPreference = 'Continue'   # messages on stderr are no reason to stop
    if ($args[0] -eq 'ls-remote') { $out = & git -C $env:SystemRoot @args }   # fails in a folder with a long path
    else { $out = & git -C $Root @args }
    if ($LASTEXITCODE -ne 0) { throw "git $($args[0]) failed." }
    $out
}

try {
    # 1. the repo
    if (Invoke-Git status --porcelain) { throw 'There are changes that are not committed.' }
    $version = [IO.File]::ReadAllText((Join-Path $Root 'VERSION')).Trim()
    if ($version -notmatch '^\d+\.\d+\.\d+$') { throw "VERSION must look like 1.2.3, not '$version'." }
    $tag = "v$version"
    $url = Invoke-Git remote get-url origin
    $tags = @(Invoke-Git tag --list) + @(Invoke-Git ls-remote --tags $url | ForEach-Object { $_ -replace '^.*refs/tags/', '' -replace '\^\{\}$', '' })
    foreach ($t in $tags) {
        if ($t -match '^v(\d+\.\d+\.\d+)$' -and [version]$Matches[1] -ge [version]$version) {
            throw "VERSION is $version, but $t exists already. Raise the number in VERSION and commit it."
        }
    }

    # 2. nothing personal in the files, or in the commits that are not on GitHub yet
    $patterns = @('[A-Za-z]:[\\/]+Users[\\/]+(?!you[\\/])[A-Za-z0-9]', '/(c|home)/(Users/)?[a-z0-9]+/(AppData|Desktop|Documents|Downloads)',
                  '[A-Za-z0-9._%+-]+@(gmail|googlemail|outlook|hotmail|live|yahoo|icloud|proton|protonmail|gmx|aol)\.[a-z]+',
                  'gh[opsu]_[A-Za-z0-9]{30}', 'github_pat_[A-Za-z0-9_]{30}', 'BEGIN [A-Z ]*PRIVATE KEY')
    $own = Join-Path (Invoke-Git rev-parse --absolute-git-dir) 'private-patterns.txt'
    if (Test-Path -LiteralPath $own) { $patterns += @(Get-Content -LiteralPath $own | Where-Object { $_.Trim() }) }
    $any = $patterns -join '|'
    $bad = New-Object Collections.ArrayList
    foreach ($f in @(Invoke-Git -c core.quotepath=off ls-files)) {
        $bytes = [IO.File]::ReadAllBytes((Join-Path $Root $f))
        # programs can also hold text with two bytes per letter
        $text = [Text.Encoding]::GetEncoding(28591).GetString($bytes)
        if ($f -match $any -or $text -match $any -or ($f -match '\.(exe|dll)$' -and $text.Replace("`0", '') -match $any)) { [void]$bad.Add($f) }
    }
    $new = if (Invoke-Git branch --remotes --list origin/main) { 'origin/main..HEAD' } else { 'HEAD' }
    foreach ($c in @(Invoke-Git log '--format=%H' $new)) {
        $text = (Invoke-Git show --format=%B%an%n%cn --text $c) -join "`n"
        if ($text -match $any) { [void]$bad.Add("commit $c") }
        foreach ($m in @(Invoke-Git show --no-patch '--format=%ae%n%ce' $c | Sort-Object -Unique)) {
            if ($m -notmatch '@users\.noreply\.github\.com$|^noreply@github\.com$') { [void]$bad.Add("commit $c (address of the author)") }
        }
    }
    if ($bad.Count) { throw "Personal data may go out with:`n  $($bad -join "`n  ")" }

    # 3. build
    Remove-Item -LiteralPath $Setup, "$Setup.sha256" -Force -ErrorAction SilentlyContinue
    & (Join-Path $PSHOME 'powershell.exe') -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root 'packaging\build.ps1') | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'The build failed.' }
    if (-not (Test-Path -LiteralPath $Setup)) { throw 'The build made no dist\FocusFilter-Setup.exe.' }
    if (Invoke-Git status --porcelain) { throw 'The build changed files in the repo. Commit or undo that first.' }
    $hash = (Get-FileHash -LiteralPath $Setup -Algorithm SHA256).Hash.ToLower()
    [IO.File]::WriteAllText("$Setup.sha256", "$hash  FocusFilter-Setup.exe`n")

    $commit = Invoke-Git rev-parse HEAD
    @"

FocusFilter $version is ready: $([Math]::Round((Get-Item -LiteralPath $Setup).Length / 1MB, 1)) MB, SHA-256 $hash

Nothing has been published. Install dist\FocusFilter-Setup.exe and try it first. Then:

  git push origin ${commit}:main
  git tag $tag $commit
  git push origin $tag
  gh release create $tag dist/FocusFilter-Setup.exe dist/FocusFilter-Setup.exe.sha256 --repo bmagnos/focus-filter --verify-tag --draft --title "FocusFilter $version" --notes "What is new"
  gh release view $tag --repo bmagnos/focus-filter      (both files there?)
  gh release edit $tag --repo bmagnos/focus-filter --draft=false --latest

The last command is the one that goes live: from then on everyone gets this version.
"@
} catch {
    Write-Host "Not ready: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
