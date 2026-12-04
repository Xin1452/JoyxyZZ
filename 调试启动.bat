@echo off
chcp 936 >nul
rem 带控制台启动，出错时能直接看到报错信息
cd /d "%~dp0"

set "PYEXE="
for /f "delims=" %%I in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "PYEXE=%%I"
if not defined PYEXE set "PYEXE=python"

"%PYEXE%" "%~dp0main.py"
echo.
echo 程序已退出。按任意键关闭本窗口。
pause >nul
