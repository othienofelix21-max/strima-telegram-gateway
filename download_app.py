import asyncio
from typing import Optional
from urllib.parse import quote

from fastapi import Header, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse

import app as base
import movie_strict_async_app as guarded

# Keep all existing STRIMA routes and add dedicated Telegram download/audit routes.
app = guarded.app

INVENTORY_TASK = None
INVENTORY_ERROR = None
INVENTORY_ITEMS = []
INVENTORY_STATE = {
    "running": False,
    "completed": False,
    "scanned_messages": 0,
    "total_channel_videos": 0,
    "uploaded_to_supabase": 0,
    "not_uploaded_to_supabase": 0,
    "movie_like_videos": 0,
    "episode_like_videos": 0,
}


def _download_filename(message) -> str:
    file_obj = getattr(message, "file", None)
    name = str(getattr(file_obj, "name", None) or f"telegram-{message.id}.mp4")
    return name.replace("\r", "").replace("\n", "").replace('"', "'")


def _channel_title(message) -> str:
    file_obj = getattr(message, "file", None)
    filename = str(getattr(file_obj, "name", None) or "").strip()
    caption = str(getattr(message, "message", None) or "").strip()
    return base.clean_detected_title(filename, caption) or filename or caption or f"Telegram {message.id}"


async def _inventory_worker():
    global INVENTORY_ERROR, INVENTORY_ITEMS
    INVENTORY_ERROR = None
    INVENTORY_ITEMS = []
    INVENTORY_STATE.update({
        "running": True,
        "completed": False,
        "scanned_messages": 0,
        "total_channel_videos": 0,
        "uploaded_to_supabase": 0,
        "not_uploaded_to_supabase": 0,
        "movie_like_videos": 0,
        "episode_like_videos": 0,
    })

    try:
        if not base.client.is_connected():
            raise RuntimeError("Telegram client is disconnected")
        if base.CHANNEL_INPUT_ENTITY is None:
            raise RuntimeError("Premium movie destination channel is not resolved")

        _, registered_destination_ids = await guarded._registered_id_sets()

        async for message in base.client.iter_messages(base.CHANNEL_INPUT_ENTITY):
            INVENTORY_STATE["scanned_messages"] += 1
            file_obj = getattr(message, "file", None)
            if not base.is_video_file(file_obj, message):
                continue

            destination_message_id = int(message.id)
            uploaded = destination_message_id in registered_destination_ids
            filename = str(getattr(file_obj, "name", None) or "").strip()
            title = _channel_title(message)
            structure = base.detect_content_structure(title or filename)
            content_kind = str(structure.get("content_kind") or "movie")
            size_bytes = int(getattr(file_obj, "size", 0) or 0)

            INVENTORY_STATE["total_channel_videos"] += 1
            if uploaded:
                INVENTORY_STATE["uploaded_to_supabase"] += 1
            else:
                INVENTORY_STATE["not_uploaded_to_supabase"] += 1

            if content_kind == "episode":
                INVENTORY_STATE["episode_like_videos"] += 1
            else:
                INVENTORY_STATE["movie_like_videos"] += 1

            INVENTORY_ITEMS.append({
                "destination_message_id": destination_message_id,
                "title": title,
                "file_name": filename or None,
                "status": "UPLOADED" if uploaded else "NOT_UPLOADED",
                "uploaded_to_supabase": uploaded,
                "content_kind": content_kind,
                "season_number": structure.get("season_number"),
                "episode_number": structure.get("episode_number"),
                "file_size_mb": round(size_bytes / (1024 * 1024), 2) if size_bytes else None,
            })

        INVENTORY_STATE["completed"] = True
    except Exception as exc:
        INVENTORY_ERROR = f"{type(exc).__name__}: {str(exc)[:500]}"
    finally:
        INVENTORY_STATE["running"] = False


@app.post("/admin/telegram/movies/channel-inventory/start")
async def movie_channel_inventory_start(
    admin_key: Optional[str] = Header(default=None, alias="X-STRIMA-Admin-Key"),
):
    global INVENTORY_TASK
    base.require_admin_key(admin_key)

    if INVENTORY_TASK is not None and not INVENTORY_TASK.done():
        return {
            "ok": True,
            "started": False,
            "reason": "Movie inventory audit is already running",
            **INVENTORY_STATE,
        }

    INVENTORY_TASK = asyncio.create_task(_inventory_worker(), name="strima-movie-channel-inventory")
    return {
        "ok": True,
        "started": True,
        "message": "Movie inventory audit started in background. Poll /admin/telegram/movies/channel-inventory/status.",
    }


@app.get("/admin/telegram/movies/channel-inventory/status")
async def movie_channel_inventory_status(
    admin_key: Optional[str] = Header(default=None, alias="X-STRIMA-Admin-Key"),
):
    base.require_admin_key(admin_key)
    return {
        "ok": INVENTORY_ERROR is None,
        "error": INVENTORY_ERROR,
        **INVENTORY_STATE,
        "items_cached": len(INVENTORY_ITEMS),
    }


@app.get("/admin/telegram/movies/channel-inventory")
async def movie_channel_inventory(
    status: str = Query(default="all", pattern="^(all|uploaded|not_uploaded)$"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
    admin_key: Optional[str] = Header(default=None, alias="X-STRIMA-Admin-Key"),
):
    """Return cached inventory results without re-scanning Telegram."""
    base.require_admin_key(admin_key)

    if not INVENTORY_STATE["completed"] and not INVENTORY_ITEMS:
        raise HTTPException(status_code=409, detail="Start the movie inventory audit first")

    if status == "uploaded":
        filtered = [row for row in INVENTORY_ITEMS if row["uploaded_to_supabase"]]
    elif status == "not_uploaded":
        filtered = [row for row in INVENTORY_ITEMS if not row["uploaded_to_supabase"]]
    else:
        filtered = INVENTORY_ITEMS

    page = filtered[offset: offset + limit]
    return {
        "ok": INVENTORY_ERROR is None,
        "error": INVENTORY_ERROR,
        "destination_channel_id": base.TG_CHANNEL_ID,
        "summary": {
            "total_channel_videos": INVENTORY_STATE["total_channel_videos"],
            "uploaded_to_supabase": INVENTORY_STATE["uploaded_to_supabase"],
            "not_uploaded_to_supabase": INVENTORY_STATE["not_uploaded_to_supabase"],
            "movie_like_videos": INVENTORY_STATE["movie_like_videos"],
            "episode_like_videos": INVENTORY_STATE["episode_like_videos"],
        },
        "running": INVENTORY_STATE["running"],
        "completed": INVENTORY_STATE["completed"],
        "filter": status,
        "filtered_total": len(filtered),
        "offset": offset,
        "limit": limit,
        "returned": len(page),
        "items": page,
    }


@app.api_route("/download/{message_id}", methods=["GET", "HEAD"])
async def download_movie(
    request: Request,
    message_id: int,
    range_header: Optional[str] = Header(default=None, alias="Range"),
):
    """Return the real Telegram media bytes as a downloadable file."""
    message, size = await base.get_movie_message(message_id)
    start, end, partial = base.parse_range_header(range_header, size)
    headers = base.media_headers(message, size, start, end, partial)

    filename = _download_filename(message)
    headers["Content-Disposition"] = (
        "attachment; filename*=UTF-8''" + quote(filename, safe="")
    )
    headers["X-STRIMA-Download"] = "1"

    if request.method == "HEAD":
        return Response(
            status_code=206 if partial else 200,
            headers=headers,
        )

    return StreamingResponse(
        base.telegram_byte_stream(message, start, end),
        status_code=206 if partial else 200,
        headers=headers,
        media_type=headers["Content-Type"],
    )


# Separate, silent five-second preview media. Never return original movie bytes.
import hashlib
import json
import os
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from uuid import UUID
from fastapi.responses import FileResponse

_PREVIEW_DIR = Path(tempfile.gettempdir()) / "strima-previews-v1"
_PREVIEW_LOCK = asyncio.Lock()
_PREVIEW_MAX_FILES = 128
_PREVIEW_MAX_AGE = 24 * 3600
_PREVIEW_EXTERNAL_HOSTS = {
    "vz-9f5ac1de-75e.b-cdn.net", "vz-c52e2f69-1c6.b-cdn.net",
    "othienofelixmovies.b-cdn.net", "interactive-examples.mdn.mozilla.net",
    "test-videos.co.uk",
}

def _preview_movie_lookup(movie_id: UUID):
    if not base.SUPABASE_URL or not base.SUPABASE_PUBLISHABLE_KEY:
        raise HTTPException(503, "Preview catalog unavailable")
    params = urllib.parse.urlencode({
        "select": "id,status,telegram_channel_id,telegram_message_id,playback_url",
        "id": f"eq.{movie_id}", "status": "eq.published", "limit": "1",
    })
    req = urllib.request.Request(
        f"{base.SUPABASE_URL}/rest/v1/movies?{params}",
        headers={"apikey": base.SUPABASE_PUBLISHABLE_KEY,
                 "Authorization": f"Bearer {base.SUPABASE_PUBLISHABLE_KEY}",
                 "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as response:
            rows = json.load(response)
    except Exception:
        raise HTTPException(503, "Preview catalog unavailable")
    if not isinstance(rows, list) or not rows:
        raise HTTPException(404, "Movie unavailable")
    row = rows[0]
    if row.get("status") != "published":
        raise HTTPException(404, "Movie unavailable")
    url = urllib.parse.urlparse(row.get("playback_url") or "")
    if row.get("telegram_channel_id") == base.TG_CHANNEL_ID and row.get("telegram_message_id"):
        mid = int(row["telegram_message_id"])
        if mid <= 0:
            raise HTTPException(404, "Preview source unavailable")
        return f"http://127.0.0.1:{base.PORT}/movie/{mid}"
    if (url.scheme == "https" and url.hostname in _PREVIEW_EXTERNAL_HOSTS
            and not url.username and not url.password
            and url.port in (None, 443)
            and url.path.lower().endswith((".mp4", ".webm", ".m3u8"))):
        return url.geturl()
    raise HTTPException(404, "Preview source unavailable")

def _preview_prune():
    now = time.time()
    files = sorted(_PREVIEW_DIR.glob("*.mp4"), key=lambda p: p.stat().st_mtime)
    for f in files:
        if now - f.stat().st_mtime > _PREVIEW_MAX_AGE:
            f.unlink(missing_ok=True)
    files = sorted(_PREVIEW_DIR.glob("*.mp4"), key=lambda p: p.stat().st_mtime)
    for f in files[:max(0, len(files) - _PREVIEW_MAX_FILES + 1)]:
        f.unlink(missing_ok=True)

async def _preview_generate(source: str, dest: Path):
    work = dest.with_suffix(".tmp")
    # A fast, silent H.264 MP4 with a hard time and byte limit. No client-provided URLs.
    args = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-rw_timeout", "10000000", "-protocol_whitelist", "http,https,tcp,tls,crypto",
        "-ss", "15", "-i", source, "-t", "5", "-map", "0:v:0", "-an",
        "-vf", "scale=960:540:force_original_aspect_ratio=decrease:force_divisible_by=2",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "27", "-pix_fmt", "yuv420p",
        "-threads", "1", "-movflags", "+faststart", "-fs", "4194304",
        "-f", "mp4", "-y", str(work),
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        try:
            await asyncio.wait_for(proc.wait(), timeout=35)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            raise
        if proc.returncode != 0 or not work.exists() or work.stat().st_size < 1024:
            raise HTTPException(503, "Preview temporarily unavailable")
        # Validate the encoded clip; never serve an incomplete or oversized movie.
        probe = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(work),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(probe.communicate(), timeout=5)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            if probe.returncode is None:
                probe.kill()
                await probe.wait()
            raise
        duration = float(out.strip())
        if probe.returncode != 0 or not 4.5 <= duration <= 5.25 or work.stat().st_size > 4194304:
            raise HTTPException(503, "Preview temporarily unavailable")
        os.replace(work, dest)
    except HTTPException:
        raise
    except asyncio.CancelledError:
        raise
    except Exception:
        raise HTTPException(503, "Preview temporarily unavailable")
    finally:
        work.unlink(missing_ok=True)

@app.api_route("/previews/{movie_id}.mp4", methods=["GET", "HEAD"])
async def movie_preview(movie_id: UUID):
    source = await asyncio.to_thread(_preview_movie_lookup, movie_id)
    _PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{movie_id}:{source}".encode()).hexdigest()
    dest = _PREVIEW_DIR / f"{key}.mp4"
    if not dest.exists():
        # Serialize expensive work. Return a retryable response while busy; the artwork stays visible.
        if _PREVIEW_LOCK.locked():
            raise HTTPException(503, "Preview generator busy", headers={"Retry-After": "10"})
        async with _PREVIEW_LOCK:
            if not dest.exists():
                _preview_prune()
                await _preview_generate(source, dest)
    return FileResponse(dest, media_type="video/mp4", headers={
        "Access-Control-Allow-Origin": "*", "Cache-Control": "public, max-age=300",
        "X-Content-Type-Options": "nosniff",
    })





# Private, metadata-only Telegram channel inventory.
from telegram_inventory import install_inventory
install_inventory(app, base)


from transfer_source import install_transfer_source
install_transfer_source(app, base)

# Studio channel transfers share the scanner's single authorized session.
from contextlib import asynccontextmanager, suppress
import logging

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
        if not msg or not msg.document or not base.is_video_file(msg.file, msg):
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


async def _account_loop():
    from telegram_inventory import _rpc
    while True:
        delay = 12
        try:
            if base.client.is_connected() and not await base.client.is_bot():
                job = await _rpc(base, "strima_account_transfer")
                if job:
                    try:
                        outcome = await asyncio.wait_for(_deliver(base.client, job), 70)
                    except asyncio.TimeoutError:
                        outcome = dict(state="review", note="Timeout. Check destination before resending")
                    for attempt in range(3):
                        try:
                            await _rpc(base, "strima_account_transfer", p_ticket=job["ticket"], p_result=outcome)
                            break
                        except Exception:
                            if attempt == 2:
                                raise
                            await asyncio.sleep(2)
                    delay = max(10, outcome.get("wait", 0))
        except Exception as exc:
            _transfer_log.warning("Account queue: %s", type(exc).__name__)
        await asyncio.sleep(delay)


_before_transfers = app.router.lifespan_context


@asynccontextmanager
async def _with_transfers(instance):
    async with _before_transfers(instance):
        task = asyncio.create_task(_account_loop())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


app.router.lifespan_context = _with_transfers

# One Telegram connection per gateway. Fail closed if renewals stop.
import uuid
import time
from contextlib import AsyncExitStack

_guarded_life = app.router.lifespan_context


async def _guard_call(holder, release=False):
    from telegram_inventory import _rpc
    return await asyncio.wait_for(_rpc(base, "strima_gateway_guard",
        p_holder=holder, p_release=release), timeout=8)


async def _renew_guard(holder, start):
    while True:
        await asyncio.sleep(12)
        sent = time.monotonic()
        try:
            if not await _guard_call(holder):
                os._exit(75)
            start = sent
        except Exception:
            if time.monotonic() - start >= 40:
                os._exit(75)


@asynccontextmanager
async def _exclusive_gateway(instance):
    holder = str(uuid.uuid4())
    while True:
        started = time.monotonic()
        try:
            if await _guard_call(holder):
                break
        except Exception as exc:
            _transfer_log.warning("Gateway lock unavailable: %s", type(exc).__name__)
        await asyncio.sleep(6)
    guard = asyncio.create_task(_renew_guard(holder, started))
    try:
        async with AsyncExitStack() as stack:
            try:
                await stack.enter_async_context(_guarded_life(instance))
            except Exception as exc:
                if type(exc).__name__ not in ("AuthKeyDuplicatedError","SessionRevokedError","AuthKeyUnregisteredError") and "TG_SESSION_STRING is not authorized" not in str(exc):
                    raise
                await base.client.disconnect()
                _transfer_log.error("Telegram session invalid. Use the private Bunny console recovery command.")
            yield
    finally:
        await base.client.disconnect()
        guard.cancel()
        with suppress(asyncio.CancelledError):
            await guard
        with suppress(Exception):
            await _guard_call(holder, True)


app.router.lifespan_context = _exclusive_gateway


async def recover_account():
    """Interactive only. Never expose login via HTTP or application logs."""
    import getpass
    import sys
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    from telethon.errors import SessionPasswordNeededError
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise RuntimeError("Private interactive terminal required")
    client = TelegramClient(StringSession(), base.TG_API_ID, base.TG_API_HASH)
    try:
        await client.connect()
        phone = getpass.getpass("Telegram phone with country code (hidden): ").strip()
        sent = await client.send_code_request(phone)
        try:
            await client.sign_in(phone=phone, code=getpass.getpass("Telegram code (hidden): ").strip(), phone_code_hash=sent.phone_code_hash)
        except SessionPasswordNeededError:
            await client.sign_in(password=getpass.getpass("Telegram two-step password (hidden): "))
        if (await client.get_me()).id != 5956979931:
            await client.log_out()
            raise RuntimeError("Different Telegram account. Sign in with the existing gateway account.")
        session = client.session.save()
    finally:
        await client.disconnect()
    print("Private TG_SESSION_STRING for Bunny only. Never share this value.")
    print(session)
    input("Copy the whole value, then press Enter to clear the screen.")
    print("\033[2J\033[3J\033[H", end="", flush=True)
