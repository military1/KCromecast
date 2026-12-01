"""Behavior checks for receiver control, state and loopback authentication."""
import json
import threading
import time
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, ProxyHandler, build_opener
from http.server import ThreadingHTTPServer

from pychromecast.controllers.media import (
    CMD_SUPPORT_DISLIKE,
    CMD_SUPPORT_EDIT_TRACKS,
    CMD_SUPPORT_LIKE,
    CMD_SUPPORT_PAUSE,
    CMD_SUPPORT_PLAYBACK_RATE,
    CMD_SUPPORT_QUEUE_NEXT,
    CMD_SUPPORT_QUEUE_PREV,
    CMD_SUPPORT_QUEUE_REPEAT_ALL,
    CMD_SUPPORT_QUEUE_SHUFFLE,
    CMD_SUPPORT_SEEK,
    MediaStatus,
)
from kcromecast.service import (
    Device,
    Handler,
    Manager,
    MediaExtraController,
    StatusListener,
    media_snapshot,
    service_name,
)


def manager_with_device(state="PLAYING"):
    temporary = tempfile.TemporaryDirectory(prefix="kcromecast-test-")
    manager = Manager(Path(temporary.name), network=False, cache_dir=Path(temporary.name) / "artwork")
    manager.temporary = temporary
    status = MediaStatus()
    status.player_state = state
    status.duration = 200
    status.current_time = 25
    status.supported_media_commands = 1 | 2 | 64
    status.media_metadata = {"title": "Track", "artist": "Artist", "images": [
        {"url": "http://untrusted/image", "width": 2000},
        {"url": "https://example.com/cover.jpg", "width": 500}]}
    cast = Mock()
    cast.media_controller.status = status
    cast.status.volume_level, cast.status.volume_muted = .18, False
    device = Device("group", "Speakers", "Cast Group", True, cast, True, media_snapshot(status))
    manager.devices = {"group": device}
    return manager, cast, status


class ManagerTestCase(unittest.TestCase):
    def make_manager(self, state="PLAYING"):
        manager, cast, status = manager_with_device(state)
        self.addCleanup(manager.temporary.cleanup)
        self.addCleanup(manager.stop)
        return manager, cast, status


class ReceiverTests(ManagerTestCase):
    def test_stale_media_callback_cannot_update_a_new_connection(self):
        manager, cast, status = self.make_manager()
        manager.devices["group"].cast = Mock()
        status.media_metadata = {"title": "Stale track"}
        manager.update_media("group", status, cast)
        self.assertEqual(manager.snapshot()["devices"][0]["title"], "Track")

    def test_invalid_artwork_url_does_not_drop_the_track(self):
        _, _, status = self.make_manager()
        status.media_metadata = {"title": "Track", "images": [{"url": "https://[invalid"}, {"url": "https://user:password@example.com/image"}]}
        media = media_snapshot(status)
        self.assertEqual(media["title"], "Track")
        self.assertEqual(media["artwork_remote"], "")

    def test_timer_can_be_cancelled_after_its_receiver_disappears(self):
        manager, _, _ = self.make_manager()
        manager.command("group", "sleep", 30)
        manager.devices.clear()
        manager.command("group", "sleep", 0)
        self.assertEqual(manager.sleep.snapshot()["device"], "")

    def test_recovery_completes_when_old_disconnect_reports_join_timeout(self):
        manager, cast, _ = self.make_manager()
        manager.browser, manager.zc = Mock(), Mock()
        old_browser, old_zc = manager.browser, manager.zc
        cast.disconnect.side_effect = TimeoutError("join", 0)
        with patch("kcromecast.service.Zeroconf") as zeroconf, patch("kcromecast.service.CastBrowser") as browser:
            manager._recover()
            old_browser.stop_discovery.assert_called_once()
            old_zc.close.assert_called_once()
            browser.return_value.start_discovery.assert_called_once()
            self.assertIs(manager.zc, zeroconf.return_value)
            self.assertFalse(manager.recovering)

    def test_a_stale_network_connection_cannot_replace_the_current_device(self):
        manager, cast, _ = self.make_manager()
        old_device = manager.devices["group"]
        info = Mock(uuid="group", friendly_name="Group", model_name="Cast")
        with patch("kcromecast.service.pychromecast.get_chromecast_from_cast_info") as get_cast:
            get_cast.return_value.disconnect.side_effect = TimeoutError("join", 0)
            manager.connect(info, -1, None)
            self.assertIs(manager.devices["group"], old_device)
            get_cast.return_value.start.assert_not_called()

    def test_unusual_artwork_metadata_does_not_break_receiver_updates(self):
        _, _, status = self.make_manager()
        for images in [None, "invalid", [None, "invalid", {"url": None}], [{"url": "https://example.com/cover.jpg"}]]:
            status.media_metadata = {"title": "Still works", "images": images}
            self.assertEqual(media_snapshot(status)["title"], "Still works")

    def test_spotify_cast_session_recognizes_source_and_album_metadata(self):
        manager, cast, status = self.make_manager()
        status.media_metadata = {"metadataType": 3, "title": "A Spotify track",
                                 "artists": [{"name": "Artist A"}, {"name": "Artist B"}],
                                 "album": {"name": "Album"},
                                 "images": [{"url": "https://i.scdn.co/image/cover", "width": 640}]}
        receiver = Mock(volume_level=.18, volume_muted=False, display_name="Spotify")
        StatusListener(manager, "group").new_cast_status(receiver)
        snapshot = media_snapshot(status)
        self.assertEqual(manager.snapshot()["devices"][0]["service"], "spotify")
        self.assertEqual(snapshot["artist"], "Artist A, Artist B")
        self.assertEqual(snapshot["album"], "Album")
        self.assertTrue(snapshot["can_next"])
        self.assertEqual(service_name("YouTube Music"), "youtube_music")

    def test_pause_and_resume_use_existing_session(self):
        manager, cast, status = self.make_manager()
        manager.command("group", "toggle")
        cast.media_controller.pause.assert_called_once()
        status.player_state = "PAUSED"
        manager.command("group", "toggle")
        cast.media_controller.play.assert_called_once()
        cast.start_app.assert_not_called()
        cast.media_controller.play_media.assert_not_called()

    def test_seek_preserves_paused_state(self):
        manager, cast, status = self.make_manager("PAUSED")
        manager.command("group", "seek", 42)
        cast.media_controller.seek.assert_called_once_with(42, timeout=8)
        cast.media_controller.pause.assert_called_once()

    def test_relative_volume_starts_from_actual_receiver_value(self):
        manager, cast, status = self.make_manager()
        manager.command("group", "volume_delta", 2)
        self.assertAlmostEqual(cast.set_volume.call_args.args[0], .20)

    def test_unsupported_previous_does_not_send_a_command(self):
        manager, cast, status = self.make_manager()
        with self.assertRaises(ValueError):
            manager.command("group", "previous")
        cast.media_controller.queue_prev.assert_not_called()

    def test_invalid_and_nonfinite_values_are_rejected(self):
        manager, cast, status = self.make_manager()
        for value in [101, -1, "invalid", float("nan"), float("inf")]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                manager.command("group", "volume", value)
        cast.set_volume.assert_not_called()

    def test_sleep_timer_is_bound_to_selected_device_and_cancellable(self):
        manager, cast, status = self.make_manager()
        manager.command("group", "sleep", 15)
        snapshot = manager.snapshot()
        self.assertEqual(snapshot["sleep"]["device"], "group")
        self.assertGreater(snapshot["sleep"]["remaining"], 890)
        manager.command("group", "sleep", 0)
        self.assertEqual(manager.snapshot()["sleep"]["remaining"], 0)
        cast.media_controller.pause.assert_not_called()

    def test_expired_timer_pauses_once_and_clears_itself(self):
        manager, cast, status = self.make_manager()
        manager.sleep.data = {"device": "group", "deadline": time.time() - 1, "minutes": 1, "fade_seconds": 0}
        manager.sleep.start()
        try:
            deadline = time.monotonic() + 2
            while not cast.media_controller.pause.called and time.monotonic() < deadline:
                time.sleep(.02)
            cast.media_controller.pause.assert_called_once()
            self.assertEqual(manager.snapshot()["sleep"]["remaining"], 0)
            self.assertEqual(manager.sleep.snapshot()["device"], "")
        finally:
            manager.sleep.stop()

    def test_snapshot_does_not_expose_receiver_secrets_or_unsafe_artwork(self):
        manager, cast, status = self.make_manager()
        status.content_id = "dQw4w9WgXcQ"
        status.idle_reason = "ERROR"
        status.media_session_id = 42
        normalized = media_snapshot(status)
        self.assertEqual(normalized["artwork_remote"], "https://example.com/cover.jpg")
        self.assertNotIn("session_id", normalized)
        self.assertNotIn("content_id", normalized)
        self.assertNotIn("idle_reason", normalized)
        manager.update_media("group", status, cast)
        device_snap = manager.snapshot()["devices"][0]
        self.assertNotIn("session_id", device_snap)
        self.assertNotIn("content_id", device_snap)
        self.assertNotIn("idle_reason", device_snap)

    def test_disconnected_receiver_rejects_commands(self):
        manager, cast, status = self.make_manager()
        manager.devices["group"].connected = False
        with self.assertRaises(ValueError):
            manager.command("group", "toggle")
        cast.media_controller.pause.assert_not_called()

    def test_youtube_track_url_and_rating_routing(self):
        manager, cast, status = self.make_manager()
        status.content_id = "dQw4w9WgXcQ"
        status.supported_media_commands = CMD_SUPPORT_PAUSE | CMD_SUPPORT_SEEK | CMD_SUPPORT_QUEUE_NEXT | CMD_SUPPORT_LIKE | CMD_SUPPORT_DISLIKE
        receiver = Mock(volume_level=.2, volume_muted=False, display_name="YouTube Music", app_id="2DB7CC49")
        StatusListener(manager, "group", cast).new_cast_status(receiver)
        manager.update_media("group", status, cast)

        # Without YouTube OAuth connected
        dev = manager.snapshot()["devices"][0]
        self.assertEqual(dev["track_url"], "https://music.youtube.com/watch?v=dQw4w9WgXcQ")
        self.assertTrue(dev["can_like"])
        self.assertTrue(dev["can_dislike"])
        self.assertTrue(dev["rating_needs_auth"])
        self.assertEqual(dev["rating"], "")
        self.assertEqual(dev["diagnostics"]["app_id"], "2DB7CC49")
        self.assertIn("like", dev["diagnostics"]["supported_commands"])
        with self.assertRaises(ValueError):
            manager.command("group", "rate", "like")

        # With YouTube OAuth connected
        yt = Mock()
        yt.is_connected.return_value = True
        yt.get_rating.return_value = "like"
        yt.public_state.return_value = {"connected": True, "configured": True, "error": ""}
        manager.youtube = yt
        snap = manager.snapshot()
        self.assertTrue(snap["youtube"]["connected"])
        dev = snap["devices"][0]
        self.assertFalse(dev["rating_needs_auth"])
        self.assertEqual(dev["rating"], "like")
        manager.command("group", "rate", "dislike")
        yt.rate.assert_called_once_with("dQw4w9WgXcQ", "dislike")

    def test_non_youtube_caf_rating_sends_user_action(self):
        manager, cast, status = self.make_manager()
        status.media_session_id = 7
        status.supported_media_commands = CMD_SUPPORT_PAUSE | CMD_SUPPORT_LIKE | CMD_SUPPORT_DISLIKE
        receiver = Mock(volume_level=.2, volume_muted=False, display_name="Plex", app_id="9AC194DC")
        StatusListener(manager, "group", cast).new_cast_status(receiver)
        manager.update_media("group", status, cast)

        dev = manager.snapshot()["devices"][0]
        self.assertTrue(dev["can_like"])
        self.assertTrue(dev["can_dislike"])
        self.assertFalse(dev["rating_needs_auth"])

        manager.command("group", "rate", "like")
        cast.media_controller.send_message.assert_called_with(
            {"type": "USER_ACTION", "userAction": "LIKE", "clear": False, "mediaSessionId": 7},
            inc_session_id=True,
        )
        self.assertEqual(manager.snapshot()["devices"][0]["rating"], "like")

        manager.command("group", "rate", "none")
        cast.media_controller.send_message.assert_called_with(
            {"type": "USER_ACTION", "userAction": "LIKE", "clear": True, "mediaSessionId": 7},
            inc_session_id=True,
        )
        self.assertEqual(manager.snapshot()["devices"][0]["rating"], "")

    def test_seek_delta_clamps_and_preserves_paused_state(self):
        manager, cast, status = self.make_manager("PAUSED")
        status.current_time = 5
        status.duration = 200
        manager.command("group", "seek_delta", -15)
        cast.media_controller.seek.assert_called_with(0.0, timeout=8)
        cast.media_controller.pause.assert_called_once()

        status.player_state = "PLAYING"
        status.current_time = 195
        cast.media_controller.pause.reset_mock()
        manager.command("group", "seek_delta", 15)
        cast.media_controller.seek.assert_called_with(200.0, timeout=8)
        cast.media_controller.pause.assert_not_called()

        with self.assertRaises(ValueError):
            manager.command("group", "seek_delta", 45)

    def test_playback_rate_shuffle_repeat_and_tracks_commands(self):
        manager, cast, status = self.make_manager()
        status.media_session_id = 9
        status.supported_media_commands = (
            CMD_SUPPORT_PAUSE
            | CMD_SUPPORT_PLAYBACK_RATE
            | CMD_SUPPORT_QUEUE_SHUFFLE
            | CMD_SUPPORT_QUEUE_REPEAT_ALL
            | CMD_SUPPORT_EDIT_TRACKS
        )
        status.subtitle_tracks = [
            {"trackId": 1, "type": "AUDIO", "name": "English", "language": "en"},
            {"trackId": 2, "type": "AUDIO", "name": "Russian", "language": "ru"},
            {"trackId": 10, "type": "TEXT", "name": "English CC", "language": "en"},
            {"trackId": 11, "type": "TEXT", "name": "Russian", "language": "ru"},
        ]
        status.current_subtitle_tracks = [1, 10]
        manager.update_media("group", status, cast)

        manager.command("group", "playback_rate", 1.5)
        cast.media_controller.set_playback_rate.assert_called_once_with(1.5, timeout=8)
        with self.assertRaises(ValueError):
            manager.command("group", "playback_rate", 3.0)

        manager.command("group", "shuffle", True)
        cast.media_controller.send_message.assert_called_with(
            {"type": "QUEUE_UPDATE", "shuffle": True, "mediaSessionId": 9},
            inc_session_id=True,
        )
        self.assertTrue(manager.snapshot()["devices"][0]["shuffle"])

        manager.command("group", "repeat", "track")
        cast.media_controller.send_message.assert_called_with(
            {"type": "QUEUE_UPDATE", "repeatMode": "REPEAT_SINGLE", "mediaSessionId": 9},
            inc_session_id=True,
        )
        self.assertEqual(manager.snapshot()["devices"][0]["repeat"], "track")

        # Switching subtitle preserves currently active audio track (1)
        manager.command("group", "tracks", {"subtitle": 11})
        cast.media_controller.send_message.assert_called_with(
            {"type": "EDIT_TRACKS_INFO", "activeTrackIds": [1, 11], "mediaSessionId": 9},
            inc_session_id=True,
        )
        # Disabling subtitle preserves audio track (1)
        manager.command("group", "tracks", {"subtitle": None})
        cast.media_controller.send_message.assert_called_with(
            {"type": "EDIT_TRACKS_INFO", "activeTrackIds": [1], "mediaSessionId": 9},
            inc_session_id=True,
        )
        # Invalid audio track ID (11 is TEXT, not AUDIO) is rejected
        with self.assertRaises(ValueError):
            manager.command("group", "tracks", {"audio": 11})

    def test_recover_nudges_active_or_reconnects_when_disconnected(self):
        manager, cast, status = self.make_manager("PLAYING")
        status.current_time = 25
        manager.command("group", "recover")
        cast.media_controller.update_status.assert_called_once()
        cast.media_controller.seek.assert_called_once_with(24.0, timeout=8)
        cast.media_controller.play.assert_called_once_with(timeout=8)

        # Without seek support -> play only
        cast.media_controller.reset_mock()
        status.supported_media_commands = CMD_SUPPORT_PAUSE
        manager.command("group", "recover")
        cast.media_controller.update_status.assert_called_once()
        cast.media_controller.seek.assert_not_called()
        cast.media_controller.play.assert_called_once_with(timeout=8)

        # Disconnected -> manager.reconnect()
        manager.devices["group"].connected = False
        manager.reconnect = Mock()
        manager.command("group", "recover")
        manager.reconnect.assert_called_once()

    def test_sleep_end_of_track_triggers_pause_on_track_change(self):
        manager, cast, status = self.make_manager("PLAYING")
        manager.update_media("group", status, cast)
        manager.sleep.start()
        try:
            manager.command("group", "sleep", {"mode": "end_of_track", "fade_seconds": 0})
            self.assertEqual(manager.snapshot()["sleep"]["mode"], "end_of_track")
            status.media_metadata = {"title": "Next Track", "artist": "Artist"}
            manager.update_media("group", status, cast)
            deadline = time.monotonic() + 2
            while not cast.media_controller.pause.called and time.monotonic() < deadline:
                time.sleep(.02)
            cast.media_controller.pause.assert_called_once()
        finally:
            manager.sleep.stop()

    def test_preferences_persistence_sorting_and_follow_active(self):
        manager, cast_a, status_a = self.make_manager("PAUSED")
        status_b = MediaStatus()
        status_b.player_state, status_b.duration, status_b.current_time = "IDLE", 180, 0
        status_b.media_metadata = {"title": "Kitchen Song"}
        cast_b = Mock()
        cast_b.media_controller.status = status_b
        cast_b.status.volume_level, cast_b.status.volume_muted = .3, False
        manager.devices["kitchen"] = Device("kitchen", "Kitchen", "Speaker", False, cast_b, True, media_snapshot(status_b))
        manager.select("group")

        manager.update_preferences({"pin": "kitchen", "hide": "group", "follow_active": True})
        snap = manager.snapshot()
        self.assertEqual(snap["devices"][0]["id"], "kitchen")  # Pinned sorts first!
        self.assertTrue(snap["devices"][0]["pinned"])
        self.assertTrue(snap["devices"][1]["hidden"])
        self.assertTrue(snap["preferences"]["follow_active"])

        # Persisted across restart (new Manager reading same state_dir)
        reloaded = Manager(manager.state_dir, network=False, cache_dir=manager.state_dir / "artwork")
        self.addCleanup(reloaded.stop)
        self.assertEqual(reloaded.selected, "group")
        self.assertEqual(reloaded.prefs_pinned, ["kitchen"])
        self.assertEqual(reloaded.prefs_hidden, ["group"])
        self.assertTrue(reloaded.prefs_follow_active)

        # Follow active switches when unhidden kitchen transitions to PLAYING while group is PAUSED
        status_b.player_state = "PLAYING"
        manager.update_media("kitchen", status_b, cast_b)
        self.assertEqual(manager.selected, "kitchen")

        # Does NOT switch to a hidden device when it starts playing
        status_b.player_state = "PAUSED"
        manager.update_media("kitchen", status_b, cast_b)
        status_a.player_state = "PLAYING"
        manager.update_media("group", status_a, cast_a)
        self.assertEqual(manager.selected, "kitchen")

    def test_media_extra_controller_and_queue_sources_and_jump(self):
        manager, cast, status = self.make_manager("PLAYING")
        status.media_session_id = 5
        extra = MediaExtraController(manager, "group", cast)
        extra.receive_message(None, {
            "type": "MEDIA_STATUS",
            "status": [{
                "repeatMode": "REPEAT_ALL_AND_SHUFFLE",
                "currentItemId": 102,
                "userActionStates": [{"userAction": "LIKE"}],
                "items": [
                    {"itemId": 101, "media": {"duration": 180, "metadata": {"title": "First", "artist": "A"}}},
                    {"itemId": 102, "media": {"duration": 210, "metadata": {"title": "Second", "artist": "B"}}},
                ],
            }],
        })
        dev = manager.snapshot()["devices"][0]
        self.assertTrue(dev["shuffle"])
        self.assertEqual(dev["repeat"], "context")

        queue = manager.queue("group")
        self.assertTrue(queue["supported"])
        self.assertEqual(queue["current_index"], 1)
        self.assertEqual([i["id"] for i in queue["items"]], [101, 102])

        manager.command("group", "queue_jump", 101)
        cast.media_controller.send_message.assert_called_with(
            {"type": "QUEUE_UPDATE", "currentItemId": 101, "mediaSessionId": 5},
            inc_session_id=True,
        )

        # Fallback: Cast INVALID_REQUEST -> YouTube playlistItems
        extra.channel_disconnected()
        status.content_id = "dQw4w9WgXcQ"
        status.media_custom_data = {"listId": "PLtest123456"}
        StatusListener(manager, "group", cast).new_cast_status(
            Mock(volume_level=.2, volume_muted=False, display_name="YouTube Music", app_id="2DB7CC49")
        )
        manager.update_media("group", status, cast)
        cast.media_controller.send_message.return_value = {"type": "INVALID_REQUEST"}
        yt = Mock()
        yt.is_connected.return_value = True
        yt.queue_for_playlist.return_value = [
            {"id": "dQw4w9WgXcQ", "title": "Track", "artist": "Artist", "album": "", "duration": 200.0, "current": False, "url": "https://music.youtube.com/watch?v=dQw4w9WgXcQ"},
        ]
        manager.youtube = yt
        yt_queue = manager.queue("group")
        self.assertTrue(yt_queue["supported"])
        self.assertEqual(yt_queue["current_index"], 0)
        self.assertTrue(yt_queue["items"][0]["current"])
        yt.queue_for_playlist.assert_called_once_with("PLtest123456", limit=25, video_id="dQw4w9WgXcQ")


class APITests(ManagerTestCase):
    def setUp(self):
        self.manager, _, _ = self.make_manager()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.manager, self.server.token = self.manager, "test-token"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = build_opener(ProxyHandler({}))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def test_requests_require_authorization(self):
        with self.assertRaises(HTTPError) as error:
            self.opener.open(self.url + "/v1/state")
        self.assertEqual(error.exception.code, 403)
        error.exception.close()
        request = Request(self.url + "/v1/state", headers={"Authorization": "Bearer test-token"})
        with self.opener.open(request) as response:
            self.assertEqual(json.load(response)["devices"][0]["id"], "group")

    def test_browser_rebinding_host_is_rejected_even_with_token(self):
        request = Request(self.url + "/v1/state", headers={"Authorization": "Bearer test-token", "Host": "example.com"})
        with self.assertRaises(HTTPError) as error:
            self.opener.open(request)
        self.assertEqual(error.exception.code, 403)
        error.exception.close()

    def test_malformed_command_does_not_crash_service(self):
        request = Request(self.url + "/v1/command", data=b"[invalid", headers={"Authorization": "Bearer test-token"})
        with self.assertRaises(HTTPError) as error:
            self.opener.open(request)
        self.assertEqual(error.exception.code, 400)
        error.exception.close()

    def test_preferences_queue_and_youtube_endpoints(self):
        # POST /v1/preferences
        pref_req = Request(
            self.url + "/v1/preferences",
            data=json.dumps({"pin": "group", "follow_active": True}).encode(),
            headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"},
        )
        with self.opener.open(pref_req) as response:
            body = json.load(response)
            self.assertEqual(body["preferences"]["pinned"], ["group"])
            self.assertTrue(body["preferences"]["follow_active"])

        # GET /v1/queue?device=group
        q_req = Request(self.url + "/v1/queue?device=group", headers={"Authorization": "Bearer test-token"})
        with self.opener.open(q_req) as response:
            q_body = json.load(response)
            self.assertIn("supported", q_body)
            self.assertIn("items", q_body)

        # YouTube OAuth endpoints + callback
        yt = Mock()
        yt.start_auth.return_value = "https://accounts.google.com/o/oauth2/v2/auth?state=abc"
        yt.finish_auth.return_value = (True, "Connected")
        yt.public_state.return_value = {"connected": False, "configured": True, "error": ""}
        self.manager.youtube = yt

        auth_req = Request(
            self.url + "/v1/youtube/authorize",
            data=json.dumps({"client_id": "client-123", "client_secret": "sec-456"}).encode(),
            headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"},
        )
        with self.opener.open(auth_req) as response:
            auth_body = json.load(response)
            self.assertEqual(auth_body, {"ok": True, "url": "https://accounts.google.com/o/oauth2/v2/auth?state=abc"})
        yt.start_auth.assert_called_once_with("client-123", "sec-456")

        # Callback rejects wrong Host header
        bad_cb = Request(self.url + "/youtube/callback?code=xyz&state=abc", headers={"Host": "evil.example"})
        with self.assertRaises(HTTPError) as error:
            self.opener.open(bad_cb)
        self.assertEqual(error.exception.code, 403)
        error.exception.close()

        # Callback succeeds on loopback Host
        with self.opener.open(self.url + "/youtube/callback?code=xyz&state=abc") as response:
            self.assertEqual(response.status, 200)
        yt.finish_auth.assert_called_once_with("xyz", "abc")

        # Disconnect
        disc_req = Request(
            self.url + "/v1/youtube/disconnect",
            data=b"{}",
            headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"},
        )
        with self.opener.open(disc_req) as response:
            self.assertEqual(json.load(response), {"ok": True})
        yt.disconnect.assert_called_once()

    def test_youtube_browser_import_and_refresh_endpoints(self):
        yt = Mock()
        browsers = [{"id": "chrome:Default", "browser": "Google Chrome", "profile": "Default", "has_session": True}]
        yt.detect_browsers.return_value = browsers
        yt.public_state.return_value = {
            "connected": False,
            "configured": False,
            "mode": "",
            "browser": "",
            "account": "",
            "browsers": browsers,
            "error": "",
        }
        self.manager.youtube = yt

        # POST /v1/youtube/refresh_browsers
        ref_req = Request(
            self.url + "/v1/youtube/refresh_browsers",
            data=b"{}",
            headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"},
        )
        with self.opener.open(ref_req) as response:
            ref_body = json.load(response)
            self.assertTrue(ref_body["ok"])
            self.assertEqual(ref_body["youtube"]["browsers"], browsers)
        yt.detect_browsers.assert_called_once_with(force=True)

        # POST /v1/youtube/import_browser with explicit browser
        yt.public_state.return_value = {
            "connected": True,
            "configured": True,
            "mode": "browser",
            "browser": "Google Chrome",
            "account": "Listener",
            "browsers": browsers,
            "error": "",
        }
        imp_req = Request(
            self.url + "/v1/youtube/import_browser",
            data=json.dumps({"browser": "chrome:Default"}).encode(),
            headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"},
        )
        with self.opener.open(imp_req) as response:
            imp_body = json.load(response)
            self.assertTrue(imp_body["ok"])
            self.assertEqual(imp_body["youtube"]["mode"], "browser")
            self.assertEqual(imp_body["youtube"]["account"], "Listener")
        yt.connect_from_browser.assert_called_once_with("chrome:Default")

        # POST /v1/youtube/import_browser with {} auto-picks browser (None)
        yt.connect_from_browser.reset_mock()
        auto_req = Request(
            self.url + "/v1/youtube/import_browser",
            data=b"{}",
            headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"},
        )
        with self.opener.open(auto_req) as response:
            self.assertTrue(json.load(response)["ok"])
        yt.connect_from_browser.assert_called_once_with(None)

        # Error from connect_from_browser returns 400 with clean error message
        yt.connect_from_browser.side_effect = ValueError("Sign in to YouTube Music in your browser first.")
        fail_req = Request(
            self.url + "/v1/youtube/import_browser",
            data=b"{}",
            headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"},
        )
        with self.assertRaises(HTTPError) as error:
            self.opener.open(fail_req)
        self.assertEqual(error.exception.code, 400)
        self.assertIn("Sign in", json.load(error.exception)["error"])
        error.exception.close()


if __name__ == "__main__":
    unittest.main()
