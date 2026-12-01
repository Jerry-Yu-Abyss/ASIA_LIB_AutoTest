@echo off
setlocal
chcp 65001 >nul
set "LAUNCHER_PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%LAUNCHER_PYTHON%" (
    echo [ERROR] 找不到專案 Python 環境，請先執行「環境設置\開啟安裝精靈.cmd」。
    pause
    exit /b 1
)
"%LAUNCHER_PYTHON%" "%~dp0啟動檢測.pyw"
if errorlevel 1 (
    echo [ERROR] 檢測視窗啟動失敗，請查看上方錯誤訊息。
    pause
    exit /b 1
)
