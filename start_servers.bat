@echo off
echo ===================================================
echo  Cleaning up old processes on ports 8001, 8002, 3000...
echo ===================================================
for %%P in (8001 8002 3000) do (
    for /f "tokens=5" %%A in ('netstat -aon ^| findstr :%%P ^| findstr LISTENING') do (
        taskkill /F /PID %%A >nul 2>&1
    )
)

echo Clearing Python cache...
if exist "c:\Users\Lenovo\Downloads\AIVL\AIVL\ai-multi-agent\shared\__pycache__" (
    rd /s /q "c:\Users\Lenovo\Downloads\AIVL\AIVL\ai-multi-agent\shared\__pycache__"
)
if exist "c:\Users\Lenovo\Downloads\AIVL\AIVL\ai-multi-agent\orchestrator\__pycache__" (
    rd /s /q "c:\Users\Lenovo\Downloads\AIVL\AIVL\ai-multi-agent\orchestrator\__pycache__"
)
if exist "c:\Users\Lenovo\Downloads\AIVL\AIVL\ai-multi-agent\node\__pycache__" (
    rd /s /q "c:\Users\Lenovo\Downloads\AIVL\AIVL\ai-multi-agent\node\__pycache__"
)
if exist "c:\Users\Lenovo\Downloads\AIVL\AIVL\ai-multi-agent\node\vision\__pycache__" (
    rd /s /q "c:\Users\Lenovo\Downloads\AIVL\AIVL\ai-multi-agent\node\vision\__pycache__"
)

echo.
echo ===================================================
echo  Starting Automation Server (ADB backend)...
echo ===================================================
start "Automation Server" cmd /k "cd /d c:\Users\Lenovo\Downloads\AIVL\AIVL\automation-server && set ADB_PATH=C:\Program Files\platform-tools\adb.exe && set DEVICE_BACKEND=adb && py -3.12 preflight.py && py -3.12 -m uvicorn main:app --port 8002"

echo.
echo ===================================================
echo  Starting AI Orchestrator (eager mode, no Redis)...
echo ===================================================
start "AI Orchestrator" cmd /k "cd /d c:\Users\Lenovo\Downloads\AIVL\AIVL\ai-multi-agent && set PYTHONPATH=c:\Users\Lenovo\Downloads\AIVL\AIVL\ai-multi-agent && set CELERY_EAGER=1 && set PYTHONDONTWRITEBYTECODE=1 && py -3.12 -m uvicorn orchestrator.app:app --port 8001"

echo.
echo ===================================================
echo  Starting Web Server...
echo ===================================================
start "Web Server" cmd /k "cd /d c:\Users\Lenovo\Downloads\AIVL\AIVL\web && npm run db:push && npm run db:seed && npm run dev"

echo.
echo ===================================================
echo  All servers are starting in separate windows!
echo  Please open http://localhost:3000 in your browser.
echo ===================================================
pause
