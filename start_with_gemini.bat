@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo ============================================================
echo   SafeSOP Auditor - start with Gemini / 用 Gemini 启动
echo   Paste your Gemini API key below (right-click to paste), then press Enter.
echo   在下面粘贴 Gemini key（点右键就能粘贴），然后按回车。
echo   The key is used only while SafeSOP runs and is not saved anywhere.
echo   key 只在这次运行时使用，不会保存到电脑上。
echo ============================================================
set /p "GEMINI_API_KEY=Gemini key: "
cls
if "%GEMINI_API_KEY%"=="" (
  echo No key entered: SafeSOP will run the rule-based check only. / 没有输入 key，只做规则检查。
)
echo Starting SafeSOP ... / 正在启动 SafeSOP ...
if exist SafeSOP.exe (
  SafeSOP.exe
) else (
  call start.bat
)
endlocal
