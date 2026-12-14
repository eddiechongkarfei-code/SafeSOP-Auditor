@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
rem Double-click to open SafeSOP Auditor in its own window.
rem If you use conda, remove "rem " from the next line and put your environment name in it.
rem call conda activate YOUR_ENV_NAME

rem Find a Python that has every package installed: the project's .venv, then the py launcher, then "python".
set "PY="
set "FIRST="
call :try .venv\Scripts\python.exe
if not defined PY call :try py -3
if not defined PY call :try python
if defined PY goto run

if not defined FIRST (
  echo Python was not found. Install Python 3.10 or newer from python.org and tick "Add python.exe to PATH".
  echo Python not found. Install Python 3.10 or newer from python.org and tick "Add python.exe to PATH".
  echo 没有找到 Python。请从 python.org 安装 Python 3.10 或更新版本，安装时勾选 "Add python.exe to PATH"。
  pause
  exit /b 1
)
echo Some packages SafeSOP needs are missing for this Python:
%FIRST% -c "import sys; print('   ' + sys.executable)"
echo Run this command once, then double-click start.bat again:
echo     %FIRST% -m pip install -r requirements.txt
echo.
echo This Python is missing packages SafeSOP needs. Run the command above, then double-click start.bat again.
echo 这个 Python 缺少 SafeSOP 需要的依赖。请先运行上面那一行命令，然后再双击 start.bat。
pause
exit /b 1

:run
%PY% desktop.py
if errorlevel 1 pause
exit /b

:try
%* -c "import sys" >nul 2>nul || exit /b 0
if not defined FIRST set "FIRST=%*"
%* -c "import flask, torch, transformers, docx, pypdf, webview" >nul 2>nul && set "PY=%*"
exit /b 0
