"""Background Telegram-gateway -> Bunny Stream worker.

This module is intentionally separate from the existing playback gateway.
It requires private server-side credentials and must not run until the
database RPCs and end-to-end checks have been deployed.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import re
import socket
import time
import unicodedata
import uuid
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import aiohttp
from aiohttp import web

LOG = logging.getLogger("strima-transfer-worker")
BUNNY = "https://video.bunnycdn.com"
CHUNK_SIZE = 4 * 1024 * 1024
IDLE_SECONDS = 15


class ReviewRequired(Exception):
    """The worker cannot safely proceed without reviewing the job."""


class Paused(Exception):
    """The owner paused or stopped new work."""


def normalize_title(value: str) -> str:
    text = unicodedata.normalize("NFKD", value or "").casefold()
    return "".join(character for character in text if character.isalnum())


def looks_like_duplicate(title: str, existing: str) -> bool:
    left, right = normalize_title(title), normalize_title(existing)
    return bool(left and right and (left == right or
        (min(len(left), len(right)) >= 8 and (left in right or right in left))))


def tus_signature(library_id: int, api_key: str, expiry: int, video_id: str) -> str:
    return hashlib.sha256(f"{library_id}{api_key}{expiry}{video_id}".encode()).hexdigest()


def safe_tus_url(base: str, location: str) -> str:
    value = urljoin(base, location)
    parsed = urlparse(value)
    if parsed.scheme != "https" or parsed.hostname != "video.bunnycdn.com" or not parsed.path.startswith("/tusupload/"):
        raise ReviewRequired("Bunny returned an unexpected upload address.")
    return value


def safe_playlist_url(url: str, host: str, video_id: str) -> str:
    """Only request this library's own playlist, signed or unsigned."""
    if not re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", video_id):
        raise ReviewRequired("Bunny returned an invalid video identifier.")
    parsed = urlparse(url)
    video = re.escape(video_id)
    prefix = rf"(?:bcdn_token=HS256-[A-Za-z0-9_-]+&expires=[0-9]+&token_path=%2F{video}%2F/)?"
    if (parsed.scheme != "https" or parsed.hostname != host or parsed.port not in (None, 443)
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or not re.fullmatch(rf"/{prefix}{video}/playlist[.]m3u8", parsed.path, re.IGNORECASE)):
        raise ReviewRequired("The Bunny playlist address is not valid for this upload.")
    return url


@dataclass(frozen=True)
class Settings:
    supabase_url: str
    service_key: str
    bunny_key: str
    library_id: int
    gateway_url: str
    channel_id: int
    playback_host: str
    port: int = 8080

    @classmethod
    def from_environment(cls) -> "Settings":
        required = ["SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "BUNNY_STREAM_API_KEY",
                    "BUNNY_STREAM_LIBRARY_ID", "STRIMA_GATEWAY_URL",
                    "STRIMA_GATEWAY_CHANNEL_ID", "BUNNY_STREAM_PLAYBACK_HOST"]
        missing = [name for name in required if not os.environ.get(name, "").strip()]
        if missing:
            raise RuntimeError("Missing worker configuration: " + ", ".join(missing))
        values = cls(
            supabase_url=os.environ["SUPABASE_URL"].rstrip("/"),
            service_key=os.environ["SUPABASE_SERVICE_ROLE_KEY"].strip(),
            bunny_key=os.environ["BUNNY_STREAM_API_KEY"].strip(),
            library_id=int(os.environ["BUNNY_STREAM_LIBRARY_ID"]),
            gateway_url=os.environ["STRIMA_GATEWAY_URL"].rstrip("/"),
            channel_id=int(os.environ["STRIMA_GATEWAY_CHANNEL_ID"]),
            playback_host=os.environ["BUNNY_STREAM_PLAYBACK_HOST"].strip().lower(),
            port=int(os.environ.get("PORT", "8080")),
        )
        for address in (values.supabase_url, values.gateway_url):
            if urlparse(address).scheme != "https" or not urlparse(address).hostname:
                raise RuntimeError("Supabase and gateway URLs must use HTTPS.")
        if values.library_id <= 0 or not re.fullmatch(r"[a-z0-9-]+\.b-cdn\.net", values.playback_host):
            raise RuntimeError("Invalid Bunny library or playback host.")
        return values


class Worker:
    def __init__(self, settings: Settings, client: aiohttp.ClientSession):
        self.cfg = settings
        self.http = client
        self.stopping = False
        self.worker_limit = 5

    async def rpc(self, name: str, payload: dict) -> object:
        headers = {"apikey": self.cfg.service_key, "Authorization": "Bearer " + self.cfg.service_key}
        async with self.http.post(self.cfg.supabase_url + "/rest/v1/rpc/" + name,
                                  json=payload, headers=headers, allow_redirects=False) as response:
            if not 200 <= response.status < 300:
                raise RuntimeError("Transfer database request failed (" + str(response.status) + ").")
            return await response.json()

    async def event(self, job: dict, worker_id: str, event: str, data: dict | None = None) -> dict:
        result = await self.rpc("strima_transfer_worker_event", {
            "p_job_id": job["id"], "p_worker_id": worker_id,
            "p_lease_token": job["lease_token"], "p_event": event, "p_data": data or {}
        })
        return result or {}

    async def ensure_running(self, job: dict, worker_id: str) -> None:
        result = await self.event(job, worker_id, "heartbeat")
        if result.get("desired_state") != "running" or self.stopping:
            raise Paused()

    def bunny_headers(self) -> dict:
        return {"AccessKey": self.cfg.bunny_key, "Accept": "application/json"}

    def tus_headers(self, video_id: str) -> dict:
        expires = int(time.time()) + 24 * 60 * 60
        return {"Tus-Resumable": "1.0.0", "AuthorizationExpire": str(expires),
                "AuthorizationSignature": tus_signature(self.cfg.library_id, self.cfg.bunny_key, expires, video_id),
                "LibraryId": str(self.cfg.library_id), "VideoId": video_id}

    async def check_connections(self) -> bool:
        try:
            async with self.http.get(self.cfg.gateway_url + "/health") as response:
                if response.status != 200:
                    return False
                gateway = await response.json()
                if not gateway.get("ok") or not gateway.get("channel_resolved") or int(gateway.get("channel_id", 0)) != self.cfg.channel_id:
                    return False
            async with self.http.get(f"{BUNNY}/library/{self.cfg.library_id}/videos",
                                     params={"page": 1, "itemsPerPage": 1},
                                     headers=self.bunny_headers(), allow_redirects=False) as response:
                return response.status == 200
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return False

    async def find_possible_duplicate(self, title: str) -> bool:
        if len(normalize_title(title)) < 4:
            raise ReviewRequired("Movie title is too short to check for an existing Bunny video.")
        page = 1
        # A 20-page cutoff stopped all new uploads once the library exceeded
        # 2,000 videos. Scan large libraries too, while retaining a hard guard
        # against a broken provider that never ends pagination.
        while page <= 1000:
            async with self.http.get(f"{BUNNY}/library/{self.cfg.library_id}/videos",
                    params={"page": page, "itemsPerPage": 100},
                    headers=self.bunny_headers(), allow_redirects=False) as response:
                if response.status != 200:
                    raise RuntimeError("Could not check the Bunny library for duplicates.")
                body = await response.json()
            items = body.get("items")
            if not isinstance(items, list):
                raise RuntimeError("Bunny returned an invalid video list.")
            if any(looks_like_duplicate(title, item.get("title", "")) for item in items):
                return True
            total = int(body.get("totalItems", len(items)))
            if page * 100 >= total or not items:
                return False
            page += 1
        raise ReviewRequired("Too many matching Bunny videos to check automatically.")

    def source_request(self, message_id: int, job: dict = None, worker_id: str = None):
        if not job or int(job["source_channel_id"]) == self.cfg.channel_id:
            return f"{self.cfg.gateway_url}/movie/{message_id}", {}, {}
        try:
            job_id = str(uuid.UUID(str(job["id"])))
            lease = str(uuid.UUID(str(job["lease_token"])))
        except (ValueError, KeyError, TypeError):
            raise ReviewRequired("The transfer lease is invalid.")
        if not worker_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,150}", worker_id):
            raise ReviewRequired("The transfer worker identity is invalid.")
        return (f"http://127.0.0.1:80/_internal/transfer-source/{job_id}",
                {"X-STRIMA-Worker": worker_id, "X-STRIMA-Lease": lease},
                {"allow_redirects": False})

    async def source_info(self, message_id: int, job: dict = None, worker_id: str = None) -> tuple[int, str, str]:
        url, source_headers, options = self.source_request(message_id, job, worker_id)
        async with self.http.head(url, headers=source_headers, **options) as response:
            if response.status != 200:
                raise RuntimeError("Telegram gateway could not open the source movie.")
            size = int(response.headers.get("Content-Length", "0"))
            etag = response.headers.get("ETag", "")
            mime = response.headers.get("Content-Type", "video/mp4").split(";")[0]
        if size <= 0 or not etag:
            # A CDN can omit origin headers on HEAD. Ask for one byte and use
            # Content-Range, which describes the original file length.
            async with self.http.get(url, headers={**source_headers, "Range": "bytes=0-0"}, **options) as response:
                if response.status not in (200, 206, 416):
                    raise RuntimeError("The Telegram source is temporarily unavailable.")
                match = re.fullmatch(r"bytes 0-0/(\d+)", response.headers.get("Content-Range", ""))
                if response.status != 206 or not match or len(await response.read()) != 1:
                    raise ReviewRequired("The Telegram source did not provide a reliable file size.")
                range_size = int(match.group(1))
                if size > 0 and size != range_size:
                    raise ReviewRequired("The Telegram source returned inconsistent file sizes.")
                size = range_size
                etag = response.headers.get("ETag", "") or etag
                mime = response.headers.get("Content-Type", mime).split(";")[0]
        if size <= 0:
            raise ReviewRequired("The Telegram source has an empty file.")
        if not etag:
            # Some CDNs strip ETag. Persist a fingerprint of the beginning and
            # end of the source and verify it again whenever a job resumes.
            digest = hashlib.sha256(f"{job['source_channel_id'] if job else self.cfg.channel_id}:{message_id}:{size}:".encode())
            ranges = [(0, min(size, 4096) - 1)]
            if size > 4096:
                ranges.append((max(0, size - 4096), size - 1))
            for start, end in ranges:
                async with self.http.get(url, headers={**source_headers, "Range": f"bytes={start}-{end}"}, **options) as response:
                    if response.status not in (200, 206, 416):
                        raise RuntimeError("The Telegram source is temporarily unavailable.")
                    if response.status != 206 or response.headers.get("Content-Range") != f"bytes {start}-{end}/{size}":
                        raise ReviewRequired("The Telegram source cannot be checked for safe resumption.")
                    sample = await response.read()
                    if len(sample) != end - start + 1:
                        raise ReviewRequired("The Telegram source returned an incomplete identity sample.")
                    digest.update(sample)
            etag = "sample-sha256:" + digest.hexdigest()
        return size, etag, mime

    async def source_chunk(self, message_id: int, start: int, end: int, size: int, etag: str,
                           job: dict = None, worker_id: str = None) -> bytes:
        url, source_headers, options = self.source_request(message_id, job, worker_id)
        async with self.http.get(url, headers={**source_headers, "Range": f"bytes={start}-{end}"}, **options) as response:
            if response.status not in (200, 206, 416):
                raise RuntimeError("The Telegram source is temporarily unavailable.")
            if response.status != 206 or (not etag.startswith("sample-sha256:") and response.headers.get("ETag") != etag):
                raise ReviewRequired("The Telegram source changed or did not support resuming.")
            if response.headers.get("Content-Range") != f"bytes {start}-{end}/{size}":
                raise ReviewRequired("The Telegram source returned an unexpected byte range.")
            data = await response.read()
        if len(data) != end - start + 1:
            raise RuntimeError("The Telegram source returned an incomplete chunk.")
        return data

    async def create_video(self, title: str) -> str:
        async with self.http.post(f"{BUNNY}/library/{self.cfg.library_id}/videos",
                                  json={"title": title}, headers=self.bunny_headers(), allow_redirects=False) as response:
            if response.status not in (200, 201):
                raise RuntimeError("Bunny could not create the video.")
            body = await response.json()
        guid = body.get("guid", "")
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", guid):
            raise ReviewRequired("Bunny did not return a valid video identifier.")
        return guid

    async def create_tus(self, video_id: str, title: str, mime: str, size: int) -> str:
        headers = self.tus_headers(video_id)
        encode = lambda value: base64.b64encode(value.encode()).decode()
        headers.update({"Upload-Length": str(size),
                        "Upload-Metadata": "filetype " + encode(mime) + ",title " + encode(title)})
        async with self.http.post(BUNNY + "/tusupload", headers=headers, allow_redirects=False) as response:
            if response.status != 201:
                raise RuntimeError("Bunny could not create the resumable upload.")
            location = response.headers.get("Location", "")
        return safe_tus_url(BUNNY + "/tusupload", location)

    async def tus_offset(self, url: str, video_id: str, size: int) -> int:
        async with self.http.head(url, headers=self.tus_headers(video_id), allow_redirects=False) as response:
            if response.status not in (200, 204):
                raise RuntimeError("Bunny could not resume the upload.")
            offset = int(response.headers.get("Upload-Offset", "-1"))
        if not 0 <= offset <= size:
            raise ReviewRequired("Bunny returned an invalid upload position.")
        return offset

    async def tus_patch(self, url: str, video_id: str, offset: int, data: bytes) -> int:
        headers = self.tus_headers(video_id)
        headers.update({"Upload-Offset": str(offset), "Content-Type": "application/offset+octet-stream"})
        async with self.http.patch(url, data=data, headers=headers, allow_redirects=False) as response:
            if response.status != 204:
                raise RuntimeError("A Bunny upload chunk did not complete.")
            new_offset = int(response.headers.get("Upload-Offset", "-1"))
        if new_offset != offset + len(data):
            raise RuntimeError("Bunny returned an unexpected upload position.")
        return new_offset

    async def wait_until_ready(self, job: dict, worker_id: str, video_id: str) -> None:
        while True:
            await self.ensure_running(job, worker_id)
            async with self.http.get(f"{BUNNY}/library/{self.cfg.library_id}/videos/{video_id}",
                                     headers=self.bunny_headers(), allow_redirects=False) as response:
                if response.status != 200:
                    raise RuntimeError("Could not read Bunny processing status.")
                video = await response.json()
            state = video.get("status")
            if state == 4:
                resolved = await self.rpc("strima_transfer_worker_playback_url", {
                    "p_job_id": job["id"], "p_worker_id": worker_id,
                    "p_lease_token": job["lease_token"]
                })
                playlist = resolved.get("playback_url") if isinstance(resolved, dict) else None
                if not isinstance(playlist, str):
                    raise RuntimeError("Could not get the Bunny playback address.")
                playlist = safe_playlist_url(playlist, self.cfg.playback_host, video_id)
                async with self.http.get(playlist, headers={"Range": "bytes=0-4095"},
                                         allow_redirects=False) as response:
                    if response.status not in (200, 206):
                        raise RuntimeError("Bunny playback is not ready yet.")
                    content = await response.content.read(4096)
                if not content.lstrip().startswith(b"#EXTM3U"):
                    raise ReviewRequired("The Bunny playback response is not an HLS playlist.")
                await self.event(job, worker_id, "verified")
                return
            if state in (5, 8):
                raise ReviewRequired("Bunny reported that processing or storage failed.")
            await asyncio.sleep(20)

    async def process(self, job: dict, worker_id: str) -> None:
        try:
            if int(job["destination_library_id"]) != self.cfg.library_id:
                raise ReviewRequired("The job belongs to a different Bunny library.")
            if int(job["source_channel_id"]) >= 0:
                raise ReviewRequired("The Telegram channel identifier is invalid.")
            video_id = job.get("bunny_video_id")
            if job.get("status") in ("processing", "verifying") and video_id:
                await self.wait_until_ready(job, worker_id, video_id)
                return
            await self.ensure_running(job, worker_id)
            message_id = int(job["source_message_id"])
            remote_channel = int(job["source_channel_id"]) != self.cfg.channel_id
            size, etag, mime = (await self.source_info(message_id, job=job, worker_id=worker_id)
                                if remote_channel else await self.source_info(message_id))
            await self.event(job, worker_id, "source", {"total_bytes": size, "etag": etag})
            if not video_id:
                if await self.find_possible_duplicate(job["title"]):
                    raise ReviewRequired("A possible matching video already exists in Bunny.")
                await self.ensure_running(job, worker_id)
                await self.event(job, worker_id, "begin_creation")
                video_id = await self.create_video(job["title"])
                await self.event(job, worker_id, "created", {"video_id": video_id})
            upload_url = job.get("tus_upload_url")
            if not upload_url:
                await self.ensure_running(job, worker_id)
                await self.event(job, worker_id, "begin_session")
                upload_url = await self.create_tus(video_id, job["title"], mime, size)
                await self.event(job, worker_id, "session", {"url": upload_url})
            else:
                upload_url = safe_tus_url(BUNNY + "/tusupload", upload_url)
            offset = await self.tus_offset(upload_url, video_id, size)
            await self.event(job, worker_id, "progress", {"transferred_bytes": offset})
            while offset < size:
                await self.ensure_running(job, worker_id)
                end = min(offset + CHUNK_SIZE, size) - 1
                data = (await self.source_chunk(message_id, offset, end, size, etag, job=job, worker_id=worker_id)
                        if remote_channel else await self.source_chunk(message_id, offset, end, size, etag))
                await self.ensure_running(job, worker_id)
                offset = await self.tus_patch(upload_url, video_id, offset, data)
                await self.event(job, worker_id, "progress", {"transferred_bytes": offset})
            await self.event(job, worker_id, "processing")
            await self.wait_until_ready(job, worker_id, video_id)
        except Paused:
            await self.event(job, worker_id, "release", {"message": "Paused by owner."})
        except ReviewRequired as error:
            await self.event(job, worker_id, "review", {"message": str(error)})
        except Exception as error:
            # Never record request URLs, credentials, or raw provider responses.
            LOG.warning("Transfer interrupted (%s); retrying when possible.", type(error).__name__)
            try:
                await self.event(job, worker_id, "retry", {"message": "Transfer interrupted; retry scheduled."})
            except Exception:
                LOG.warning("Could not update a transfer; its lease will expire.")

    async def slot(self, worker_id: str, index: int) -> None:
        while not self.stopping:
            try:
                if index > self.worker_limit:
                    await asyncio.sleep(IDLE_SECONDS)
                    continue
                ready = await self.check_connections()
                cfg = await self.rpc("strima_transfer_worker_heartbeat",
                                     {"p_worker_id": worker_id, "p_ready": ready})
                self.worker_limit = max(1, min(10, int(cfg.get("worker_count", 5))))
                if ready and cfg.get("desired_state") == "running":
                    job = await self.rpc("strima_transfer_worker_claim", {"p_worker_id": worker_id})
                    if job:
                        await self.process(job, worker_id)
                        continue
            except Exception as error:
                LOG.warning("Worker connection is unavailable (%s); retrying.", type(error).__name__)
            await asyncio.sleep(IDLE_SECONDS)


async def run() -> None:
    settings = Settings.from_environment()
    timeout = aiohttp.ClientTimeout(total=75, connect=15)
    async with aiohttp.ClientSession(timeout=timeout) as client:
        worker = Worker(settings, client)
        app = web.Application()
        async def health(_request):
            return web.json_response({"status": "running"})
        app.router.add_get("/health", health)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", settings.port).start()
        prefix = re.sub(r"[^a-zA-Z0-9_-]", "-", socket.gethostname())[:80] + "-" + uuid.uuid4().hex[:8]
        tasks = [asyncio.create_task(worker.slot(f"{prefix}-{index}", index)) for index in range(1, 11)]
        try:
            await asyncio.gather(*tasks)
        finally:
            worker.stopping = True
            for task in tasks:
                task.cancel()
            await runner.cleanup()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())

