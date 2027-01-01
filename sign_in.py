"""Owner-only terminal setup. Never mounted on a web route or run on startup."""
import asyncio
import base64
import getpass
import json
import logging
import os
import re
import sys
import warnings

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


def check_app(api_id, api_hash):
    if not (re.fullmatch(r"[1-9][0-9]{1,9}", api_id) and re.fullmatch(r"[0-9a-fA-F]{32}", api_hash)):
        raise ValueError("Check Telegram application settings.")


def box_for(api_id, api_hash):
    check_app(api_id, api_hash)
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
               info=b"strima/independent-telegram/v1/" + api_id.encode("ascii")
               ).derive(bytes.fromhex(api_hash))
    return Fernet(base64.urlsafe_b64encode(key))


def load_session(env):
    token = env.get("STRIMA_SESSION_BOX", "").strip()
    if not token:
        return None
    try:
        box = box_for(env["TELEGRAM_API_ID"].strip(), env["TELEGRAM_API_HASH"].strip())
        saved = box.decrypt("".join(token.split()).encode("ascii")).decode("ascii")
        if not saved:
            raise ValueError("Missing session")
        return saved
    except (KeyError, ValueError, InvalidToken):
        raise RuntimeError("Check private Telegram settings for this gateway.") from None


async def login():
    if not (sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()):
        raise RuntimeError("Use a private interactive console.")
    if os.getenv("STRIMA_SESSION_BOX") or os.getenv("TELEGRAM_SESSION"):
        print("A login is already configured. No changes made.")
        return
    from telethon import TelegramClient, utils
    from telethon.errors import SessionPasswordNeededError
    from telethon.sessions import StringSession

    channels = set(json.loads(os.environ["STRIMA_CHANNELS"]).values())
    if not channels:
        raise ValueError("Configure the channel list first.")
    warnings.simplefilter("error", getpass.GetPassWarning)
    logging.disable(logging.CRITICAL)
    ask = getpass.getpass
    print("STRIMA | Separate Telegram login. Entries are hidden. Use only your own private console.")
    app_id = (os.environ.get("TELEGRAM_API_ID") or ask("Telegram API ID: ")).strip()
    app_hash = (os.environ.get("TELEGRAM_API_HASH") or ask("Telegram API hash: ")).strip()
    box = box_for(app_id, app_hash)
    phone = ask("Telegram number including country code: ").replace(" ", "")
    if not re.fullmatch(r"\+[1-9]\d{6,14}", phone):
        print("Use the full number starting with + and your country code.")
        return
    client = TelegramClient(StringSession(), int(app_id), app_hash, device_model="STRIMA Channel Delivery",
                            receive_updates=False, flood_sleep_threshold=0)
    await client.connect()
    signed_in = saved = False
    try:
        sent = await client.send_code_request(phone)
        try:
            await client.sign_in(phone, ask("Telegram sign-in code: ").strip(), phone_code_hash=sent.phone_code_hash)
        except SessionPasswordNeededError:
            await client.sign_in(password=ask("Telegram two-step password: "))
        if not await client.is_user_authorized():
            raise ValueError("Sign-in incomplete.")
        signed_in = True
        async for dialog in client.iter_dialogs():
            if dialog.id in channels and utils.get_peer_id(dialog.input_entity) == dialog.id:
                channels.discard(dialog.id)
            if not channels:
                break
        if channels:
            print("This account cannot read all configured channels. No settings saved.")
            return
        protected = box.encrypt(client.session.save().encode("ascii")).decode("ascii")
        await client.disconnect()
        with open("/dev/tty", "w", encoding="ascii") as tty:
            tty.write("\nChannel access checked. Copy the encrypted value below into STRIMA_SESSION_BOX only.\n")
            tty.write("Keep TELEGRAM_API_ID and TELEGRAM_API_HASH in this new container's private variables.\n\n")
            tty.write(protected + "\n\n")
        saved = True
        ask("After copying, press Enter to clear this terminal. Then save the new container settings. ")
        print("\033[2J\033[3J\033[H", end="", flush=True)
    finally:
        if signed_in and not saved:
            if not client.is_connected():
                await client.connect()
            await client.log_out()
        await client.disconnect()


if __name__ == "__main__":
    try:
        asyncio.run(login())
    except (EOFError, KeyboardInterrupt):
        print("\nSetup stopped.")
    except Exception as error:
        print("Setup could not finish (" + type(error).__name__ + "). Check your sign-in and channel access.")
        if isinstance(getattr(error,"seconds",None), int):
            print("Wait at least", error.seconds, "seconds before retrying.")
        sys.exit(1)
