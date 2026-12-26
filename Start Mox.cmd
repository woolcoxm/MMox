@echo off
setlocal
cd /d "%~dp0"
where node >nul 2>nul
if errorlevel 1 (
  echo Node.js was not found. Run scripts\setup.ps1 first.
  pause
  exit /b 1
)
node scripts\start.mjs
if errorlevel 1 (
  echo.
  echo Mox exited with an error. Check logs\backend.log.
  pause
)
endlocal

