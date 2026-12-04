"""Local polling entry point. Set BOT_MODE=polling and run python bot.py."""
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

from bot_core import bot

if __name__ == "__main__":
    bot.run()
