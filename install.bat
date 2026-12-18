@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo [聚财MAX-MT] 正在安装依赖...
where py >nul 2>nul
if errorlevel 1 (set PY=python) else (set PY=py -3.12)
%PY% -m pip install --upgrade pip
if errorlevel 1 goto :error
%PY% -m pip install -r requirements.txt
if errorlevel 1 goto :error
%PY% -X utf8 verify_logo.py
if errorlevel 1 goto :error
echo [聚财MAX-MT] 安装完成。
pause
exit /b 0
:error
echo [聚财MAX-MT] 安装失败，错误码：%errorlevel%
pause
exit /b 1
