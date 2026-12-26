# Making the setup

    powershell -ExecutionPolicy Bypass -File packaging\build.ps1

makes `dist\FocusFilter-Setup.exe` from the source code, with the version number in `VERSION`.
It needs 64-bit Python 3.13 and, the first time, the internet. It downloads the pinned Python
packages and a pinned, checked Inno Setup into a folder in `%TEMP%` (`-Work` names another one,
keep it short). Nothing is installed on your PC. `tools\release.ps1` calls this for a release.

| File | What it does |
| --- | --- |
| `build.ps1` | runs the steps below and checks the engine |
| `engine.spec` | PyInstaller: `engine\engine.exe` from `run.py`, with the newest models. A module that `run.py` loads only in some cases goes into `hiddenimports` |
| `requirements-build.txt` | the pinned packages |
| `FocusFilter.iss` | Inno Setup: installing, updating and removing |

`-Test` makes `dist\FocusFilter-Test-Setup.exe`. It has its own name in the list of apps, and only runs
with `FOCUSFILTER_HOME` and `FOCUSFILTER_DESKTOP` set to test folders (the second needs a folder `Programs`
in it). Set `FOCUSFILTER_RUNKEY` too, see `launcher\Settings.cs`. **It contains the real engine:** started,
it covers videos and turns off the sound like the normal one, and it replaces a FocusFilter that is running.
