@echo off
rem Opens the Live Code window. Drop a folder onto this file to preselect it.
chcp 65001 >nul
cd /d "%~dp0"
where uvw >nul 2>nul
if not errorlevel 1 (
  start "" uvw run --no-project live_code_app.pyw %*
  exit /b
)
where pyw >nul 2>nul
if not errorlevel 1 (
  start "" pyw -3 live_code_app.pyw %*
  exit /b
)
where pythonw >nul 2>nul
if not errorlevel 1 (
  start "" pythonw live_code_app.pyw %*
  exit /b
)
echo uv 또는 Python을 찾을 수 없습니다. https://docs.astral.sh/uv/ 에서 uv를 설치해 주세요.
pause
