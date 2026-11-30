@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 移動秘書 伺服器（關掉這個視窗就會停止）
echo 檢查套件...
python -m pip install -q -r requirements.txt
echo.
echo 啟動中，瀏覽器會自動打開 http://localhost:8080
echo 展示期間請不要關掉這個視窗。
start "" cmd /c "timeout /t 5 >nul & start http://localhost:8080"
python -m uvicorn app.main:app --port 8080
pause
