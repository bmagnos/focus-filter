# Making the setup

    powershell -ExecutionPolicy Bypass -File packaging\build.ps1

makes `dist\FocusFilter-Setup.exe` from the source code, with the version number in `VERSION`.
It needs 64-bit Python 3.13 and, the first time, the internet. It downloads pinned Python
packages, Inno Setup, WebView2 and uBlock Origin Lite into a folder in `%TEMP%` (`-Work` names another one,
keep it short). Nothing is installed on your PC. `tools\release.ps1` calls this for a release.

| File | What it does |
| --- | --- |
| `build.ps1` | runs the steps below and checks the engine |
| `engine.spec` | PyInstaller: `engine\engine.exe` from `ahead.py`, with the newest models |
| `..\browser\build.ps1` | `FocusFilter.exe`, and the parts of the browser in `engine\browser` |
| `requirements-build.txt` | the pinned packages |
| `FocusFilter.iss` | Inno Setup: installing, updating and removing |

`-Test` makes `dist\FocusFilter-Test-Setup.exe`. It has its own name in the list of apps, and only runs
with `FOCUSFILTER_HOME` and `FOCUSFILTER_DESKTOP` set to test folders (the second needs a folder `Programs`
in it). With `FOCUSFILTER_BROWSER_TEST=1` the window stays off the screen and silent, see
`browser\Program.cs`.
