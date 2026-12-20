@echo off
rem Double-click to run Bantu. The first run installs everything it needs.
cd /d "%~dp0"
if exist ".venv\installed.txt" goto run

set "PY="
py -3.12 -c "" >nul 2>&1 && set "PY=py -3.12"
if not defined PY py -3.11 -c "" >nul 2>&1 && set "PY=py -3.11"
if not defined PY python -c "import sys; sys.exit(sys.version_info[:2] not in ((3,11),(3,12)))" >nul 2>&1 && set "PY=python"
if not defined PY (
  echo Bantu needs Python 3.11 or 3.12.
  echo Get it from https://www.python.org/downloads/ and tick "Add Python to PATH".
  pause
  exit /b 1
)

echo Installing Bantu. This happens once and needs the internet...
if not exist ".venv\Scripts\python.exe" %PY% -m venv .venv || goto failed
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto failed
echo ok> ".venv\installed.txt"

:run
start "" ".venv\Scripts\pythonw.exe" main.py %*
exit /b 0

:failed
echo.
echo The install did not finish. Check your internet connection and run this file again.
pause
exit /b 1
