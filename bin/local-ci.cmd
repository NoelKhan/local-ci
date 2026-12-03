@echo off
rem local-ci for Windows PowerShell and cmd: runs local_ci.py with Python 3.9+.
setlocal
set "LCI=%~dp0..\local_ci.py"
where py >nul 2>nul
if %ERRORLEVEL%==0 (
    py -3 "%LCI%" %*
) else (
    python "%LCI%" %*
)
exit /b %ERRORLEVEL%
