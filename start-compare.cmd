@echo off
setlocal
set "ZHIYUAN_OPEN_TEAM="
set "ZHIYUAN_OPEN_COMPARE=1"
set "ZHIYUAN_NO_DIALOGS=1"
call "%~dp0start.cmd"
exit /b %errorlevel%
