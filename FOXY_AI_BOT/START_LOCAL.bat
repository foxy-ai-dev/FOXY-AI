@echo off
cd /d %~dp0
if not exist .env (
  echo .env file not found. Copy .env.example to .env and set BOT_TOKEN.
  pause
  exit /b 1
)
python -m pip install -r requirements.txt
python bot.py
pause
