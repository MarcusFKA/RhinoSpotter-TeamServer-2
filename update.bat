@echo off
rem Stop the server, install the newest release of MarcusFKA/RhinoSpotter-TeamServer-2 over this
rem folder (keeps .env, .venv, db, backups, logs), start it again. No release published there yet:
rem this says so and changes nothing.
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo No .venv here: run install.bat first.
  exit /b 1
)
rem One line: cmd reads this file again after python returns, and apply may have replaced it.
".venv\Scripts\python.exe" deposits_update.py apply
set CODE=%ERRORLEVEL%
if not "%CODE%"=="0" pause
exit /b %CODE%
