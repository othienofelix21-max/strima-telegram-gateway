"""STRIMA secondary gateway. No bot, importer, queue or control-plane routes."""
import asyncio
from contextlib import asynccontextmanager, aclosing
from dataclasses import dataclass
import json
import os
import re
import time
from urllib.parse import quote

import httpx
from sign_in import load_session
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

BLOCK = 512 * 1024
ALIASES = ("members", "series", "originals")
NO_CACHE = {"Cache-Control": "private, no-store, no-transform", "CDN-Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff"}

def byte_range(header, size):
    if header is None:
        return 0, size - 1, False
    match = re.fullmatch(r"bytes=([0-9]{0,19})-([0-9]{0,19})", header.strip())
    def invalid():
        raise HTTPException(416, "Invalid range", headers={**NO_CACHE, "Content-Range": f"bytes */{size}"})
    if not match:
        invalid()
    left, right = match.groups()
    if not left:
        if not right or int(right) == 0:
            invalid()
        return max(0, size - int(right)), size - 1, True
    start = int(left)
    end = min(int(right), size - 1) if right else size - 1
    if start >= size or end < start:
        invalid()
    return start, end, True

@dataclass(frozen=True)
class Media:
    message: object
    id: int
    size: int
    mime: str
    name: str

class Telegram:
    client = None
    ready = False

    async def connect(self):
        session = load_session(os.environ)
        if session is None:
            # Sign-in is only possible in the operator's private console.
            return
        from telethon import TelegramClient, utils
        from telethon.sessions import StringSession
        channels = json.loads(os.environ["STRIMA_CHANNELS"])
        if (not channels or not set(channels).issubset(ALIASES) or
            not all(isinstance(v,int) and v < 0 for v in channels.values()) or
            len(set(channels.values())) != len(channels)):
            raise ValueError("Invalid channel configuration")
        self.client = TelegramClient(StringSession(session),
                                     int(os.environ["TELEGRAM_API_ID"]), os.environ["TELEGRAM_API_HASH"].strip(),
                                     receive_updates=False, flood_sleep_threshold=3, request_retries=2)
        await self.client.connect()
        if not await self.client.is_user_authorized():
            raise RuntimeError("Provide a separate authorized Telegram session")
        self.peers = {}
        # Resolve only configured channel IDs. Never select by display name.
        async for d in self.client.iter_dialogs():
            if d.id in channels.values() and utils.get_peer_id(d.input_entity) == d.id:
                self.peers[d.id] = d.input_entity
            if len(self.peers) == len(channels):
                break
        if len(self.peers) != len(channels):
            raise RuntimeError("Telegram channel access missing")
        self.channels = channels
        api = os.environ["STRIMA_SUPABASE_URL"].rstrip("/")
        if not re.fullmatch(r"https://[a-z0-9]+\.supabase\.co", api):
            raise ValueError("Invalid project endpoint")
        self.api = httpx.AsyncClient(base_url=api, timeout=8, headers={"apikey":os.environ["STRIMA_PUBLISHABLE_KEY"]})

        self.ready = True

    async def close(self):
        self.ready = False
        if hasattr(self, "api"):
            await self.api.aclose()
        if self.client is not None:
            await self.client.disconnect()

    async def authorize(self, path, expires, token):
        reply = await self.api.post("/rest/v1/rpc/strima_check_channel_ticket",
                                    json={"p_path":path,"p_expires":expires,"p_token":token})
        reply.raise_for_status()
        return reply.json()

    async def lookup(self, alias, mid):
        peer = self.peers[self.channels[alias]]
        msg = await self.client.get_messages(peer, ids=mid)
        if not msg or msg.id != mid or msg.chat_id != self.channels[alias] or not msg.document or not msg.file:
            raise HTTPException(404,"File unavailable")
        return Media(msg, msg.document.id, msg.file.size, msg.file.mime_type or "",
                     msg.file.name or f"strima-{alias}-{mid}.mp4")

    async def block_stream(self, media, offset):
        chunks = self.client.iter_download(media.message, offset=offset, request_size=BLOCK, chunk_size=BLOCK)
        try:
            async for data in chunks:
                yield data
        finally:
            await chunks.close()

async def read_bytes(store, alias, mid, media, start, end):
    pos, retries = start, 0
    while pos <= end:
        try:
            base = pos - pos % BLOCK
            async with aclosing(store.block_stream(media, base)) as stream:
                while pos <= end:
                    chunk = await asyncio.wait_for(anext(stream), 40)
                    data = bytes(chunk[pos-base : end-base+1])
                    if not data:
                        raise EOFError
                    pos += len(data)
                    base += len(chunk)
                    yield data
        except Exception as exc:
            # Never splice bytes from a replacement document after a retry.
            if retries >= 2 or getattr(exc, "seconds", 0) > 3:
                raise RuntimeError("Telegram stream interrupted") from None
            retries += 1
            await asyncio.sleep(max(retries, getattr(exc, "seconds", 0)))
            new = await asyncio.wait_for(store.lookup(alias, mid), 15)
            if (new.id, new.size) != (media.id, media.size):
                raise RuntimeError("File changed during download") from None
            media = new

def create_app(store):
    @asynccontextmanager
    async def life(app):
        try:
            await store.connect()
            yield
        finally:
            await store.close()
    app = FastAPI(lifespan=life, docs_url=None,redoc_url=None,openapi_url=None)
    app.add_middleware(CORSMiddleware, allow_origins=["*"],allow_methods=["GET","HEAD"],
                       allow_headers=["Range","If-Range"],expose_headers=["Content-Range","ETag","Content-Length","Content-Disposition","X-Strima-Source","X-Strima-File"])

    @app.get("/live")
    async def live():
        return Response(status_code=204,headers=NO_CACHE)

    @app.get("/health")
    async def health():
        return Response(status_code=204 if getattr(store,"ready",False) and store.client.is_connected() else 503,headers=NO_CACHE)

    @app.api_route("/v2/{kind}/{alias}/{message}",methods=["GET","HEAD"])
    async def serve(kind:str,alias:str,message:str,request:Request):
        if kind not in ("movie","download") or alias not in ALIASES or not re.fullmatch(r"[1-9][0-9]{0,9}",message):
            raise HTTPException(404)
        path = f"/v2/{kind}/{alias}/{message}"
        q = request.query_params
        token, ex = q.get("token",""), q.get("expires","")
        if (len(q.multi_items())!=2 or not re.fullmatch(r"[0-9a-f]{64}",token)
            or not re.fullmatch("[0-9]{10}",ex) or not time.time() < int(ex) <= time.time()+21660):
            raise HTTPException(403,"Authorization required",headers=NO_CACHE)
        if not getattr(store, "ready", True):
            raise HTTPException(503,"Source unavailable",headers=NO_CACHE)
        try:
            grant = await store.authorize(path,int(ex),token)
            if (not isinstance(grant,dict) or alias not in store.channels or
                grant.get("channel") != store.channels[alias] or not grant.get("bytes")):
                raise HTTPException(403,"Invalid authorization",headers=NO_CACHE)
            mid = int(message)
            media = await asyncio.wait_for(store.lookup(alias,mid),20)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503,"Source temporarily unavailable",headers={**NO_CACHE,"Retry-After":"10"}) from None
        if media.size != grant["bytes"] or media.size <= 0 or not re.fullmatch(r"video/[A-Za-z0-9.+-]+",media.mime):
            raise HTTPException(409,"Source has changed",headers=NO_CACHE)
        etag = f'"{alias}-{mid}-{media.id}-{media.size}"'
        if grant.get("etag") and grant["etag"] != etag:
            raise HTTPException(409,"File needs verification",headers=NO_CACHE)
        if request.headers.get("range") and request.headers.get("if-range",etag)!=etag:
            raise HTTPException(412,"Resume source has changed",headers=NO_CACHE)
        start,end,partial=byte_range(request.headers.get("range"),media.size)
        name=re.sub(r"[\x00-\x1f\x7f/\\]", "_", media.name)[:220]
        disposition="attachment" if kind=="download" else "inline"
        # Large-object delivery removes ETag on a sliced response. Forward
        # the same origin file version independently for the Studio verifier.
        headers={**NO_CACHE,"Content-Type":media.mime,"Accept-Ranges":"bytes","ETag":etag,
            "X-Strima-File":etag,
            "Content-Length":str(end-start+1),"X-Strima-Source":alias,
            "Content-Disposition":disposition+"; filename*=UTF-8''"+quote(name,safe="")}
        if partial:
            headers["Content-Range"]=f"bytes {start}-{end}/{media.size}"
        status=206 if partial else 200
        if request.method=="HEAD":
            return Response(status_code=status,headers=headers)
        source=read_bytes(store,alias,mid,media,start,end)
        try:
            first=await anext(source)
        except Exception:
            await source.aclose()
            raise HTTPException(503,"Retry transfer",headers={**NO_CACHE,"Retry-After":"8"}) from None
        async def body():
            async with aclosing(source):
                yield first
                async for data in source:
                    yield data
        return StreamingResponse(body(),status_code=status,headers=headers)
    return app

app=create_app(Telegram())
