@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "MODEL=%CD%\training-runs\citation-v2-20261126-110425\eval-48\zhiyuan-qwen3-8b-citation-v2-Q4_K_M.gguf"
set "WORKSPACE=%CD%\zhiyuan_rag\data\workspace.sqlite3"
set "APP_PY=.venv\Scripts\python.exe"
if not exist "%MODEL%" goto failed
if not exist "%APP_PY%" goto portable
"%APP_PY%" -B -c "import PySide6, llama_cpp" >nul 2>nul
if not errorlevel 1 goto launch
:portable
set "APP_PY=.venv-portable\Scripts\python.exe"
if not exist "%APP_PY%" py -3.13 -m venv .venv-portable
if not exist "%APP_PY%" goto failed
"%APP_PY%" -B -c "import PySide6, llama_cpp" >nul 2>nul
if errorlevel 1 "%APP_PY%" -m pip install -r zhiyuan_rag\requirements.txt "wheels\llama_cpp_python-0.3.38-py3-none-win_amd64.whl"
if errorlevel 1 goto failed
:launch
"%APP_PY%" -B -m zhiyuan_rag.main --portable --console --workspace "%WORKSPACE%" --model "%MODEL%" --backend llama_cpp
if errorlevel 1 goto failed
exit /b 0
:failed
echo Could not launch Zhiyuan. Extract the entire archive and check Python 3.13 x64 is installed.
pause
exit /b 1
