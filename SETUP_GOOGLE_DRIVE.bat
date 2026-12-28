@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Set up the portal environment first, then run this file again.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" setup_google_drive.py
echo.
pause
