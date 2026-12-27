import importlib.util
import pathlib
import sys
import types
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

DATA = b"telegram-original-video"
base = types.ModuleType("app")
guarded = types.ModuleType("movie_strict_async_app")
guarded.app = FastAPI()

@guarded.app.get("/movie/{message_id}")
async def movie(message_id: int):
    return {"message_id": message_id}

async def get_movie_message(message_id):
    media = types.SimpleNamespace(name="video.mp4", size=len(DATA), mime_type="video/mp4")
    return types.SimpleNamespace(id=message_id, file=media, media=object()), len(DATA)

def parse_range_header(value, size):
    if not value:
        return 0, size - 1, False
    left, right = value.removeprefix("bytes=").split("-")
    return int(left), int(right) if right else size - 1, True

def media_headers(message, size, start, end, partial):
    result = {
        "Content-Type": "video/mp4",
        "Content-Length": str(end - start + 1),
        "ETag": '"unchanged"',
        "Accept-Ranges": "bytes",
    }
    if partial:
        result["Content-Range"] = f"bytes {start}-{end}/{size}"
    return result

async def telegram_byte_stream(message, start, end):
    yield DATA[start:end + 1]

base.get_movie_message = get_movie_message
base.parse_range_header = parse_range_header
base.media_headers = media_headers
base.telegram_byte_stream = telegram_byte_stream
sys.modules["app"] = base
sys.modules["movie_strict_async_app"] = guarded
inventory = types.ModuleType("telegram_inventory")
transfer = types.ModuleType("transfer_source")
def install_inventory(app, base):
    @app.get("/test-inventory")
    def inventory_route(): return {"inventory": True}
def install_transfer_source(app, base):
    @app.get("/test-transfer")
    def transfer_route(): return {"transfer": True}
inventory.install_inventory = install_inventory
transfer.install_transfer_source = install_transfer_source
sys.modules["telegram_inventory"] = inventory
sys.modules["transfer_source"] = transfer
spec = importlib.util.spec_from_file_location("download_app_test", pathlib.Path(__file__).with_name("download_app.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
client = TestClient(module.app)

class GatewayRoutesTest(unittest.TestCase):
    def test_telegram_download_returns_original_bytes(self):
        response = client.get("/download/7")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, DATA)
        self.assertEqual(response.headers["x-strima-download"], "1")
        self.assertIn("attachment", response.headers["content-disposition"])

    def test_telegram_download_supports_resume_range(self):
        response = client.get("/download/7", headers={"Range": "bytes=2-6"})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.content, DATA[2:7])
        self.assertEqual(response.headers["content-range"], f"bytes 2-6/{len(DATA)}")

    def test_head_exposes_length_without_body(self):
        response = client.head("/download/7")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")
        self.assertEqual(response.headers["content-length"], str(len(DATA)))

    def test_playback_route_remains_and_converter_is_absent(self):
        self.assertEqual(client.get("/movie/7").json(), {"message_id": 7})
        self.assertEqual(client.get("/hls-download/movie/example.mp4").status_code, 404)

    def test_multichannel_routes_remain_registered(self):
        self.assertEqual(client.get("/test-inventory").json(), {"inventory": True})
        self.assertEqual(client.get("/test-transfer").json(), {"transfer": True})

if __name__ == "__main__":
    unittest.main()
