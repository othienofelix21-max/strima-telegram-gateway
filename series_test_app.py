import asyncio
import logging
import json
import re
import urllib.parse
import urllib.request
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import Header, Query
from telethon.errors import FloodWaitError

import register_existing_app as current
import app as base
import import_app as importer
import metadata_app as metadata

app = current.app
log = logging.getLogger("strima-series-worker")

SERIES_SOURCE_TITLE = "PREMIUM SERIES"
PLAYBACK_BASE = "https://mc-p2ku5nz4qw.bunny.run/movie"

STATE = {
    "running": False,
    "completed": False,
    "phase": "idle",
    "source_channel_id": None,
    "series_title": None,
    "series_slug": None,
    "season_number": None,
    "found": 0,
    "first_episode": None,
    "last_episode": None,
    "copied": 0,
    "registered": 0,
    "already_registered": 0,
    "duplicates_ignored": 0,
    "tmdb_series_enriched": False,
    "tmdb_episodes_enriched": 0,
    "tmdb_matched": False,
    "tmdb_id": None,
    "tmdb_expected_season_episodes": None,
    "failed": 0,
    "current_episode": None,
    "last_error": None,
}
TASK = None


def _slugify(text: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", str(text or "").strip().lower()).strip("-")
    return value or "series"


def _episode_number(message, series_title: str):
    file_obj = getattr(message, "file", None)
    name = str(getattr(file_obj, "name", "") or "")
    caption = str(getattr(message, "message", "") or "")
    text = f"{name}\n{caption}"

    title_pattern = re.escape(str(series_title or "").strip()).replace(r"\ ", r"[\s._-]+")
    patterns = [
        rf"\b{title_pattern}[\s._-]*(?:s\s*0*\d{{1,2}}[\s._-]*)?(?:e|ep|episode)?[\s._-]*0*(\d{{1,3}})\b",
        rf"\b{title_pattern}[\s._-]+0*(\d{{1,3}})\b",
    ]
    for pattern in patterns:
        m = re.search(pattern, text, flags=re.I)
        if m:
            value = int(m.group(1))
            if 1 <= value <= 500:
                return value
    return None


async def _resolve_series_source():
    dialogs = await base.client.get_dialogs(limit=None)
    wanted = SERIES_SOURCE_TITLE.casefold()
    exact = [d for d in dialogs if (getattr(d, "title", "") or "").strip().casefold() == wanted]
    partial = [d for d in dialogs if wanted in (getattr(d, "title", "") or "").casefold()]
    matches = exact or partial
    if not matches:
        raise RuntimeError(f"Telegram channel {SERIES_SOURCE_TITLE!r} was not found")
    return matches[0]


async def _find_all_episodes(source, series_title: str):
    found = {}
    duplicates = 0
    async for message in base.client.iter_messages(source.input_entity, search=series_title):
        file_obj = getattr(message, "file", None)
        if not base.is_video_file(file_obj, message):
            continue
        ep = _episode_number(message, series_title)
        if ep is None:
            continue
        if ep in found:
            duplicates += 1
            continue
        found[ep] = message

    if not found:
        raise RuntimeError(f"No numbered video episodes found for {series_title!r}")

    episode_numbers = sorted(found)
    STATE["found"] = len(episode_numbers)
    STATE["first_episode"] = episode_numbers[0]
    STATE["last_episode"] = episode_numbers[-1]
    STATE["duplicates_ignored"] = duplicates
    return [found[n] for n in episode_numbers]


async def _episode_lookup(source_channel_id: int, source_message_id: int):
    rows = await importer._rpc(
        "strima_gateway_episode_source_lookup",
        {
            "p_admin_key": base.STRIMA_ADMIN_KEY,
            "p_source_channel_id": source_channel_id,
            "p_source_message_id": source_message_id,
        },
    )
    return rows[0] if isinstance(rows, list) and rows else None


async def _register_episode(
    source_channel_id: int,
    source_message,
    destination_message,
    episode_number: int,
    series_title: str,
    series_slug: str,
    season_number: int,
):
    file_obj = source_message.file
    size_bytes = int(getattr(file_obj, "size", 0) or 0)
    duration = getattr(file_obj, "duration", None)
    filename = str(getattr(file_obj, "name", "") or "")
    playback_url = f"{PLAYBACK_BASE}/{int(destination_message.id)}"

    rows = await importer._rpc(
        "strima_gateway_register_episode_v1",
        {
            "p_admin_key": base.STRIMA_ADMIN_KEY,
            "p_series_title": series_title,
            "p_series_slug": series_slug,
            "p_season_number": season_number,
            "p_episode_number": episode_number,
            "p_episode_title": f"Episode {episode_number}",
            "p_duration_seconds": int(duration) if duration else None,
            "p_source_channel_id": source_channel_id,
            "p_source_message_id": int(source_message.id),
            "p_destination_channel_id": int(base.TG_CHANNEL_ID),
            "p_destination_message_id": int(destination_message.id),
            "p_playback_url": playback_url,
            "p_file_size_mb": round(size_bytes / (1024 * 1024), 2) if size_bytes else None,
            "p_source_filename": filename or None,
            "p_source_normalized_title": f"{series_title.lower()} season {season_number} episode {episode_number}",
        },
    )
    return rows[0] if isinstance(rows, list) and rows else None


async def _copy_message(message):
    try:
        result = await base.client.send_file(
            base.CHANNEL_INPUT_ENTITY,
            file=message.media,
            caption=message.message or "",
            formatting_entities=(message.entities or None),
        )
    except FloodWaitError as exc:
        wait_seconds = int(getattr(exc, "seconds", 0) or 0) + 2
        log.warning("Telegram FloodWait: waiting %ss", wait_seconds)
        await asyncio.sleep(wait_seconds)
        result = await base.client.send_file(
            base.CHANNEL_INPUT_ENTITY,
            file=message.media,
            caption=message.message or "",
            formatting_entities=(message.entities or None),
        )
    if isinstance(result, (list, tuple)):
        result = result[0] if result else None
    if not result or not getattr(result, "id", None):
        raise RuntimeError("Telegram did not return destination message ID")
    return result


async def _find_tmdb_tv(series_title: str, season_number: int):
    if metadata.METADATA_PROVIDER != "tmdb" or not metadata.TMDB_BEARER_TOKEN:
        return None, None, None

    candidates = await metadata._tmdb_search_kind("tv", series_title, None)
    scored = sorted(
        ((metadata._score_tmdb_candidate(series_title, None, c), c) for c in candidates),
        key=lambda row: row[0],
        reverse=True,
    )
    if not scored or scored[0][0] < 70:
        return None, None, None

    _, candidate = scored[0]
    details = await metadata._tmdb_get(
        f"/tv/{int(candidate['id'])}",
        {"language": metadata.TMDB_LANGUAGE},
    )
    season_details = None
    try:
        season_details = await metadata._tmdb_get(
            f"/tv/{int(candidate['id'])}/season/{season_number}",
            {"language": metadata.TMDB_LANGUAGE},
        )
        episodes = season_details.get("episodes") if isinstance(season_details, dict) else None
        if isinstance(episodes, list):
            STATE["tmdb_expected_season_episodes"] = len(episodes)
    except Exception:
        log.exception("TMDB season lookup failed for %s season %s", series_title, season_number)

    return candidate, details, season_details



def _episode_still_path(episode: dict) -> Optional[str]:
    path = episode.get("still_path") if isinstance(episode, dict) else None
    if isinstance(path, str) and re.fullmatch(r"/[A-Za-z0-9_-]+\.(?:jpg|jpeg|png|webp)", path):
        return path
    return None


def _episode_still_url(episode: dict) -> Optional[str]:
    path = _episode_still_path(episode)
    return f"https://image.tmdb.org/t/p/w780{path}" if path else None


def _art_name(url):
    return str(url or "").strip().split("?", 1)[0].rsplit("/", 1)[-1]


def _inherited_art(episode, parent):
    parent_names = {_art_name(parent.get(k)) for k in ("poster_url", "banner_url", "thumbnail_url")} - {""}
    for field in ("poster_url", "thumbnail_url"):
        url = str(episode.get(field) or "").strip()
        if url and not re.match(r"^https?://(?:www\.)?placehold\.co/", url, re.I) and _art_name(url) not in parent_names:
            return False
    return True


def _catalog_page_sync(table, fields, filters):
    # Only read the catalog fields already exposed by published-content RLS.
    params = {"select": fields, "status": "eq.published", **filters}
    req = urllib.request.Request(
        f"{base.SUPABASE_URL}/rest/v1/{table}?{urllib.parse.urlencode(params)}",
        headers={"apikey": base.SUPABASE_PUBLISHABLE_KEY,
                 "Authorization": f"Bearer {base.SUPABASE_PUBLISHABLE_KEY}",
                 "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as response:
        rows = json.load(response)
    if not isinstance(rows, list):
        raise RuntimeError("Unexpected catalog response")
    return rows


async def _catalog_rows(table, fields, extra_filters=None):
    cursor = None
    while True:
        filters = {"order": "id.asc", "limit": 200, **(extra_filters or {})}
        if cursor is not None:
            filters["id"] = f"gt.{cursor}"
        page = await asyncio.to_thread(_catalog_page_sync, table, fields, filters)
        if not page:
            return
        for row in page:
            yield row
        next_cursor = page[-1]["id"]
        if next_cursor == cursor:
            raise RuntimeError("Catalog paging failed to advance")
        cursor = next_cursor
        if len(page) < 200:
            return


async def _repair_episode_stills_once():
    parents = {row["id"]: row async for row in _catalog_rows(
        "series", "id,tmdb_id,poster_url,banner_url,thumbnail_url", {"tmdb_id": "not.is.null"})}
    seasons = {row["id"]: row async for row in _catalog_rows(
        "seasons", "id,series_id,season_number")}
    pending = {}
    async for episode in _catalog_rows("episodes", "id,series_id,season_id,episode_number,poster_url,thumbnail_url"):
        parent = parents.get(episode.get("series_id"))
        season = seasons.get(episode.get("season_id"))
        if not parent or not season or season.get("series_id") != episode.get("series_id"):
            continue
        if _inherited_art(episode, parent):
            number = episode.get("episode_number")
            if isinstance(number, int) and number > 0:
                pending.setdefault(season["id"], set()).add(number)

    count = 0
    consecutive_errors = 0
    for season_id, numbers in pending.items():
        season = seasons[season_id]
        parent = parents[season["series_id"]]
        tmdb_id = int(parent["tmdb_id"])
        season_number = int(season["season_number"])
        try:
            details = await metadata._tmdb_get(
                f"/tv/{tmdb_id}/season/{season_number}",
                {"language": metadata.TMDB_LANGUAGE})
            if not isinstance(details, dict):
                continue
            stills = {}
            for ep in details.get("episodes") or []:
                if not isinstance(ep, dict):
                    continue
                number = ep.get("episode_number")
                path = _episode_still_path(ep)
                if isinstance(number, int) and number in numbers and path:
                    stills[str(number)] = path
            items = list(stills.items())
            for offset in range(0, len(items), 300):
                updated = await importer._rpc("strima_gateway_backfill_episode_stills_v1", {
                    "p_admin_key": base.STRIMA_ADMIN_KEY,
                    "p_series_id": parent["id"],
                    "p_season_id": season_id,
                    "p_tmdb_id": tmdb_id,
                    "p_season_number": season_number,
                    "p_stills": dict(items[offset:offset + 300]),
                })
                if isinstance(updated, int):
                    count += updated
            consecutive_errors = 0
            await asyncio.sleep(0.3)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Don't print authorization headers, tokens, or video URLs.
            log.warning("Episode still repair paused at TMDB %s season %s (%s)", tmdb_id, season_number, type(exc).__name__)
            # A missing TMDB season must not block other series; repeated
            # service/auth failures stop the pass until its normal retry.
            if "TMDB HTTP 404" in str(exc):
                await asyncio.sleep(0.3)
                continue
            consecutive_errors += 1
            if consecutive_errors >= 3 or any(x in str(exc) for x in ("TMDB HTTP 401", "TMDB HTTP 403", "TMDB HTTP 429")):
                raise
            await asyncio.sleep(1)
    log.info("Episode thumbnails: repaired %s published episodes across %s pending seasons", count, len(pending))


async def _episode_still_repair_loop():
    # Existing series import still runs normally; repair work never blocks startup.
    await asyncio.sleep(15)
    while True:
        if (metadata.METADATA_PROVIDER == "tmdb" and metadata.TMDB_BEARER_TOKEN
                and base.STRIMA_ADMIN_KEY and base.SUPABASE_URL and base.SUPABASE_PUBLISHABLE_KEY):
            try:
                await _repair_episode_stills_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Episode still repair will retry in one hour (%s)", type(exc).__name__)
        else:
            log.info("Episode still repair is waiting for existing gateway configuration")
        await asyncio.sleep(3600)


_original_lifespan = app.router.lifespan_context


@asynccontextmanager
async def _series_thumbnail_lifespan(application):
    async with _original_lifespan(application):
        task = asyncio.create_task(_episode_still_repair_loop(), name="strima-episode-stills")
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


app.router.lifespan_context = _series_thumbnail_lifespan


async def _enrich_series_and_episode(
    registered: dict,
    episode_number: int,
    candidate: dict,
    details: dict,
    season_details: Optional[dict],
    season_number: int,
):
    if not candidate or not details:
        return

    poster_path = details.get("poster_path") or candidate.get("poster_path")
    backdrop_path = details.get("backdrop_path") or candidate.get("backdrop_path")
    countries = details.get("origin_country") or []
    first_air = str(details.get("first_air_date") or candidate.get("first_air_date") or "")
    release_year = int(first_air[:4]) if len(first_air) >= 4 and first_air[:4].isdigit() else None

    poster_url = f"https://image.tmdb.org/t/p/w500{poster_path}" if poster_path else None
    banner_url = f"https://image.tmdb.org/t/p/original{backdrop_path}" if backdrop_path else None
    default_episode_thumbnail = banner_url or poster_url

    await importer._rpc(
        "strima_gateway_update_series_metadata_v1",
        {
            "p_admin_key": base.STRIMA_ADMIN_KEY,
            "p_series_id": registered.get("series_id"),
            "p_tmdb_id": int(candidate.get("id")) if candidate.get("id") else None,
            "p_description": str(details.get("overview") or candidate.get("overview") or "").strip() or None,
            "p_poster_url": poster_url,
            "p_banner_url": banner_url,
            "p_thumbnail_url": poster_url or banner_url,
            "p_release_year": release_year,
            "p_country": str(countries[0]) if countries else None,
        },
    )
    STATE["tmdb_series_enriched"] = True
    STATE["tmdb_matched"] = True
    STATE["tmdb_id"] = int(candidate.get("id")) if candidate.get("id") else None

    episode_metadata = None
    if isinstance(season_details, dict):
        episodes = season_details.get("episodes") or []
        for item in episodes:
            try:
                if int(item.get("episode_number")) == int(episode_number):
                    episode_metadata = item
                    break
            except (TypeError, ValueError):
                continue

    if episode_metadata is None:
        try:
            episode_metadata = await metadata._tmdb_get(
                f"/tv/{int(candidate['id'])}/season/{season_number}/episode/{episode_number}",
                {"language": metadata.TMDB_LANGUAGE},
            )
        except Exception:
            log.exception("TMDB episode lookup failed for episode %s", episode_number)
            episode_metadata = {}

    ep = episode_metadata if isinstance(episode_metadata, dict) else {}
    episode_thumbnail = _episode_still_url(ep) or default_episode_thumbnail
    # Do not replace existing published artwork during a metadata re-run.
    # The guarded background repair corrects inherited artwork separately.
    if registered.get("inserted") is not True and registered.get("episode_id"):
        existing = await asyncio.to_thread(
            _catalog_page_sync, "episodes", "id",
            {"id": f"eq.{registered['episode_id']}", "limit": 1},
        )
        if existing:
            episode_thumbnail = None
    await importer._rpc(
        "strima_gateway_update_episode_metadata_v1",
        {
            "p_admin_key": base.STRIMA_ADMIN_KEY,
            "p_episode_id": registered.get("episode_id"),
            "p_title": str(ep.get("name") or "").strip() or None,
            "p_description": str(ep.get("overview") or "").strip() or None,
            # Prefer the genuine image matched by TMDB season and episode number.
            "p_thumbnail_url": episode_thumbnail,
            "p_duration_minutes": int(ep.get("runtime")) if ep.get("runtime") else None,
        },
    )
    STATE["tmdb_episodes_enriched"] += 1


async def _worker(series_title: str, season_number: int):
    series_title = re.sub(r"\s+", " ", str(series_title or "")).strip()
    if not series_title:
        raise RuntimeError("Series title is required")
    if season_number < 1:
        raise RuntimeError("Season number must be >= 1")
    series_slug = _slugify(series_title)

    STATE.update({
        "running": True,
        "completed": False,
        "phase": "resolving_source",
        "source_channel_id": None,
        "series_title": series_title,
        "series_slug": series_slug,
        "season_number": season_number,
        "found": 0,
        "first_episode": None,
        "last_episode": None,
        "copied": 0,
        "registered": 0,
        "already_registered": 0,
        "duplicates_ignored": 0,
        "tmdb_series_enriched": False,
        "tmdb_episodes_enriched": 0,
        "tmdb_matched": False,
        "tmdb_id": None,
        "tmdb_expected_season_episodes": None,
        "failed": 0,
        "current_episode": None,
        "last_error": None,
    })

    try:
        if not base.client.is_connected():
            raise RuntimeError("Telegram client is disconnected")
        if base.CHANNEL_INPUT_ENTITY is None:
            raise RuntimeError("STRIMA destination Telegram channel is not resolved")

        source = await _resolve_series_source()
        source_channel_id = int(source.id)
        STATE["source_channel_id"] = source_channel_id

        STATE["phase"] = "finding_all_episodes"
        messages = await _find_all_episodes(source, series_title)

        STATE["phase"] = "tmdb_preflight"
        tmdb_candidate, tmdb_details, tmdb_season = await _find_tmdb_tv(series_title, season_number)

        for message in messages:
            ep = _episode_number(message, series_title)
            STATE["current_episode"] = ep
            STATE["phase"] = f"episode_{ep}_preflight"

            existing = await _episode_lookup(source_channel_id, int(message.id))
            if existing:
                STATE["already_registered"] += 1
                if tmdb_candidate and tmdb_details:
                    await _enrich_series_and_episode(
                        existing, ep, tmdb_candidate, tmdb_details, tmdb_season, season_number
                    )
                continue

            STATE["phase"] = f"episode_{ep}_copying"
            destination = await _copy_message(message)
            STATE["copied"] += 1

            STATE["phase"] = f"episode_{ep}_registering"
            registered = await _register_episode(
                source_channel_id,
                message,
                destination,
                ep,
                series_title,
                series_slug,
                season_number,
            )
            if not registered:
                raise RuntimeError(f"Supabase returned no row for episode {ep}")
            STATE["registered"] += 1

            if tmdb_candidate and tmdb_details:
                STATE["phase"] = f"episode_{ep}_tmdb_enrichment"
                await _enrich_series_and_episode(
                    registered, ep, tmdb_candidate, tmdb_details, tmdb_season, season_number
                )

            await asyncio.sleep(1)

        STATE["phase"] = "complete"
        STATE["completed"] = True
        STATE["current_episode"] = None
    except asyncio.CancelledError:
        STATE["phase"] = "stopped"
        raise
    except Exception as exc:
        STATE["failed"] += 1
        STATE["phase"] = "error"
        STATE["last_error"] = f"{type(exc).__name__}: {str(exc)[:500]}"
        log.exception("Series worker failed")
    finally:
        STATE["running"] = False


@app.post("/admin/telegram/series/run/start")
async def start_series_run(
    series_title: str = Query(..., min_length=1),
    season_number: int = Query(default=1, ge=1),
    admin_key: Optional[str] = Header(default=None, alias="X-STRIMA-Admin-Key"),
):
    global TASK
    base.require_admin_key(admin_key)
    if TASK is not None and not TASK.done():
        return {"ok": True, "started": False, "reason": "A series job is already running", "size_limit": "unlimited", **STATE}
    TASK = asyncio.create_task(
        _worker(series_title, season_number),
        name=f"strima-series-{_slugify(series_title)}-s{season_number}",
    )
    return {
        "ok": True,
        "started": True,
        "worker": "STRIMA Series Worker",
        "requested_series": series_title,
        "requested_season": season_number,
        "size_limit": "unlimited",
    }


@app.get("/admin/telegram/series/run/status")
async def series_run_status(
    admin_key: Optional[str] = Header(default=None, alias="X-STRIMA-Admin-Key"),
):
    base.require_admin_key(admin_key)
    return {
        "ok": True,
        "worker": "STRIMA Series Worker",
        "source_channel": SERIES_SOURCE_TITLE,
        "size_limit": "unlimited",
        "episode_thumbnail_default": "episode_still_then_series_art",
        "tmdb_enabled": metadata.METADATA_PROVIDER == "tmdb" and bool(metadata.TMDB_BEARER_TOKEN),
        "task_running": bool(TASK is not None and not TASK.done()),
        **STATE,
    }


# Backward-compatible controlled test endpoints kept for the already-proven 2-episode flow.
@app.post("/admin/telegram/series/test/start")
async def start_series_test(
    admin_key: Optional[str] = Header(default=None, alias="X-STRIMA-Admin-Key"),
):
    global TASK
    base.require_admin_key(admin_key)
    if TASK is not None and not TASK.done():
        return {"ok": True, "started": False, "size_limit": "unlimited", **STATE}
    TASK = asyncio.create_task(_worker("Jumong", 1), name="strima-series-jumong-s1")
    return {"ok": True, "started": True, "size_limit": "unlimited", "note": "This endpoint now runs the full Jumong season; use /series/run/start for future titles."}


@app.get("/admin/telegram/series/test/status")
async def series_test_status(
    admin_key: Optional[str] = Header(default=None, alias="X-STRIMA-Admin-Key"),
):
    base.require_admin_key(admin_key)
    return {
        "ok": True,
        "worker": "STRIMA Series Worker",
        "size_limit": "unlimited",
        "episode_thumbnail_default": "episode_still_then_series_art",
        "tmdb_enabled": metadata.METADATA_PROVIDER == "tmdb" and bool(metadata.TMDB_BEARER_TOKEN),
        "task_running": bool(TASK is not None and not TASK.done()),
        **STATE,
    }
