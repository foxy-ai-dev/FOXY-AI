@echo off
setlocal
cd /d "%~dp0"
python -m pip install --upgrade pip
if errorlevel 1 goto failed
python -m pip install -r requirements-userbot.txt
if errorlevel 1 goto failed
if not exist .env copy .env.userbot.example .env
echo.
echo Installation complete.
echo Edit .env and set AI_API_KEY and AI_MODEL, then run run_soroush_userbot.bat.
pause
goto done

:failed
echo Installation failed. Check Python 3 and your internet connection.
pause
:done
