"""Offline behavior checks. No recordings, external services or real credentials."""
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import build_opener, ProxyHandler, Request
import wave

import app


class LibraryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with patch.dict(os.environ, {"DISBAND_KEY": "", "OPENROUTER_API_KEY": ""}):
            self.lib = app.Library(Path(folder.name))
        self.addCleanup(self.lib.worker.shutdown)
        blocked = patch.object(app.OUTBOUND, "open", side_effect=AssertionError("network not expected"))
        blocked.start()
        self.addCleanup(blocked.stop)

    def fake_run(self, source, name, saved, on_submit):
        self.assertEqual(name, "audio.wav")
        on_submit({"id": "test-job"})
        return {k: "https://example.org/" + k for k in app.DISBAND_STEMS}

    @staticmethod
    def fake_download(url, target):
        target.write_bytes(b"fixture")

    def pipeline(self, mode):
        with patch.object(app.Disband, "run", side_effect=self.fake_run), patch.object(
            app.Disband, "download", side_effect=self.fake_download
        ):
            song_id = self.lib.add("personal-name.wav", mode, b"fixture")
            self.lib.worker.submit(lambda: None).result(timeout=5)
        return self.lib.read(song_id)

    def test_requires_splitter_key(self):
        with self.assertRaises(app.AppError):
            self.lib.add("a.wav", "stems", b"fixture")
        self.assertFalse(list(self.lib.root.iterdir()))

    def test_stems_only_works_without_transcription_key(self):
        self.lib.disband_key = "fixture"
        with patch.object(app, "transcribe") as stt:
            song = self.pipeline("stems")
            stt.assert_not_called()
        self.assertEqual(song["state"], "ready")
        self.assertEqual(song["tracks"], list(app.DISBAND_STEMS))
        self.assertEqual(song["words"], [])
        self.assertFalse(song["stem_urls"])

    def test_explicit_lyrics_mode(self):
        self.lib.disband_key = "fixture"
        with self.assertRaises(app.AppError):
            self.lib.add("a.wav", "ru", b"fixture")
        self.lib.router_key = "fixture"
        words = [{"text": "проверка", "start": 0.1, "end": 0.3}]
        with patch.object(app, "transcribe", return_value=words) as stt:
            song = self.pipeline("ru")
        self.assertEqual(stt.call_count, 1)
        self.assertEqual(stt.call_args.args[2], "ru")
        self.assertEqual(song["state"], "ready")
        self.assertEqual(song["words"], words)
        self.assertNotIn("split_job", app.public(song))
        self.assertNotIn("stem_urls", app.public(song))

    def test_silent_channel(self):
        data = {stem: {"silent": True} for stem in app.DISBAND_STEMS.values()}
        data["vocals"] = {"mp3": {"url": "https://example.org/track"}}
        result = app.Disband.stems({"stems": data})
        self.assertIsNone(result["drums"])
        self.assertEqual(result["vocals"], "https://example.org/track")

    def test_timing_validation(self):
        word = {"text": " test  ", "start": 3, "end": 4}
        other = {"text": " first ", "start": 1, "end": 2}
        self.assertEqual([w["text"] for w in app.clean_words([word, other])], ["first", "test"])
        for bad in (None, [{}], [dict(word, start=6)], [dict(word, end=float("nan"))]):
            with self.assertRaises(app.AppError):
                app.clean_words(bad)

    def test_incomplete_upload_is_not_resent(self):
        with patch.object(app, "exchange") as send:
            with self.assertRaises(app.AppError):
                app.Disband("fixture").run(None, "audio.wav", {"submitting": True}, None)
            send.assert_not_called()

    def test_demo_roundtrip(self):
        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        server.library = self.lib
        address = "http://127.0.0.1:%s" % server.server_port
        client = build_opener(ProxyHandler({}))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def request(path, data=None):
            req = Request(address + path, data=None if data is None else json.dumps(data).encode(),
                          headers={"Origin": address, "X-Karaoke-Client": "1"})
            with client.open(req, timeout=10) as res:
                self.assertEqual(res.status, 200)
                return res.read()

        self.assertIn(b'id="downloads"', request("/"))
        self.assertIn(b'id="stage-canvas"', request("/stage"))
        self.assertFalse(json.loads(request("/api/songs"))["connected"])
        path = "/api/songs/" + json.loads(request("/api/demo", {}))["id"]
        song = json.loads(request(path))
        self.assertEqual(song["state"], "ready")
        self.assertEqual(len(song["tracks"]), 4)
        for name in song["tracks"]:
            with wave.open(io.BytesIO(request(path + "/" + name)), "rb") as audio:
                self.assertEqual(audio.getnframes(), 13 * audio.getframerate())
        word = [{"text": "check", "start": 0, "end": 1}]
        self.assertEqual(json.loads(request(path + "/words", {"words": word}))["words"], word)


if __name__ == "__main__":
    unittest.main()
