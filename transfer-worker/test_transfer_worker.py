import asyncio
import unittest
from unittest.mock import AsyncMock

from transfer_worker import Settings, Worker, looks_like_duplicate, safe_tus_url, safe_playlist_url, ReviewRequired


def settings():
    return Settings("https://project.supabase.co", "test-service-key", "test-bunny-key", 719372,
                    "https://gateway.example", -100123, "vz-test.b-cdn.net")


def job(**changes):
    value = {"id": "job", "lease_token": "lease", "destination_library_id": 719372,
             "source_channel_id": -100123, "source_message_id": 42,
             "title": "Example Movie", "status": "claimed",
             "bunny_video_id": None, "tus_upload_url": None}
    value.update(changes)
    return value


class HelperTests(unittest.TestCase):
    def test_duplicate_matching_and_tus_host(self):
        self.assertTrue(looks_like_duplicate("Example Movie", "EXAMPLE MOVIE :: VJ JUNIOR"))
        self.assertFalse(looks_like_duplicate("Example Movie", "Different Movie"))
        self.assertEqual(safe_tus_url("https://video.bunnycdn.com/tusupload", "/tusupload/abc"),
                         "https://video.bunnycdn.com/tusupload/abc")
        with self.assertRaises(ReviewRequired):
            safe_tus_url("https://video.bunnycdn.com/tusupload", "https://evil.example/tusupload/abc")

    def test_playlist_accepts_only_our_video_on_our_host(self):
        video = "11111111-1111-4111-8111-111111111111"
        host = "vz-test.b-cdn.net"
        plain = f"https://{host}/{video}/playlist.m3u8"
        signed = (f"https://{host}/bcdn_token=HS256-example&expires=123"
                  f"&token_path=%2F{video}%2F/{video}/playlist.m3u8")
        self.assertEqual(safe_playlist_url(plain, host, video), plain)
        self.assertEqual(safe_playlist_url(signed, host, video), signed)
        for bad in (plain.replace(host, "evil.example"), plain + "?redirect=elsewhere",
                    plain.replace(video, "22222222-2222-4222-8222-222222222222")):
            with self.assertRaises(ReviewRequired):
                safe_playlist_url(bad, host, video)


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.worker = Worker(settings(), None)
        self.worker.event = AsyncMock(return_value={"desired_state": "running"})
        self.worker.ensure_running = AsyncMock()
        self.worker.source_info = AsyncMock(return_value=(8, '"etag"', "video/mp4"))
        self.worker.find_possible_duplicate = AsyncMock(return_value=False)
        self.worker.create_video = AsyncMock(return_value="11111111-1111-4111-8111-111111111111")
        self.worker.create_tus = AsyncMock(return_value="https://video.bunnycdn.com/tusupload/abc")
        self.worker.tus_offset = AsyncMock(return_value=0)
        self.worker.source_chunk = AsyncMock(return_value=b"12345678")
        self.worker.tus_patch = AsyncMock(return_value=8)
        self.worker.wait_until_ready = AsyncMock()

    async def test_new_upload_records_provider_steps_and_progress(self):
        await self.worker.process(job(), "worker-1")
        events = [call.args[2] for call in self.worker.event.await_args_list]
        self.assertEqual(events, ["source", "begin_creation", "created", "begin_session",
                                  "session", "progress", "progress", "processing"])
        self.worker.source_chunk.assert_awaited_once_with(42, 0, 7, 8, '"etag"')
        self.worker.wait_until_ready.assert_awaited_once()

    async def test_resume_uses_bunny_offset_without_creating_video(self):
        self.worker.tus_offset.return_value = 4
        self.worker.source_chunk.return_value = b"5678"
        await self.worker.process(job(bunny_video_id="11111111-1111-4111-8111-111111111111",
                                      tus_upload_url="https://video.bunnycdn.com/tusupload/abc"), "worker-1")
        self.worker.create_video.assert_not_awaited()
        self.worker.create_tus.assert_not_awaited()
        self.worker.source_chunk.assert_awaited_once_with(42, 4, 7, 8, '"etag"')
        self.worker.tus_patch.assert_awaited_once()

    async def test_possible_duplicate_is_sent_for_review(self):
        self.worker.find_possible_duplicate.return_value = True
        await self.worker.process(job(), "worker-1")
        self.worker.create_video.assert_not_awaited()
        self.assertEqual(self.worker.event.await_args_list[-1].args[2], "review")

    async def test_lost_video_creation_response_is_not_immediately_recreated(self):
        self.worker.create_video.side_effect = asyncio.TimeoutError()
        await self.worker.process(job(), "worker-1")
        events = [call.args[2] for call in self.worker.event.await_args_list]
        self.assertEqual(events[-2:], ["begin_creation", "retry"])
        self.worker.create_video.assert_awaited_once()

    async def test_wrong_channel_never_contacts_provider(self):
        await self.worker.process(job(source_channel_id=-999), "worker-1")
        self.worker.source_info.assert_not_awaited()
        self.worker.create_video.assert_not_awaited()
        self.assertEqual(self.worker.event.await_args_list[-1].args[2], "review")

    async def test_unexpected_io_error_is_scheduled_for_retry(self):
        self.worker.source_info.side_effect = OSError('unexpected temporary IO error')
        await self.worker.process(job(), 'worker-1')
        self.assertEqual(self.worker.event.await_args_list[-1].args[2], 'retry')
        self.worker.create_video.assert_not_awaited()

    async def test_temporary_source_error_is_scheduled_for_retry(self):
        self.worker.source_chunk.side_effect = RuntimeError('temporary gateway outage')
        await self.worker.process(job(bunny_video_id='11111111-1111-4111-8111-111111111111',
                                      tus_upload_url='https://video.bunnycdn.com/tusupload/abc'), 'worker-1')
        self.assertEqual(self.worker.event.await_args_list[-1].args[2], 'retry')


class FakeResponse:
    def __init__(self, status, headers=None, data=b""):
        self.status, self.headers, self.data = status, headers or {}, data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def read(self):
        return self.data


class FakeHTTP:
    def __init__(self):
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return FakeResponse(201, {"Location": "/tusupload/fixture"})

    def head(self, url, **kwargs):
        self.calls.append(("HEAD", url, kwargs))
        return FakeResponse(200, {"Upload-Offset": "4"})

    def patch(self, url, **kwargs):
        self.calls.append(("PATCH", url, kwargs))
        return FakeResponse(204, {"Upload-Offset": "8"})

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return FakeResponse(206, {"ETag": '"etag"', "Content-Range": "bytes 4-7/8"}, b"5678")


class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_temporary_gateway_response_is_retryable(self):
        class UnavailableHTTP(FakeHTTP):
            def get(self, url, **kwargs):
                return FakeResponse(503)

        worker = Worker(settings(), UnavailableHTTP())
        with self.assertRaises(RuntimeError):
            await worker.source_chunk(42, 4, 7, 8, '"etag"')

    async def test_duplicate_scan_reaches_beyond_2000_videos(self):
        class PageResponse(FakeResponse):
            def __init__(self, page):
                super().__init__(200)
                self.page = page

            async def json(self):
                title = 'Example Movie VJ Junior' if self.page == 21 else 'Other Title'
                return {'items': [{'title': title}], 'totalItems': 2100}

        class PagedHTTP(FakeHTTP):
            def get(self, url, **kwargs):
                self.calls.append(('GET', url, kwargs))
                return PageResponse(kwargs['params']['page'])

        http = PagedHTTP()
        self.assertTrue(await Worker(settings(), http).find_possible_duplicate('Example Movie'))
        self.assertEqual(len(http.calls), 21)

    async def test_ready_video_uses_worker_signed_playlist(self):
        class VideoResponse(FakeResponse):
            async def json(self):
                return {"status": 4}

        class PlaylistContent:
            async def read(self, _length):
                return b"#EXTM3U\n#EXT-X-STREAM-INF"

        class ReadyHTTP(FakeHTTP):
            def get(self, url, **kwargs):
                self.calls.append(("GET", url, kwargs))
                if url.startswith("https://video.bunnycdn.com/"):
                    return VideoResponse(200)
                result = FakeResponse(206)
                result.content = PlaylistContent()
                return result

        video = "11111111-1111-4111-8111-111111111111"
        signed = (f"https://vz-test.b-cdn.net/bcdn_token=HS256-example&expires=123"
                  f"&token_path=%2F{video}%2F/{video}/playlist.m3u8")
        http = ReadyHTTP()
        worker = Worker(settings(), http)
        worker.ensure_running = AsyncMock()
        worker.event = AsyncMock()
        worker.rpc = AsyncMock(return_value={"playback_url": signed})
        await worker.wait_until_ready(job(), "worker-1", video)
        self.assertEqual(http.calls[-1][1], signed)
        self.assertFalse(http.calls[-1][2]["allow_redirects"])
        self.assertEqual(worker.event.await_args_list[-1].args[2], "verified")

    async def test_source_without_head_metadata_uses_range_and_fingerprint(self):
        class HeaderlessHTTP(FakeHTTP):
            def head(self, url, **kwargs):
                return FakeResponse(200, {"Content-Length": "0", "Content-Type": "video/mp4"})

            def get(self, url, **kwargs):
                byte_range = kwargs["headers"]["Range"]
                if byte_range == "bytes=0-0":
                    return FakeResponse(206, {"Content-Range": "bytes 0-0/8"}, b"1")
                if byte_range == "bytes=0-7":
                    return FakeResponse(206, {"Content-Range": "bytes 0-7/8"}, b"12345678")
                return FakeResponse(206, {"Content-Range": "bytes 4-7/8"}, b"5678")

        worker = Worker(settings(), HeaderlessHTTP())
        size, identity, mime = await worker.source_info(42)
        self.assertEqual(size, 8)
        self.assertTrue(identity.startswith("sample-sha256:"))
        self.assertEqual(mime, "video/mp4")
        self.assertEqual(await worker.source_chunk(42, 4, 7, size, identity), b"5678")

    async def test_tus_request_headers_and_resume_offset(self):
        http = FakeHTTP()
        worker = Worker(settings(), http)
        video_id = "11111111-1111-4111-8111-111111111111"
        url = await worker.create_tus(video_id, "QA movie", "video/mp4", 8)
        self.assertEqual(url, "https://video.bunnycdn.com/tusupload/fixture")
        create_headers = http.calls[0][2]["headers"]
        self.assertEqual(create_headers["Upload-Length"], "8")
        self.assertEqual(create_headers["Tus-Resumable"], "1.0.0")
        self.assertEqual(create_headers["LibraryId"], "719372")
        self.assertEqual(create_headers["VideoId"], video_id)
        self.assertEqual(len(create_headers["AuthorizationSignature"]), 64)
        self.assertEqual(await worker.tus_offset(url, video_id, 8), 4)
        data = await worker.source_chunk(42, 4, 7, 8, '"etag"')
        self.assertEqual(await worker.tus_patch(url, video_id, 4, data), 8)
        self.assertEqual(http.calls[-1][2]["headers"]["Upload-Offset"], "4")
        self.assertEqual(http.calls[-1][2]["data"], b"5678")

    async def test_duplicate_check_compares_all_library_titles(self):
        class ListResponse(FakeResponse):
            async def json(self):
                return {"items": [{"title": "EXAMPLE MOVIE VJ JUNIOR"}], "totalItems": 1}

        class ListHTTP(FakeHTTP):
            def get(self, url, **kwargs):
                self.calls.append(("GET", url, kwargs))
                return ListResponse(200)

        http = ListHTTP()
        self.assertTrue(await Worker(settings(), http).find_possible_duplicate("Example Movie"))
        self.assertNotIn("search", http.calls[0][2]["params"])


if __name__ == "__main__":
    unittest.main()
