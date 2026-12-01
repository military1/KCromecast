import hashlib
import base64
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit, parse_qs

from kcromecast.spotify import SpotifyConnect


class SpotifyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.client = SpotifyConnect(Path(temporary.name), Mock(), Mock())
        self.addCleanup(self.client.stop)
        self.client_id = "a" * 32

    def authorize(self):
        url = self.client.authorize(self.client_id, "ru")
        return parse_qs(urlsplit(url).query)

    def test_pkce_url_has_matching_challenge_and_minimal_scopes(self):
        query = self.authorize()
        digest = hashlib.sha256(self.client.pending["verifier"].encode()).digest()
        self.assertEqual(query["code_challenge"], [base64.urlsafe_b64encode(digest).decode().rstrip("=")])
        self.assertEqual(query["redirect_uri"], ["http://127.0.0.1:17844/spotify/callback"])
        self.assertNotIn("client_secret", query)
        self.assertEqual(
            set(query["scope"][0].split()),
            {
                "user-read-playback-state",
                "user-modify-playback-state",
                "user-library-read",
                "user-library-modify",
            },
        )

    @patch("kcromecast.spotify.requests.Session.post")
    def test_callback_is_single_use_and_secrets_stay_out_of_state(self, post):
        query = self.authorize()
        post.return_value.json.return_value = {"access_token": "secret-access", "refresh_token": "secret-refresh", "expires_in": 3600}
        callback = {"state": query["state"], "code": ["code"]}
        self.assertEqual(self.client.callback(callback), "ru")
        self.assertTrue(self.client.public_state()["connected"])
        self.assertNotIn("secret-", json.dumps(self.client.public_state()))
        self.assertEqual(self.client.path.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(ValueError):
            self.client.callback(callback)
        self.assertEqual(post.call_count, 1)

    @patch("kcromecast.spotify.requests.Session.post")
    def test_invalid_oauth_state_never_exchanges_code(self, post):
        self.authorize()
        with self.assertRaises(ValueError):
            self.client.callback({"state": ["wrong"], "code": ["code"]})
        post.assert_not_called()

    @patch("kcromecast.spotify.requests.Session.post")
    def test_refresh_retains_refresh_token_when_not_rotated(self, post):
        self.client.credentials = {"client_id": self.client_id, "refresh_token": "refresh", "expires_at": 0}
        post.return_value.json.return_value = {"access_token": "new", "expires_in": 3600}
        self.assertEqual(self.client._access_token(), "new")
        self.assertEqual(self.client.credentials["refresh_token"], "refresh")

    @patch("kcromecast.spotify.requests.Session.request")
    def test_rate_limit_is_respected_without_immediate_retry(self, request):
        self.client.credentials = {"client_id": self.client_id, "refresh_token": "refresh", "access_token": "access", "expires_at": time.time() + 3600}
        request.return_value.status_code = 429
        request.return_value.headers = {"Retry-After": "60"}
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, "Spotify is busy"):
                self.client.api("GET", "me/player")
        self.assertEqual(request.call_count, 1)

    def test_disconnect_clears_tokens_and_devices(self):
        self.client.credentials = {"client_id": self.client_id, "access_token": "secret", "refresh_token": "secret"}
        self.client.devices = [{"id": "device"}]
        self.client.disconnect()
        self.assertFalse(self.client.public_state()["connected"])
        self.assertEqual(self.client.devices_snapshot(), [])
        self.assertNotIn("secret", self.client.path.read_text())

    @patch("kcromecast.spotify.requests.Session.post")
    def test_revoked_refresh_token_removes_cached_devices(self, post):
        self.client.credentials = {"client_id": self.client_id, "refresh_token": "revoked", "expires_at": 0}
        self.client.devices = [{"id": "speaker", "name": "Speaker"}]
        post.return_value.status_code = 400
        with self.assertRaisesRegex(ValueError, "sign-in expired"):
            self.client._access_token()
        self.assertFalse(self.client.public_state()["connected"])
        self.assertEqual(self.client.devices_snapshot(), [])

    @patch("kcromecast.spotify.requests.Session.request")
    def test_nonobject_api_response_returns_a_readable_error(self, request):
        self.client.credentials = {"client_id": self.client_id, "refresh_token": "refresh", "access_token": "access", "expires_at": time.time() + 3600}
        request.return_value.status_code = 200
        request.return_value.json.return_value = []
        with self.assertRaisesRegex(ValueError, "Spotify did not respond"):
            self.client.api("GET", "me/player")

    @patch("kcromecast.spotify.requests.Session.request")
    def test_developer_quota_exhaustion_uses_long_backoff(self, request):
        self.client.credentials = {"client_id": self.client_id, "refresh_token": "refresh", "access_token": "access", "expires_at": time.time() + 3600}
        request.return_value.status_code = 429
        request.return_value.headers = {}
        request.return_value.json.return_value = {"reason": "QUOTA_EXCEEDED"}
        with self.assertRaisesRegex(ValueError, "quota is exhausted"):
            self.client.api("GET", "me/player")
        self.assertGreater(self.client.retry_at - time.monotonic(), 3590)

    def test_restricted_device_and_unavailable_volume_are_exposed(self):
        self.client.devices = [{"id": "tv", "name": "TV", "is_restricted": True},
                               {"id": "phone", "name": "Phone", "volume_percent": None}]
        devices = self.client.devices_snapshot()
        self.assertFalse(devices[0]["connected"])
        self.assertFalse(devices[1]["can_volume"])
        with self.assertRaises(ValueError):
            self.client.command("spotify:tv", "play")

    @patch.object(SpotifyConnect, "api")
    def test_idle_target_uses_transfer_playback(self, api):
        self.client.devices = [{"id": "speaker", "name": "Speaker", "volume_percent": 20}]
        self.client.command("spotify:speaker", "play")
        api.assert_called_once_with("PUT", "me/player", json={"device_ids": ["speaker"], "play": True})

    def test_snapshot_exposes_track_url_rating_shuffle_repeat_and_diagnostics(self):
        self.client.devices = [{"id": "spk", "name": "Desk", "type": "Speaker", "volume_percent": 40}]
        self.client.playback = {
            "device": {"id": "spk"},
            "is_playing": True,
            "progress_ms": 50000,
            "shuffle_state": True,
            "repeat_state": "context",
            "item": {
                "uri": "spotify:track:12345",
                "name": "Song",
                "duration_ms": 180000,
                "artists": [{"name": "Band"}],
                "album": {"name": "LP"},
                "external_urls": {"spotify": "https://open.spotify.com/track/12345"},
            },
        }
        self.client.saved_tracks["spotify:track:12345"] = (True, time.monotonic())
        snap = self.client.devices_snapshot()[0]
        self.assertEqual(snap["track_url"], "https://open.spotify.com/track/12345")
        self.assertTrue(snap["can_like"])
        self.assertFalse(snap["can_dislike"])
        self.assertEqual(snap["rating"], "like")
        self.assertTrue(snap["can_shuffle"])
        self.assertTrue(snap["shuffle"])
        self.assertTrue(snap["can_repeat"])
        self.assertEqual(snap["repeat"], "context")
        self.assertTrue(snap["can_queue"])
        self.assertEqual(snap["diagnostics"]["app_id"], "spotify_connect")
        self.assertEqual(snap["diagnostics"]["transport"], "spotify_api")
        self.assertIn("like", snap["diagnostics"]["supported_commands"])

        # Reject non-Spotify external_urls
        self.client.playback["item"]["external_urls"] = {"spotify": "https://evil.example/track/1"}
        self.assertEqual(self.client.devices_snapshot()[0]["track_url"], "")

    @patch("kcromecast.spotify.requests.Session.request")
    def test_refresh_handles_library_contains_list_and_403_gracefully(self, request):
        self.client.credentials = {"client_id": self.client_id, "refresh_token": "r", "access_token": "a", "expires_at": time.time() + 3600}

        def make_resp(status, payload):
            resp = Mock(status_code=status, content=b"x")
            resp.json.return_value = payload
            return resp

        request.side_effect = [
            make_resp(200, {"devices": [{"id": "spk", "name": "Desk", "volume_percent": 30}]}),
            make_resp(200, {"device": {"id": "spk"}, "is_playing": True, "item": {"uri": "spotify:track:abc", "name": "S", "duration_ms": 100000}}),
            make_resp(200, [True]),
        ]
        self.client.refresh()
        self.assertEqual(self.client.devices_snapshot()[0]["rating"], "like")

        # 403 on library/contains must NOT fail playback refresh
        self.client.saved_tracks.clear()
        request.side_effect = [
            make_resp(200, {"devices": [{"id": "spk", "name": "Desk", "volume_percent": 30}]}),
            make_resp(200, {"device": {"id": "spk"}, "is_playing": True, "item": {"uri": "spotify:track:def", "name": "S2", "duration_ms": 100000}}),
            make_resp(403, {"error": {"status": 403}}),
        ]
        self.client.refresh()
        self.assertEqual(self.client.error, "")
        self.assertTrue(self.client.library_blocked)
        self.assertEqual(self.client.devices_snapshot()[0]["rating"], "")

    @patch.object(SpotifyConnect, "api")
    def test_commands_rate_seek_delta_shuffle_repeat_and_recover(self, api):
        self.client.devices = [{"id": "spk", "name": "Desk", "volume_percent": 30}]
        self.client.playback = {
            "device": {"id": "spk"},
            "is_playing": False,
            "progress_ms": 10000,
            "item": {"uri": "spotify:track:abc", "name": "S", "duration_ms": 120000},
        }
        self.client.command("spotify:spk", "rate", "like")
        api.assert_called_with("PUT", "me/library", params={"uris": "spotify:track:abc"})
        self.assertEqual(self.client.devices_snapshot()[0]["rating"], "like")

        self.client.command("spotify:spk", "rate", "none")
        api.assert_called_with("DELETE", "me/library", params={"uris": "spotify:track:abc"})
        self.assertEqual(self.client.devices_snapshot()[0]["rating"], "")

        with self.assertRaises(ValueError):
            self.client.command("spotify:spk", "rate", "dislike")

        self.client.command("spotify:spk", "seek_delta", 10)
        api.assert_called_with("PUT", "me/player/seek", params={"device_id": "spk", "position_ms": 20000})
        with self.assertRaises(ValueError):
            self.client.command("spotify:spk", "seek_delta", 90)

        self.client.command("spotify:spk", "shuffle", True)
        api.assert_called_with("PUT", "me/player/shuffle", params={"device_id": "spk", "state": "true"})

        self.client.command("spotify:spk", "repeat", "track")
        api.assert_called_with("PUT", "me/player/repeat", params={"device_id": "spk", "state": "track"})
        with self.assertRaises(ValueError):
            self.client.command("spotify:spk", "repeat", "invalid")

        api.reset_mock()
        self.client.command("spotify:spk", "recover")
        self.assertEqual(api.call_count, 2)
        self.assertEqual(api.call_args_list[0].args[:2], ("PUT", "me/player/seek"))
        self.assertEqual(api.call_args_list[1].args[:2], ("PUT", "me/player/play"))

    @patch("kcromecast.spotify.requests.Session.request")
    def test_queue_returns_items_and_handles_403_gracefully(self, request):
        self.client.credentials = {"client_id": self.client_id, "refresh_token": "r", "access_token": "a", "expires_at": time.time() + 3600}
        request.return_value = Mock(status_code=200, content=b"x")
        request.return_value.json.return_value = {
            "currently_playing": {
                "id": "t1", "name": "Now", "duration_ms": 180000,
                "artists": [{"name": "A1"}], "album": {"name": "Alb"},
                "external_urls": {"spotify": "https://open.spotify.com/track/t1"},
            },
            "queue": [
                {"id": "t2", "name": "Next", "duration_ms": 200000, "artists": [{"name": "A2"}], "album": {"name": "Alb2"}},
            ],
        }
        q = self.client.queue()
        self.assertTrue(q["supported"])
        self.assertEqual(q["current_index"], 0)
        self.assertEqual(len(q["items"]), 2)
        self.assertTrue(q["items"][0]["current"])
        self.assertEqual(q["items"][1]["title"], "Next")

        request.return_value = Mock(status_code=403, content=b"x")
        q_denied = self.client.queue()
        self.assertFalse(q_denied["supported"])
        self.assertEqual(q_denied["items"], [])
        self.assertTrue(q_denied["reason"])
