@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (set PY=python) else (set PY=py -3.12)
%PY% -X utf8 phoenix_v2\main.py
set "rc=%errorlevel%"
if "%rc%"=="0" exit /b 0
echo [聚财MAX-MT] 程序异常退出，错误码：%rc%
pause
exit /b %rc%
