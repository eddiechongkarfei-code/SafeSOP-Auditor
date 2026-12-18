@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================================
echo   SafeSOP Auditor with Gemini AI review
echo   Type or paste your Gemini API key, then press Enter.
echo   The key is used only while SafeSOP runs and is never saved.
echo   输入 Gemini API key 后按回车。key 只在本次运行时使用，不会保存。
echo ============================================================
set "GEMINI_API_KEY="
set /p "GEMINI_API_KEY=Gemini key: "
if not defined GEMINI_API_KEY (
  echo No key entered: SafeSOP will use the rule-based check only.
  echo 没有输入 key：只做规则检查。
)
cls
echo Starting SafeSOP ... / 正在启动 SafeSOP ...
if exist SafeSOP.exe (SafeSOP.exe) else (call start.bat)
