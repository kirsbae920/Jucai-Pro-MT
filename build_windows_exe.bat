@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (set PY=python) else (set PY=py -3.12)
%PY% -m pip install -r requirements.txt
if errorlevel 1 goto :error
%PY% -m PyInstaller --noconfirm --clean --windowed --onedir --name "聚财MAX-MT" --icon "聚财_logo.ico" --collect-all PySide6 --collect-all PySide6.QtWebEngineCore --collect-all PySide6.QtWebEngineWidgets --collect-all openpyxl --collect-all websocket --collect-all ijson --hidden-import core.public_data_sources --hidden-import core.scale_engine --hidden-import core.stream_importer --hidden-import core.data_engine --hidden-import core.query_cache --add-data "聚财_logo.png;." --add-data "聚财_logo.ico;." --add-data "聚财_logo_original.webp;." phoenix_v2/main.py
if errorlevel 1 goto :error
%PY% -X utf8 verify_logo.py --package dist\聚财MAX-MT
if errorlevel 1 goto :error
echo [聚财MAX-MT] 构建完成：dist\聚财MAX-MT\聚财MAX-MT.exe
pause
exit /b 0
:error
echo [聚财MAX-MT] 构建失败，错误码：%errorlevel%
pause
exit /b 1
