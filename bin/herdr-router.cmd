@echo off
setlocal DisableDelayedExpansion
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
where.exe python >nul 2>&1
if errorlevel 1 goto launcher
python "%~dp0herdr-router" %*
exit /b %ERRORLEVEL%
:launcher
py -3 "%~dp0herdr-router" %*
exit /b %ERRORLEVEL%
