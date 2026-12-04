@echo off
rem Launch "caoqiu-companion-monitor" without a console window.
rem main.py will request elevation itself (the companion app runs as admin;
rem a non-elevated process cannot send it window messages - UIPI drops them).
cd /d "%~dp0"

set "PYEXE="
for /f "delims=" %%I in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "PYEXE=%%I"
if defined PYEXE set "PYW=%PYEXE:python.exe=pythonw.exe%"
if defined PYW if exist "%PYW%" goto launch

set "PYW=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
if exist "%PYW%" goto launch

where pythonw >nul 2>&1
if not errorlevel 1 (
    start "" pythonw "%~dp0main.py"
    exit /b 0
)

echo [ERROR] Python 3.9+ not found. Please install Python first.
pause
exit /b 1

:launch
start "" "%PYW%" "%~dp0main.py"
exit /b 0
