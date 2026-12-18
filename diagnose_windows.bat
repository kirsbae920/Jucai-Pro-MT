@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo ===== 聚财MAX-MT Python diagnostics =====
echo.
echo [Installed Python versions from launcher]
where py
py -0p
echo.
echo [Default python]
where python
python --version
echo.
echo [Supported versions]
for %%V in (3.12 3.11 3.13 3.10) do (
  py -%%V --version 2>nul
)
echo.
echo [Project files]
if exist phoenix_v2\main.py (echo phoenix_v2\main.py FOUND) else (echo phoenix_v2\main.py MISSING)
if exist requirements.txt (echo requirements.txt FOUND) else (echo requirements.txt MISSING)
echo.
echo Recommended runtime/build environment: Python 3.12 x64.
pause
