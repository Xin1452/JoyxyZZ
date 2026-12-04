@echo off
title Screen-off capture probe
cd /d "%~dp0"
python tools\grab_wait_dark.py
echo.
echo ----------------------------------------
echo Done. Look at dark_print.bmp in this folder.
pause
