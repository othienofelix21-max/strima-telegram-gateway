"""On-demand, temporary HLS-to-MP4 remux for STRIMA's existing gateway.

The source is the published title's selected Bunny playlist, never a URL supplied
by the requester. No persistent second copy of the movie is written by this route.
"""
import asyncio
import json
import logging
import os
import re
import urllib.parse
import urllib.request
from uuid import UUID

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

_LOG = logging.getLogger("strima.hls_download")
_STREAM_HOSTS = {"vz-c52e2f69-1c6.b-cdn.net", "vz-9f5ac1de-75e.b-cdn.net"}
_STREAM_PATH = re.compile(r"^/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/playlist[.]m3u8$")
_CUSTOM_HOST = "othienofelixmovies.b-cdn.net"
_CUSTOM_PATH = re.compile(r"^/movies/[a-zA-Z0-9][a-zA-Z0-9_-]{0,119}/playlist[.]m3u8$")
try:
    _DOWNLOAD_LIMIT = min(16, max(1, int(os.getenv("HLS_DOWNLOAD_CONCURRENCY", "8"))))
except ValueError:
    _DOWNLOAD_LIMIT = 8
_CONCURRENT_DOWNLOADS = asyncio.Semaphore(_DOWNLOAD_LIMIT)


def _approved_playlist(value):
    try:
        parsed = urllib.parse.urlsplit(value or "")
        known_stream = parsed.hostname in _STREAM_HOSTS and _STREAM_PATH.fullmatch(parsed.path)
        known_custom = parsed.hostname == _CUSTOM_HOST and _CUSTOM_PATH.fullmatch(parsed.path)
        if (parsed.scheme != "https" or not (known_stream or known_custom) or parsed.port not in (None, 443)
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            return None
    except ValueError:
        return None
    return value


def _catalog_rows(base, table, query):
    if not base.SUPABASE_URL or not base.SUPABASE_PUBLISHABLE_KEY:
        raise HTTPException(503, "Download catalog is unavailable")
    params = urllib.parse.urlencode(query)
    req = urllib.request.Request(
        f"{base.SUPABASE_URL}/rest/v1/{table}?{params}",
        headers={"apikey": base.SUPABASE_PUBLISHABLE_KEY,
                 "Authorization": f"Bearer {base.SUPABASE_PUBLISHABLE_KEY}",
                 "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=8) as response:
            rows = json.load(response)
    except Exception as error:
        _LOG.warning("Download catalog lookup failed: %s", type(error).__name__)
        raise HTTPException(503, "Download catalog is unavailable") from error
    return rows if isinstance(rows, list) else []


def _lookup_source(base, kind, media_id):
    table = "movies" if kind == "movie" else "episodes"
    columns = "id,title,status,allow_download,playback_url"
    if kind == "episode":
        columns += ",season_id,series_id"
    rows = _catalog_rows(base, table, {"select": columns, "id": f"eq.{media_id}",
                                    "status": "eq.published", "allow_download": "is.true", "limit": "1"})
    if not rows or rows[0].get("status") != "published" or rows[0].get("allow_download") is not True:
        raise HTTPException(404, "Download unavailable")
    row = rows[0]
    if kind == "episode":
        series_id, season_id = row.get("series_id"), row.get("season_id")
        if not series_id or not season_id:
            raise HTTPException(404, "Download unavailable")
        if not _catalog_rows(base, "series", {"select": "id", "id": f"eq.{series_id}",
                                               "status": "eq.published", "limit": "1"}):
            raise HTTPException(404, "Download unavailable")
        if not _catalog_rows(base, "seasons", {"select": "id", "id": f"eq.{season_id}",
                                                "series_id": f"eq.{series_id}",
                                                "status": "eq.published", "limit": "1"}):
            raise HTTPException(404, "Download unavailable")
    source = _approved_playlist(row.get("playback_url"))
    if not source:
        raise HTTPException(404, "Selected Bunny playlist unavailable")
    return source, str(row.get("title") or "STRIMA video")


async def _inspect_source(source):
    # Probe before sending response headers so inaccessible/unsupported sources
    # produce an error, not a successful-looking empty download.
    cmd = ["ffprobe", "-v", "error", "-rw_timeout", "15000000",
           "-protocol_whitelist", "https,tls,tcp,crypto", "-show_entries",
           "stream=codec_type,codec_name", "-of", "json", source]
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise
    if proc.returncode:
        raise HTTPException(503, "Bunny video is temporarily unavailable")
    try:
        streams = json.loads(out).get("streams", [])
    except (ValueError, TypeError):
        raise HTTPException(503, "Could not inspect Bunny video")
    video = next((s.get("codec_name") for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s.get("codec_name") for s in streams if s.get("codec_type") == "audio"), None)
    if video not in ("h264", "hevc") or audio not in (None, "aac", "mp3"):
        raise HTTPException(415, "This video format needs a different download converter")
    return audio


def _ffmpeg_command(source, audio_codec, protocol_whitelist="https,tls,tcp,crypto"):
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-rw_timeout", "15000000",
           "-protocol_whitelist", protocol_whitelist, "-i", source,
           "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy"]
    if audio_codec == "aac":
        cmd += ["-bsf:a", "aac_adtstoasc"]
    return cmd + ["-movflags", "+frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "pipe:1"]


async def _terminate(proc):
    if proc and proc.returncode is None:
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=2)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()


def register_hls_downloads(app, base):
    @app.get("/hls-download/{kind}/{media_id}.mp4")
    async def hls_download(kind: str, media_id: UUID):
        if kind not in ("movie", "episode"):
            raise HTTPException(404, "Download unavailable")
        source, title = await asyncio.to_thread(_lookup_source, base, kind, media_id)
        try:
            await asyncio.wait_for(_CONCURRENT_DOWNLOADS.acquire(), timeout=2)
        except asyncio.TimeoutError:
            raise HTTPException(503, "Download service is busy; retry shortly", headers={"Retry-After": "15"})
        proc = None
        try:
            audio_codec = await _inspect_source(source)
            proc = await asyncio.create_subprocess_exec(*_ffmpeg_command(source, audio_codec),
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            first_chunk = await asyncio.wait_for(proc.stdout.read(128 * 1024), timeout=30)
            if not first_chunk:
                raise HTTPException(503, "Bunny video conversion could not start")
        except asyncio.TimeoutError as error:
            await _terminate(proc)
            _CONCURRENT_DOWNLOADS.release()
            raise HTTPException(503, "Bunny video took too long to start") from error
        except BaseException:
            await _terminate(proc)
            _CONCURRENT_DOWNLOADS.release()
            raise

        async def stream():
            try:
                yield first_chunk
                while True:
                    chunk = await proc.stdout.read(128 * 1024)
                    if not chunk:
                        break
                    yield chunk
                if await proc.wait() != 0:
                    # Force an interrupted response, so clients do not save a
                    # cleanly terminated but incomplete movie as successful.
                    raise RuntimeError("Bunny video download was interrupted")
            finally:
                await _terminate(proc)
                _CONCURRENT_DOWNLOADS.release()

        safe_title = re.sub(r"[^A-Za-z0-9 _.-]+", "", title).strip()[:100] or "STRIMA video"
        filename = urllib.parse.quote(safe_title + ".mp4")
        return StreamingResponse(stream(), media_type="video/mp4", headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Access-Control-Allow-Origin": "*"})
