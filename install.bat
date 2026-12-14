@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo ============================================================
echo   SafeSOP Auditor - install packages (only needed once) / 安装依赖 (只需要运行一次)
echo   torch is a few hundred MB: stay online and wait a few minutes.
echo   torch 比较大，大概要下载几百 MB，请保持联网，耐心等几分钟。
echo ============================================================
echo.

set "PY="
py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>nul && set "PY=python"
if not defined PY (
  echo Python not found. Install Python 3.10 or newer from python.org and tick "Add python.exe to PATH".
  echo 没有找到 Python。请从 python.org 安装 Python 3.10 或更新版本，安装时勾选 "Add python.exe to PATH"。
  pause
  exit /b 1
)

%PY% -m pip install --disable-pip-version-check -r requirements.txt
if not errorlevel 1 goto ok

echo.
echo Full install failed (usually pywebview does not support this Python version).
echo 完整安装失败（通常是独立窗口组件 pywebview 不支持这个 Python 版本）。
echo Installing without the desktop window; SafeSOP will open in the browser instead ...
echo 改为安装不含独立窗口的依赖，之后用浏览器打开 SafeSOP ...
echo.
%PY% -m pip install --disable-pip-version-check flask torch transformers safetensors python-docx pypdf
if errorlevel 1 (
  echo.
  echo Install failed. Take a screenshot of this window. / 安装失败，请截图这个窗口。
  pause
  exit /b 1
)
echo.
echo ============================================================
echo   Packages installed (browser mode). Starting SafeSOP. / 依赖已装好（浏览器模式），现在启动 SafeSOP。
echo   Without a base_model folder, the first start downloads the base model (about 260 MB).
echo   第一次启动如果没有 base_model 文件夹，会自动联网下载基础模型（约 260 MB）。
echo   When you see "Open http://127.0.0.1:8000", open that address in your browser.
echo   看到 "Open http://127.0.0.1:8000" 后，用浏览器打开这个地址。
echo   Close this window when you are done. / 用完直接关掉这个窗口。
echo ============================================================
%PY% app.py
pause
exit /b

:ok
echo.
echo ============================================================
echo   Packages installed, starting SafeSOP ... / 依赖安装完成，正在启动 SafeSOP ...
echo   Without a base_model folder, the first start downloads the base model (about 260 MB).
echo   第一次启动如果没有 base_model 文件夹，会自动联网下载基础模型（约 260 MB）。
echo ============================================================
call start.bat
