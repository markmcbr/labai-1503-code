@echo off
rem Lab test menu. Run from PowerShell or cmd:  .\lab.cmd    (or  .\lab.cmd full  to run every test)
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Setup has not run yet. Run:  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
  exit /b 1
)
".venv\Scripts\python.exe" scripts\lab_menu.py %*
