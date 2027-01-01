import time
import unittest
from unittest.mock import patch, AsyncMock
from fastapi.testclient import TestClient
from channel_gateway import create_app, BLOCK, Media

DATA = bytes(range(254))*3049
class Store:
    channels={"members":-1,"series":-2,"originals":-3}
    calls=0
    broken=False
    replace=False
    deny=False
    etag=None
    wrong=False
    async def authorize(self,path,expires,token):
        if self.deny: return None
        return dict(channel=-4 if self.wrong else self.channels[path.split('/')[3]],bytes=len(DATA),etag=self.etag)
    async def lookup(self,alias,mid):
        self.calls+=1
        return Media(None, 10 if self.calls>1 and self.replace else 9,len(DATA),"video/mp4",'x\r\nz.mp4')
    async def block_stream(self,media,offset):
        while offset<len(DATA):
            yield DATA[offset:offset+BLOCK]
            if self.broken:
                self.broken=False
                raise OSError("disconnected")
            offset+=BLOCK

class Tests(unittest.TestCase):
    def setUp(self):
        self.s=Store()
        self.c=TestClient(create_app(self.s))
        self.q="?token="+"0"*64+"&expires="+str(int(time.time())+120)
        self.path="/v2/download/originals/3"
    def test_bounds(self):
        for span,start,stop in (("0-0",0,1),("-28",len(DATA)-28,len(DATA)),("7-",7,len(DATA)),("523900-530000",523900,530001),("21-9999999999",21,len(DATA))):
            r=self.c.get(self.path+self.q,headers={"Range":"bytes="+span})
            self.assertEqual(r.status_code,206)
            self.assertEqual(r.content,DATA[start:stop])
            self.assertEqual(r.headers["X-Strima-File"],r.headers["ETag"])
            self.assertEqual(r.headers["Content-Range"],f"bytes {start}-{stop-1}/{len(DATA)}")
            self.assertTrue(r.headers["Content-Disposition"].startswith("attachment"))
            self.assertIn("no-store",r.headers["Cache-Control"])
    def test_origin_identity_for_sliced_playback_and_download(self):
        first=self.c.get("/v2/movie/originals/3"+self.q,headers={"Range":"bytes=0-31","Origin":"https://example.org"})
        identity=first.headers["X-Strima-File"]
        self.assertEqual(identity,f'"originals-3-9-{len(DATA)}"')
        self.assertIn("X-Strima-File",first.headers["Access-Control-Expose-Headers"])
        last=self.c.get(self.path+self.q,headers={"Range":"bytes=-32","If-Range":identity})
        self.assertEqual(last.status_code,206)
        self.assertEqual(last.headers["X-Strima-File"],identity)
        self.assertEqual(last.content,DATA[-32:])
        self.s.etag=identity
        self.s.replace=True
        self.assertEqual(self.c.get(self.path+self.q,headers={"Range":"bytes=1-20"}).status_code,409)
    def test_bad(self):
        for span in ("-","-0","9-1","1-2,3-4","99999999-","a-b"):
            self.assertEqual(self.c.get(self.path+self.q,headers={"Range":"bytes="+span}).status_code,416)
        self.assertEqual(self.c.get("/movie/3"+self.q).status_code,404)
        self.assertEqual(self.c.get("/hls-download/movie/3"+self.q).status_code,404)
        self.assertEqual(self.c.get(self.path).status_code,403)
        self.assertEqual(self.c.get(self.path+self.q+"&token=twice").status_code,403)
    def test_same_post_number(self):
        for a in self.s.channels:
            r=self.c.head("/v2/movie/"+a+"/3"+self.q)
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.headers["ETag"],f'"{a}-3-9-{len(DATA)}"')
            self.assertTrue(r.headers["Content-Disposition"].startswith("inline"))
        self.s.wrong=True
        self.assertEqual(self.c.get(self.path+self.q).status_code,403)
        self.s.deny=True
        self.assertEqual(self.c.get(self.path+self.q).status_code,403)
        self.assertEqual(self.s.calls,3)
    def test_resume_changed(self):
        self.assertEqual(self.c.get(self.path+self.q,headers={"Range":"bytes=2-","If-Range":"old"}).status_code,412)
        self.s.etag='"other"'
        self.assertEqual(self.c.get(self.path+self.q).status_code,409)
    def test_resume(self):
        self.s.broken=True
        with patch("channel_gateway.asyncio.sleep",new=AsyncMock()):
            self.assertEqual(self.c.get(self.path+self.q).content,DATA)
        self.assertEqual(self.s.calls,2)
    def test_changed_during_retry(self):
        self.s.broken=self.s.replace=True
        with patch("channel_gateway.asyncio.sleep",new=AsyncMock()), self.assertRaises(Exception) as error:
            self.c.get(self.path+self.q)
        self.assertIn("File changed",repr(error.exception))

class SetupTests(unittest.TestCase):
    def test_private_config(self):
        from sign_in import box_for, load_session
        settings={"TELEGRAM_API_ID":"998877","TELEGRAM_API_HASH":"a1"*16}
        self.assertIsNone(load_session(settings))
        self.assertIsNone(load_session({"TELEGRAM_SESSION":"do-not-use"}))
        settings["STRIMA_SESSION_BOX"]=box_for("998877","a1"*16).encrypt(b"test-only").decode()
        self.assertEqual(load_session(settings),"test-only")
        for changes in [dict(TELEGRAM_API_ID="22"),dict(TELEGRAM_API_HASH="b1"*16),dict(STRIMA_SESSION_BOX="broken")]:
            with self.assertRaisesRegex(RuntimeError, "private Telegram"):
                load_session({**settings,**changes})

    def test_waiting_for_owner(self):
        from channel_gateway import Telegram
        with patch.dict("os.environ", {}, clear=True), TestClient(create_app(Telegram())) as c:
            self.assertEqual(c.get('/live').status_code,204)
            self.assertEqual(c.get('/health').status_code,503)
            q="?token="+"0"*64+"&expires="+str(int(time.time())+90)
            self.assertEqual(c.get('/v2/download/originals/3'+q).status_code,503)
            for url in ['/','/sign_in','/login','/session','/docs','/openapi.json','/sign_in.py']:
                self.assertEqual(c.get(url).status_code,404)
                self.assertEqual(c.post(url).status_code,404)

    def test_no_login_from_pipeline(self):
        import asyncio
        from sign_in import login
        with patch("sys.stdin.isatty",return_value=False):
            with self.assertRaisesRegex(RuntimeError,"private interactive"):
                asyncio.run(login())
