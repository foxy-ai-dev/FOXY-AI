"""Compatibility launcher: Soroush now runs only as the personal-account UserBot."""
import asyncio

from soroush_userbot import main

if __name__ == "__main__":
    asyncio.run(main())
