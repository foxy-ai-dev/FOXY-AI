@echo off
setlocal
cd /d "%~dp0"
title FOXY AI - Soroush Personal Account

echo ============================================
echo        FOXY AI - Soroush User Account
echo ============================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creating Python environment...
    where py >nul 2>nul
    if not errorlevel 1 (
        py -3.12 -m venv .venv 2>nul
        if errorlevel 1 py -3 -m venv .venv
    ) else (
        python -m venv .venv
    )
)
if not exist ".venv\Scripts\python.exe" (
    echo ERROR: Python 3 is not installed or was not found.
    echo Install Python 3.12 and enable "Add Python to PATH".
    pause
    exit /b 1
)

echo [2/3] Installing required packages...
".venv\Scripts\python.exe" -m ensurepip --upgrade >nul 2>nul
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m pip install -r requirements-userbot.txt
if errorlevel 1 goto failed

if not exist ".env" (
    echo.
    echo Creating .env from the safe example template...
    copy ".env.userbot.example" ".env" >nul
    echo IMPORTANT: Open FOXY_AI_BOT\.env and fill AI_API_KEY and AI_MODEL.
    echo You can also add DATABASE_URL to share the existing FOXY database.
    notepad ".env"
)

echo.
echo [3/3] Starting FOXY personal-account session...
".venv\Scripts\python.exe" soroush_local_panel.py
goto done

:failed
echo.
echo Setup failed. Check your internet connection and Python installation.
:done
echo.
pause
