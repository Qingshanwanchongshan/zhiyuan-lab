@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
if not exist ".venv\Scripts\python.exe" call setup.cmd
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -B launch_profile.py onethinker
if errorlevel 1 pause
