#!/bin/bash
# SafeSOP Auditor for macOS: double-click this file in Finder.
# First run: makes a private Python environment (.venv) in this folder and installs the packages (a few hundred MB).
# Later runs: opens SafeSOP straight away. Closing this Terminal window stops SafeSOP.

cd "$(dirname "$0")" || exit 1
# the base model ships in base_model/: no Hugging Face requests (avoids anonymous 429 rate limits at start-up)
[ -f base_model/config.json ] && export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
VENV=".venv"
PY="$VENV/bin/python"
MODULES="flask, torch, transformers, safetensors, docx, pypdf"

say() { printf '%s\n' "$@"; }
pause_exit() { say "" "按回车键关闭这个窗口 / Press Return to close."; read -r _; exit "${1:-1}"; }

say "============================================================" \
    "  SafeSOP Auditor" \
    "  关掉这个终端窗口，SafeSOP 就会停止。/ Closing this window stops SafeSOP." \
    "============================================================" ""

if [ ! -f desktop.py ] || [ ! -f app.py ]; then
  say "start.command must be in the same folder as desktop.py and app.py." "start.command 要和 desktop.py、app.py 放在同一个文件夹里。"
  pause_exit 1
fi

# 1. A Python 3.10 or newer to build the environment with (the python.org installer, Homebrew, or the folder's .venv)
find_python() {
  for c in "$PY" python3.13 python3.12 python3.11 python3.10 python3 /usr/local/bin/python3 /opt/homebrew/bin/python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
      echo "$c"; return 0
    fi
  done
  return 1
}

if [ ! -x "$PY" ]; then
  BASE="$(find_python)"
  if [ -z "$BASE" ]; then
    say "Python 3.10 or newer not found (the python3 that comes with macOS is usually 3.9)." \
        "没有找到 Python 3.10 或更新版本（Mac 自带的 python3 通常是 3.9，不够新）。" \
        "请从 python.org 下载安装 Python（选 macOS 64-bit universal2 installer），装好后再双击 start.command。" \
        "No Python 3.10+ found. Install it from python.org, then double-click start.command again."
    command -v open >/dev/null 2>&1 && open "https://www.python.org/downloads/macos/"
    pause_exit 1
  fi
  say "First run: creating .venv with $("$BASE" -c 'import sys; print(sys.executable, sys.version.split()[0])') ... / 第一次运行：正在创建 .venv ..."
  "$BASE" -m venv "$VENV" || { say "Could not create .venv: take a screenshot of this window. / 创建 .venv 失败，请截图。"; pause_exit 1; }
fi

# 2. Packages, installed once into .venv
if ! "$PY" -c "import $MODULES" >/dev/null 2>&1; then
  say "Installing packages (torch etc., a few hundred MB, needs internet, about 5-15 minutes) ..." \
      "正在安装 SafeSOP 需要的依赖（torch 等，约几百 MB，需要联网，大约 5–15 分钟）..." \
      "Installing the packages SafeSOP needs (a few hundred MB) ..." ""
  "$PY" -m pip install --disable-pip-version-check --upgrade pip >/dev/null 2>&1
  if ! "$PY" -m pip install --disable-pip-version-check -r requirements.txt; then
    say "" "Full install failed: installing without the desktop window (SafeSOP will open in the browser) ..." "完整安装失败，改为安装不含独立窗口组件的依赖（之后用浏览器打开 SafeSOP）..."
    "$PY" -m pip install --disable-pip-version-check flask torch transformers safetensors python-docx pypdf \
      || { say "" "安装失败。请把这个窗口截图发给 Eddie。/ Install failed: send a screenshot of this window."; pause_exit 1; }
  fi
  say "" "依赖安装完成。/ Packages installed." ""
fi

# 3. Open SafeSOP: its own window when pywebview works, otherwise the browser
say "Loading the model (without a base_model folder, the first start downloads it) ..." "正在加载模型（没有 base_model 文件夹时，第一次会联网下载基础模型）..." ""
if "$PY" -c "import webview" >/dev/null 2>&1; then
  "$PY" desktop.py
  status=$?
  [ $status -ne 0 ] && { say "" "SafeSOP exited with an error (code $status): take a screenshot of this window." "SafeSOP 出错退出（代码 $status），请截图这个窗口。"; pause_exit $status; }
  exit 0
fi

PORT=8000
say "Desktop window not available: SafeSOP opens in your browser at http://127.0.0.1:$PORT." "独立窗口组件不可用，改用浏览器打开。"
(
  for _ in $(seq 1 1200); do
    if "$PY" -c "import socket,sys; s=socket.socket(); s.settimeout(0.5); sys.exit(s.connect_ex(('127.0.0.1', $PORT)))" 2>/dev/null; then
      command -v open >/dev/null 2>&1 && open "http://127.0.0.1:$PORT/"
      exit 0
    fi
    sleep 1
  done
) >/dev/null 2>&1 &
OPENER=$!
"$PY" app.py --port "$PORT"
status=$?
kill "$OPENER" 2>/dev/null
say "" "SafeSOP stopped (code $status). If it was an error, take a screenshot of this window." "SafeSOP 已停止（代码 $status）。如果是出错退出，请截图这个窗口。"
pause_exit $status
