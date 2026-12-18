@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
call install.bat
set "INSTALL_EXIT=%ERRORLEVEL%"
if not "%INSTALL_EXIT%"=="0" pause
exit /b %INSTALL_EXIT%
