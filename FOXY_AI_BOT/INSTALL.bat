@echo off
cd /d %~dp0
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if not exist .env copy .env.example .env
echo.
echo Installation complete. Edit .env and set BOT_TOKEN, then run START_LOCAL.bat.
pause
