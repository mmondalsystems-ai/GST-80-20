@echo off
setlocal
cd /d "%~dp0"
title GST 80-20 Local Development Server

if not exist ".venv\Scripts\python.exe" (
  echo The project Python environment was not found.
  echo Run deploy.bat to set up the application, then try again.
  pause
  exit /b 1
)

echo Starting GST 80-20 at http://127.0.0.1:8080
echo Keep this window open while using the application.
echo Press Ctrl+C to stop the server.
echo.
".venv\Scripts\python.exe" run.py
echo.
echo The server has stopped. If an error is shown above, keep this window open.
pause
