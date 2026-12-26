@echo off
setlocal
set "PYTHONUTF8=1"
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    py -3.13 -m venv .venv
    if errorlevel 1 goto :failed
)
".venv\Scripts\python.exe" -m pip install -r zhiyuan_rag\requirements.txt
if errorlevel 1 goto :failed
exit /b 0
:failed
pause
exit /b 1
