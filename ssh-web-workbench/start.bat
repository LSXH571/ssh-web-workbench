@echo off
chcp 65001 >nul
title SSH Web 工作台 启动器 v3.0.3
cd /d "%~dp0"

rem 优先使用独立 exe 启动器（已内置后端与前端资源，无需本机 Python）
if exist "%~dp0SSH工作台启动器.exe" (
    start "" "%~dp0SSH工作台启动器.exe" %*
    exit /b 0
)

rem 回退：源码方式（缺少依赖时启动器会自动创建 .venv 并安装）
set "PY="
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if defined PY goto :run
where python >nul 2>nul
if not errorlevel 1 set "PY=python"
if defined PY goto :run

echo.
echo [错误] 当前目录没有 SSH工作台启动器.exe，且未检测到 Python 3.9 及以上版本。
echo 请任选一种方式：
echo   1. 从 Release 下载带独立启动器 exe 的完整包，解压后双击 exe 或 start.bat（无需 Python）。
echo   2. 源码方式运行：安装 Python 3.9+（安装时勾选 Add python.exe to PATH），再双击 start.bat。
echo.
pause
exit /b 1

:run
%PY% launcher.py %*
if errorlevel 1 pause
