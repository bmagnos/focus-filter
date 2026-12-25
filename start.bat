@echo off
rem One command: sets everything up the first time, then starts focusfilter.
rem Options go straight to run.py, e.g.  start.bat --no-timing
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
set FF_EXIT=%errorlevel%
if not "%FF_EXIT%"=="0" pause
exit /b %FF_EXIT%
