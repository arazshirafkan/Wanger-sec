"""Run this ONCE on YOUR OWN computer to log in and get the TG_SESSION text.

    pip install telethon
    python make_session.py

You will be asked for api_id, api_hash (from https://my.telegram.org), the
phone number of the account that should become the userbot, the code
Telegram sends you and - if you use two-step verification - your password.

The printed text is like a password for that account. Put it only in the
Render environment variable TG_SESSION. Never put it in GitHub or in a chat.
"""
import asyncio
import sys

try:
    from telethon import TelegramClient
    from telethon.sessions import StringSession
except ImportError:
    sys.exit("First install Telethon:  pip install telethon")


async def main() -> None:
    api_id = int(input("API_ID: ").strip())
    api_hash = input("API_HASH: ").strip()
    # `async with` starts the client, which asks for phone / code / password.
    async with TelegramClient(StringSession(), api_id, api_hash) as client:
        me = await client.get_me()
        print()
        print(f"Logged in as: {me.first_name} (id {me.id})")
        print("This is the account that will work as the userbot.")
        print()
        print("=" * 60)
        print("TG_SESSION (secret - treat it like a password):")
        print(client.session.save())
        print("=" * 60)
        print("Do not run this session anywhere else while the bot is running.")


if __name__ == "__main__":
    asyncio.run(main())
