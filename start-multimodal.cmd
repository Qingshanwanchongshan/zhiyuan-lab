@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "ZHIYUAN_PORTABLE=1"
if not exist ".venv\Scripts\python.exe" call setup.cmd
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -B -u setup_multimodal.py
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -B -m zhiyuan_rag.main --portable --console
if errorlevel 1 goto failed
exit /b 0
:failed
echo Multimodal startup failed. See the error above.
pause
