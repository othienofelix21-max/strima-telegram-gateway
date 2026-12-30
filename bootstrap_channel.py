"""Run python bootstrap_channel.py login privately in the worker console."""
import asyncio
import os
import sys
import time
from getpass import getpass
from telethon import TelegramClient
from telethon.sessions import StringSession
from isolated_channel_worker import main

async def login():
    client = TelegramClient(StringSession(), int(os.environ["WORKER_API_ID"]),
                            os.environ["WORKER_API_HASH"])
    try:
        await client.start(phone=lambda: input("Phone including country code: "),
                           code_callback=lambda: getpass("Telegram code (hidden): "),
                           password=lambda: getpass("Two-step password (hidden): "))
        if await client.is_bot():
            raise RuntimeError("User login required")
        print("Save privately as CHANNEL_WORKER_SESSION in the separate worker only")
        print(client.session.save())
    finally:
        await client.disconnect()

if __name__ == "__main__":
    if any(os.getenv(k) for k in ("TG_SESSION_STRING","STRIMA_ADMIN_KEY","SUPABASE_SERVICE_ROLE_KEY")):
        raise SystemExit("Shared credentials forbidden")
    if sys.argv[1:] == ["login"]:
        if not os.getenv("WORKER_API_ID") or not os.getenv("WORKER_API_HASH"):
            raise SystemExit("Set WORKER_API_ID and WORKER_API_HASH in this worker first")
        asyncio.run(login())
    elif os.getenv("CHANNEL_WORKER_ENABLED") == "yes":
        asyncio.run(main())
    else:
        print("Paused for separate worker setup")
        while True:
            time.sleep(3600)
