import asyncio
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import httpx
from fastapi import FastAPI

spec=importlib.util.spec_from_file_location('hls_download',Path(__file__).with_name('hls_download.py'))
hls=importlib.util.module_from_spec(spec);spec.loader.exec_module(hls)

class HLSTest(unittest.TestCase):
    def test_only_approved_bunny_playlists_are_accepted(self):
        good='https://vz-c52e2f69-1c6.b-cdn.net/16a64db7-2f95-4d9c-a6d1-3f5ca6127a43/playlist.m3u8'
        self.assertEqual(hls._approved_playlist(good),good)
        other=good.replace('vz-c52e2f69-1c6','vz-9f5ac1de-75e')
        custom='https://othienofelixmovies.b-cdn.net/movies/a-fall-from-grace-vj-junior/playlist.m3u8'
        for approved in [other,custom]: self.assertEqual(hls._approved_playlist(approved),approved)
        for bad in [good+'?key=1',good.replace('https://','http://'),good.replace('vz-c52e2f69-1c6.b-cdn.net','127.0.0.1'),good.replace('playlist.m3u8','video.mp4'),good.replace('/playlist','/../playlist'),custom.replace('/movies/','/private/'),custom.replace('othienofelixmovies.b-cdn.net','evil.example')]:
            self.assertIsNone(hls._approved_playlist(bad),bad)

    def test_remux_and_download_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); playlist=str(root/'master.m3u8'); movie=str(root/'result.mp4')
            subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','color=c=blue:s=320x180:r=24',
                '-f','lavfi','-i','sine=frequency=1000:sample_rate=44100','-t','3','-c:v','libx264',
                '-pix_fmt','yuv420p','-g','24','-c:a','aac','-f','hls','-hls_time','1',playlist],check=True)
            args=hls._ffmpeg_command(playlist,'aac','file,crypto,data')
            with open(movie,'wb') as out: subprocess.run(args,stdout=out,check=True)
            info=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_entries','stream=codec_name',
                '-of','json',movie]))
            self.assertEqual({s['codec_name'] for s in info['streams']},{'h264','aac'})
            app=FastAPI();hls.register_hls_downloads(app,SimpleNamespace())
            real_command=hls._ffmpeg_command
            async def inspect(_):return 'aac'
            async def request():
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                    return await client.get('/hls-download/movie/16a64db7-2f95-4d9c-a6d1-3f5ca6127a43.mp4')
            with patch.object(hls,'_lookup_source',return_value=(playlist,'A test movie')),\
                 patch.object(hls,'_inspect_source',side_effect=inspect),\
                 patch.object(hls,'_ffmpeg_command',side_effect=lambda src,audio:real_command(src,audio,'file,crypto,data')):
                response=asyncio.run(request())
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers['content-type'],'video/mp4')
            self.assertIn("A%20test%20movie.mp4",response.headers['content-disposition'])
            self.assertGreater(len(response.content),1000)
            self.assertIn(b'ftyp',response.content[:32])
            out=root/'route-result.mp4';out.write_bytes(response.content)
            probe=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_entries','stream=codec_name','-of','json',str(out)]))
            self.assertEqual({s['codec_name'] for s in probe['streams']},{'h264','aac'})

if __name__ == '__main__': unittest.main()
