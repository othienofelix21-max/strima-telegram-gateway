"""Read-only, restartable Telegram inventory for STRIMA Studio.

Scanning records metadata only: it never copies media, queues transfers or publishes.
"""
import asyncio
import json
import logging
import urllib.request
from contextlib import asynccontextmanager, suppress

log = logging.getLogger("strima-telegram-inventory")
PAGE_SIZE = 100
POLL_SECONDS = 20
DISCOVERY_INTERVAL = 300


def _rpc_sync(base, name, payload):
    if not base.SUPABASE_URL or not base.SUPABASE_PUBLISHABLE_KEY or not base.STRIMA_ADMIN_KEY:
        raise RuntimeError("Inventory database connection is not configured")
    body = dict(payload, p_admin_key=base.STRIMA_ADMIN_KEY)
    request = urllib.request.Request(
        f"{base.SUPABASE_URL}/rest/v1/rpc/{name}",
        data=json.dumps(body).encode(), method="POST", headers={
            "apikey": base.SUPABASE_PUBLISHABLE_KEY,
            "Authorization": f"Bearer {base.SUPABASE_PUBLISHABLE_KEY}",
            "Content-Type": "application/json", "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


async def _rpc(base, name, **payload):
    return await asyncio.to_thread(_rpc_sync, base, name, payload)


def _as_video(base, message):
    file_obj = getattr(message, "file", None)
    if not base.is_video_file(file_obj, message):
        return None
    filename = str(getattr(file_obj, "name", None) or "")[:500]
    caption = str(getattr(message, "message", None) or "")[:1000]
    title = str(base.clean_detected_title(filename, caption) or filename or caption or f"Telegram video {message.id}")[:300]
    structure = base.detect_content_structure(title) or {}
    date = getattr(message, "date", None)
    return {"message_id": int(message.id), "title": title,
            "filename": filename or None, "posted_at": date.isoformat() if date else None,
            "mime_type": str(getattr(file_obj, "mime_type", None) or "")[:120] or None,
            "size_bytes": int(getattr(file_obj, "size", 0) or 0),
            "duration_seconds": int(getattr(file_obj, "duration", 0) or 0),
            "suggested_kind": "episode" if structure.get("content_kind") == "episode" else "unknown"}


async def discover_channels(base):
    channels = []
    async for dialog in base.client.iter_dialogs():
        entity = getattr(dialog, "entity", None)
        # Do not catalogue personal chats or groups; channel names are private to Studio.
        if not getattr(dialog, "is_channel", False) or not getattr(entity, "broadcast", False):
            continue
        channel_id = int(dialog.id)
        if channel_id >= 0:
            continue
        channels.append({"channel_id": channel_id, "title": str(dialog.title or "Telegram channel")[:200],
                         "username": str(getattr(entity, "username", None) or "")[:100] or None,
                         "is_playback": channel_id == base.TG_CHANNEL_ID,
                         "is_source": channel_id == base.TG_SOURCE_CHANNEL_ID})
        if len(channels) == 250:
            await _rpc(base, "strima_gateway_inventory_discover", p_channels=channels)
            channels = []
    if channels:
        await _rpc(base, "strima_gateway_inventory_discover", p_channels=channels)


async def _read_page(base, channel, *, older):
    channel_id = int(channel["channel_id"])
    kwargs = {"limit": PAGE_SIZE}
    if older:
        kwargs["offset_id"] = int(channel["oldest_id"])
    elif int(channel.get("latest_id") or 0) > 0:
        # Reading oldest unseen first prevents skipped messages when > PAGE_SIZE arrive.
        kwargs.update(min_id=int(channel["latest_id"]), reverse=True)
    messages = [message async for message in base.client.iter_messages(channel_id, **kwargs)]
    ids = [int(message.id) for message in messages]
    videos = [video for message in messages if (video := _as_video(base, message)) is not None]
    await _rpc(base, "strima_gateway_inventory_store", p_channel_id=channel_id,
               p_videos=videos, p_newest_id=max(ids) if ids and not older else None,
               p_oldest_id=min(ids) if ids and (older or not channel.get("oldest_id")) else None,
               p_backfill_done=(len(messages) < PAGE_SIZE) if older or not channel.get("oldest_id") else None,
               p_error=None)


async def scan_channel(base, channel):
    await _read_page(base, channel, older=False)
    if channel.get("oldest_id") and not channel.get("backfill_complete"):
        await _read_page(base, channel, older=True)


async def inventory_loop(base):
    next_discovery = 0.0
    while True:
        try:
            if not base.client.is_connected():
                await asyncio.sleep(POLL_SECONDS)
                continue
            now = asyncio.get_running_loop().time()
            if now >= next_discovery:
                await discover_channels(base)
                next_discovery = now + DISCOVERY_INTERVAL
            channels = await _rpc(base, "strima_gateway_inventory_channels")
            for channel in channels:
                try:
                    await scan_channel(base, channel)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    # Do not place credentials, captions or links in error details.
                    name = type(exc).__name__
                    log.warning("Inventory scan failed for channel %s: %s", channel["channel_id"], name)
                    await _rpc(base, "strima_gateway_inventory_store", p_channel_id=int(channel["channel_id"]),
                               p_videos=[], p_newest_id=None, p_oldest_id=None,
                               p_backfill_done=None, p_error=name[:120])
                    wait = int(getattr(exc, "seconds", 0) or 0)
                    if wait > 0:
                        await asyncio.sleep(min(wait + 1, 3600))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Inventory cycle failed: %s", type(exc).__name__)
        await asyncio.sleep(POLL_SECONDS)


def install_inventory(app, base):
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app_instance):
        async with previous(app_instance):
            task = asyncio.create_task(inventory_loop(base), name="strima-telegram-inventory")
            try:
                yield
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
    app.router.lifespan_context = lifespan
