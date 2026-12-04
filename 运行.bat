@echo off
chcp 936 >nul
cd /d "%~dp0"
title 草球伴侣进程监控

rem ============================================================
rem  草球伴侣进程监控 - 一键运行
rem  双击本文件即可。程序启动时会自动申请管理员权限（UAC 弹窗点"是"），
rem  因为草球伴侣是管理员身份运行的，不提权就点不动它的按钮。
rem ============================================================

rem ---------- 1. 找 Python ----------
set "PY="
for /f "delims=" %%I in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "PY=%%I"

if not defined PY (
    for /f "delims=" %%I in ('where python 2^>nul') do if not defined PY set "PY=%%I"
)

if not defined PY (
    if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
)

if not defined PY goto no_python

echo [1/3] Python  : %PY%

rem ---------- 2. 检查 tkinter ----------
"%PY%" -c "import tkinter" >nul 2>&1
if errorlevel 1 goto no_tk
echo [2/3] tkinter : 正常

rem ---------- 3. 检查 OCR 依赖 ----------
"%PY%" -c "import rapidocr_onnxruntime" >nul 2>&1
if errorlevel 1 (
    echo [3/3] OCR     : 未安装 RapidOCR，将退回 Windows 自带 OCR（地图名可能认不准）
    echo         补装命令:
    echo         "%PY%" -m pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/
) else (
    echo [3/3] OCR     : RapidOCR 就绪
)

echo.
echo 启动中……如果弹出 UAC 提示，请点"是"（否则点不动草球伴侣的按钮）。
echo.

"%PY%" main.py
set "RC=%ERRORLEVEL%"

echo.
echo 程序已退出（退出码 %RC%）。
if not "%RC%"=="0" echo 如果上面有报错信息，把它发给我。
echo.
pause >nul
exit /b 0

:no_python
echo [错误] 没找到 Python 3。
echo.
echo   请先安装： https://www.python.org/downloads/
echo   安装时记得勾选 "Add python.exe to PATH"
echo.
pause
exit /b 1

:no_tk
echo [错误] 当前 Python 缺少 tkinter 界面库，无法打开窗口。
echo.
echo   这个 Python： %PY%
echo   建议用 python.org 的官方安装包重装一遍。
echo.
pause
exit /b 1
