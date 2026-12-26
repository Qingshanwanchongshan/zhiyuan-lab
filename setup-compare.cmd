@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
if not exist ".venv\Scripts\python.exe" (
    call "%~dp0setup.cmd"
    if errorlevel 1 exit /b 1
)
".venv\Scripts\python.exe" -c "import llama_cpp" >nul 2>&1
if not errorlevel 1 goto :verify
".venv\Scripts\python.exe" -m pip install --only-binary=llama-cpp-python --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu "llama-cpp-python==0.3.18"
if errorlevel 1 goto :failed
:verify
".venv\Scripts\python.exe" -c "import llama_cpp; print('llama-cpp-python', llama_cpp.__version__)"
if errorlevel 1 goto :failed
echo Ready. Open start-compare.cmd to compare two local GGUF models.
exit /b 0
:failed
pause
exit /b 1
