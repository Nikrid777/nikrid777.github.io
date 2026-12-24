import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import core


class SafetyTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = stack.enter_context(tempfile.TemporaryDirectory())
        stack.callback(os.chdir, os.getcwd())
        os.chdir(folder)
        stack.enter_context(redirect_stdout(io.StringIO()))
        stack.enter_context(patch.dict(os.environ, GITHUB_ACTIONS="true"))
        self.files = {vid: {"path": vid, "public_url": "https://example.org/" + vid}
                      for vid in ("main", "old", "new")}
        self.tracks = [
            dict(id=i, videoId=v, source=source, liked=i == 1, image=f"covers/{v}.webp",
                 yadiskPath=v, yadiskPublicUrl=self.files[v]["public_url"])
            for i, v, source in [(1, "main", "playlist"), (2, "old", "wave")]
        ]
        self.original = json.dumps(self.tracks)
        core.PLAYLIST_JSON_PATH.write_text(self.original)
        core.LAST_ID_PATH.write_text("8")
        core.COVERS_DIR.mkdir()
        for track in self.tracks:
            Path(track["image"]).write_bytes(b"cover")
        self.state = dict(likeIds=[], dislikeIds=[], waveListenedIds=[])
        self.api = stack.enter_context(patch.object(core, "yadisk_request", return_value=(200, {"href": "https://example.org"})))
        stack.enter_context(patch.object(core.time, "sleep"))
        stack.enter_context(patch.object(core.urllib.request, "urlopen", side_effect=AssertionError("network")))
        stack.enter_context(patch.object(core, "WAVE_TARGET_COUNT", 1))
        self.mocks = {}
        for name, result in {
            "load_yadisk_token": "", "ensure_yadisk_folder": None,
            "fetch_existing_yadisk_files": self.files, "load_cloud_sync_state": self.state,
            "get_ytmusic_client": None, "read_music_likes": ([{"videoId": "main"}], False),
            "fetch_wave_200": [core.extract_track_meta({"videoId": "new"}, "wave")],
            "download_audio_robust": (None, False), "ensure_local_cover": "covers/new.webp",
        }.items():
            self.mocks[name] = stack.enter_context(patch.object(core, name, return_value=result))

    def run_reset(self):
        with patch.object(sys, "argv", ["core.py", "--reset-wave"]):
            core.main()

    def assert_unchanged(self):
        self.assertEqual(core.PLAYLIST_JSON_PATH.read_text(), self.original)
        self.assertFalse(core.PENDING_GIST.exists())
        self.assertTrue(Path("covers/old.webp").is_file())
        self.assertFalse(any(call.args[0] == "DELETE" for call in self.api.call_args_list))

    def test_audio_failure(self):
        self.files.pop("new")
        self.state["waveListenedIds"] = [2]
        with self.assertRaises(SystemExit):
            self.run_reset()
        self.mocks["download_audio_robust"].assert_called_once()
        self.assert_unchanged()

    def test_rejection_stops_queued_requests(self):
        self.files.pop("new")
        self.mocks["read_music_likes"].return_value = (
            [{"videoId": f"missing{i}"} for i in range(100)], False
        )
        def reject(*args, stop_event, **kwargs):
            stop_event.set()
            raise core.SessionRejected
        self.mocks["download_audio_robust"].side_effect = reject
        with patch.object(sys, "argv", ["core.py", "--workers", "1"]), self.assertRaisesRegex(SystemExit, "подтверждение"):
            core.main()
        self.mocks["download_audio_robust"].assert_called_once()
        self.assert_unchanged()

    def test_partial_reset(self):
        with patch.object(core, "WAVE_TARGET_COUNT", 200), self.assertRaises(SystemExit):
            self.run_reset()
        self.assert_unchanged()

    def test_link_failure(self):
        self.api.return_value = (404, {})
        with self.assertRaises(ValueError):
            self.run_reset()
        self.assert_unchanged()

    def test_success_keeps_old_files_and_defers_gist(self):
        self.run_reset()
        tracks = json.loads(core.PLAYLIST_JSON_PATH.read_text())
        self.assertEqual([(x["id"], x["videoId"]) for x in tracks], [(1, "main"), (9, "new")])
        self.assertTrue(Path("covers/old.webp").is_file())
        self.assertTrue(core.PENDING_GIST.exists())
        self.mocks["download_audio_robust"].assert_not_called()

    def test_promotion_before_reset(self):
        self.state.update(likeIds=[2], waveListenedIds=[2])
        self.run_reset()
        self.assertEqual(json.loads(core.PLAYLIST_JSON_PATH.read_text())[1]["source"], "playlist")

    def test_stale_pages(self):
        core.PENDING_GIST.write_text(json.dumps(self.state))
        with patch.object(core.urllib.request, "urlopen", side_effect=OSError), self.assertRaises(SystemExit):
            core.confirm_publication()
        self.mocks["load_cloud_sync_state"].assert_not_called()

    def test_changed_gist(self):
        core.SYNC_CONFIG_PATH.write_text(json.dumps(dict(token="fixture", gistId="123")))
        with self.assertRaises(RuntimeError):
            core.reconcile_like_buffer_in_gist(self.tracks, set(), set(), set(), {"likeIds": [1]})
        core.urllib.request.urlopen.assert_not_called()


class PlanningTests(unittest.TestCase):
    @patch("core.requests.get")
    def test_account_check(self, get):
        response = get.return_value
        response.is_redirect = True
        response.headers = {"Location": "https://accounts.google.com/ServiceLogin"}
        self.assertEqual(core.account_status("fixture"), "login_required")
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        response.is_redirect = False
        response.status_code = 200
        response.text = '{"LOGGED_IN":true}'
        self.assertEqual(core.account_status("fixture"), "signed_in")
        response.status_code = 403
        self.assertEqual(core.account_status("fixture"), "unknown")

    def test_full_library_wave_and_likes(self):
        wave = [dict(videoId=str(i), source="wave") for i in range(200)]
        likes = [dict(videoId=f"like{i}", source="playlist") for i in range(20)]
        files = {t["videoId"]: {"public_url": "https://example.org"} for t in wave}
        self.assertEqual(core.plan_batch(likes + wave, files, 50, 0, reset=True), wave + likes)
        self.assertEqual(core.plan_batch(likes + wave, files, 50, 50, reset=True), wave)
        with self.assertRaises(SystemExit):
            core.plan_batch(likes + wave, {}, 50, 0, reset=True)
        self.assertEqual(core.plan_batch(likes + wave, {}, 50, 48), likes[:2])

    def test_session_status_never_returns_values(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cookies.txt"
            self.assertIn("отсутствует", core.session_file_status(path))
            for expiry, expected in [(1, "истекли"), (0, "вход не подтверждён")]:
                path.write_text(f"#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t{expiry}\tname\tfixture")
                status = core.session_file_status(path)
                self.assertIn(expected, status)
                self.assertNotIn("fixture", status)


class InventoryTests(unittest.TestCase):
    def test_partial_listing(self):
        first = {"_embedded": {"total": 2, "items": [{"name": "a.webm", "path": "a", "size": 1}]}}
        with patch.object(core, "yadisk_request", side_effect=[(200, first), (503, {})]), self.assertRaises(RuntimeError):
            core.fetch_existing_yadisk_files("")
