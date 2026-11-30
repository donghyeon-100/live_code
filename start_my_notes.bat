@echo off
rem Opens "my notes" (instructor only, this PC only). Drop a folder onto this file to switch folders.
chcp 65001 >nul
cd /d "%~dp0"
where uvw >nul 2>nul
if not errorlevel 1 (
  start "" uvw run --no-project my_notes.pyw %*
  exit /b
)
where pyw >nul 2>nul
if not errorlevel 1 (
  start "" pyw -3 my_notes.pyw %*
  exit /b
)
where pythonw >nul 2>nul
if not errorlevel 1 (
  start "" pythonw my_notes.pyw %*
  exit /b
)
echo uv 또는 Python을 찾을 수 없습니다. https://docs.astral.sh/uv/ 에서 uv를 설치해 주세요.
pause
