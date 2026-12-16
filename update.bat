@echo off
rem Stop the server, install the newest release of MarcusFKA/RhinoSpotter-TeamServer-2 over this
rem folder (keeps .env, .venv, db, backups, logs), start it again. No release published there yet:
rem this says so and changes nothing.
rem Runs the server as a service (nssm), the service is stopped and started again instead of a
rem process of its own - that needs administrator rights, and this window asks for them.
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo No .venv here: run install.bat first.
  exit /b 1
)
rem Does a service run this folder? If so, only an administrator may stop it.
rem The key line reads ...\Services\<name>\Parameters: the fifth part is the service name.
set "SERVICE="
for /f "usebackq delims=" %%L in (`reg query "HKLM\SYSTEM\CurrentControlSet\Services" /s /f "run_server.bat" /d 2^>nul ^| findstr /i "HKEY_LOCAL_MACHINE.SYSTEM.CurrentControlSet.Services."`) do (
  for /f "tokens=5 delims=\" %%k in ("%%L") do if not defined SERVICE set "SERVICE=%%k"
)
net session >nul 2>&1
if not errorlevel 1 goto :run
if not defined SERVICE goto :run
echo The server runs as a service: stopping it needs administrator rights.
echo Asking for them now; say yes in the next window.
powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
exit /b 0

:run
rem One line: cmd reads this file again after python returns, and apply may have replaced it.
".venv\Scripts\python.exe" deposits_update.py apply
set CODE=%ERRORLEVEL%
if not "%CODE%"=="0" pause
exit /b %CODE%
