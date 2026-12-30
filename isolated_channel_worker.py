"""Run in a separate, single-instance deployment with a fresh Telegram login."""
import asyncio
import json
import logging
import os
import urllib.request
from telethon import TelegramClient
from telethon.sessions import StringSession

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None

def call(**fields):
    key = os.environ["WORKER_PUBLISHABLE_KEY"]
    req = urllib.request.Request(
        "https://jbalrhtfbzsnyekyxomm.supabase.co/rest/v1/rpc/strima_isolated_channel_transfer",
        data=json.dumps(dict(p_worker_key=os.environ["CHANNEL_WORKER_KEY"], **fields)).encode(),
        headers={"apikey": key, "Content-Type": "application/json"})
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=10) as response:
        return json.loads(response.read() or b'null')

async def rpc(**fields):
    return await asyncio.to_thread(call, **fields)

_storage = {-1003386868177, -1004334650386, -1006071723051}
_documents = {}
_transfer_log = logging.getLogger("strima.channel")


async def _destination_index(client, dst):
    # Commit the cursor only after a complete read. Never accept a partial index.
    cursor, known = _documents.get(dst, (0, {}))
    newest = cursor
    async for item in client.iter_messages(dst, min_id=cursor, wait_time=1):
        newest = max(newest, item.id)
        if item.document:
            known[item.document.id] = item.id
    _documents[dst] = newest, known
    return known


async def _deliver(client, job):
    src, dst = int(job["src"]), int(job["dst"])
    if src in _storage or dst not in _storage or job["mode"] not in ("copy", "forward"):
        return dict(state="failed", pause=True, note="Invalid transfer route")
    sending = False
    try:
        origin = await client.get_entity(src)
        target = await client.get_entity(dst)
        if getattr(origin, "noforwards", False):
            return dict(state="failed", pause=True, note="Source restricts forwarding")
        if not (getattr(target, "creator", False) or
                getattr(getattr(target, "admin_rights", None), "post_messages", False)):
            return dict(state="failed", pause=True, note="Account needs posting rights in destination")
        msg = await client.get_messages(origin, ids=int(job["msg"]))
        if not msg or not msg.document or not (msg.video or (msg.file and (msg.file.mime_type or "").startswith("video/"))):
            return dict(state="failed", note="Source video unavailable")
        if getattr(msg, "noforwards", False):
            return dict(state="failed", note="Protected post")
        known = await _destination_index(client, dst)
        existing = known.get(msg.document.id)
        if existing:
            found = await client.get_messages(target, ids=existing)
            if found and found.document and found.document.id == msg.document.id:
                return dict(state="sent", posted=existing, note="Already in destination, skipped duplicate")
        sending = True
        if job["mode"] == "forward":
            result = await client.forward_messages(target, msg, silent=True)
        else:
            result = await client.send_file(target, msg.document, silent=True,
                caption=job.get("caption") or msg.message or "", parse_mode=None,
                formatting_entities=None if job.get("caption") else msg.entities)
        known[msg.document.id] = result.id
        return dict(state="sent", posted=result.id)
    except Exception as exc:
        code = type(exc).__name__
        if code in ("FloodWaitError", "SlowModeWaitError"):
            return dict(state="retry", wait=int(exc.seconds)+2, note=code)
        if code in ("ChatForwardsRestrictedError","ChatWriteForbiddenError","ChannelPrivateError","UserBannedInChannelError","ChatAdminRequiredError","ValueError"):
            return dict(state="failed", pause=True, note=code)
        return dict(state="review" if sending else "retry", wait=60, note=code)


async def _account_loop(client):
    while client.is_connected():
        delay = 12
        try:
            if client.is_connected() and not await client.is_bot():
                job = await rpc()
                if job:
                    try:
                        outcome = await asyncio.wait_for(_deliver(client, job), 70)
                    except asyncio.TimeoutError:
                        outcome = dict(state="review", note="Timeout. Check destination before resending")
                    for attempt in range(3):
                        try:
                            await rpc(p_ticket=job["ticket"], p_result=outcome)
                            break
                        except Exception:
                            if attempt == 2:
                                raise
                            await asyncio.sleep(2)
                    delay = max(10, outcome.get("wait", 0))
        except Exception as exc:
            _transfer_log.warning("Account queue: %s", type(exc).__name__)
        await asyncio.sleep(delay)



async def main():
    if any(os.getenv(k) for k in ("TG_SESSION_STRING","STRIMA_ADMIN_KEY","SUPABASE_SERVICE_ROLE_KEY")):
        raise RuntimeError("Shared gateway credentials forbidden")
    if os.getenv("CHANNEL_WORKER_ENABLED") != "yes" or len(os.getenv("CHANNEL_WORKER_KEY", "")) < 48:
        raise RuntimeError("Worker disabled")
    client = TelegramClient(StringSession(os.environ["CHANNEL_WORKER_SESSION"]),
                            int(os.environ["WORKER_API_ID"]), os.environ["WORKER_API_HASH"],
                            flood_sleep_threshold=0)
    await client.connect()
    try:
        if not await client.is_user_authorized() or await client.is_bot():
            raise RuntimeError("Dedicated login required")
        await client.get_dialogs()
        await _account_loop(client)
        raise RuntimeError("Worker disconnected")
    finally:
        await client.disconnect()

if __name__ == "__main__":
    asyncio.run(main())
