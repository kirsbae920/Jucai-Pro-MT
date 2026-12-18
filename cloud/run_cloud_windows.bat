@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if "%JUCAI_API_TOKEN%"=="" (
  echo 请先设置 JUCAI_API_TOKEN 环境变量，再启动云端服务。
  echo 示例：set JUCAI_API_TOKEN=替换为足够长的随机密钥
  pause
  exit /b 1
)
python -m pip install -r requirements.txt
if errorlevel 1 (
  pause
  exit /b 1
)
if "%JUCAI_BIND_HOST%"=="" set "JUCAI_BIND_HOST=127.0.0.1"
if "%JUCAI_CLOUD_PORT%"=="" set "JUCAI_CLOUD_PORT=54346"
python -m uvicorn service:app --host %JUCAI_BIND_HOST% --port %JUCAI_CLOUD_PORT%
pause
