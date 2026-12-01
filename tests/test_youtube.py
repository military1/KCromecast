import base64
from contextlib import closing
import ctypes
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from kcromecast.paths import youtube_path
from kcromecast.youtube import (
    YOUTUBE_APP_IDS,
    YouTubeAccount,
    _browser_slug_from_desktop,
    _get_libcrypto,
    _has_chromium_yt_session,
    _has_gecko_yt_session,
    _parse_duration_text,
    _read_chromium_cookies,
    _read_gecko_cookies,
    build_sapisidhash_header,
    decrypt_chromium_cookie,
    detect_default_browser,
    track_url_for,
    validate_video_id,
)


def _encrypt_aes_128_cbc(plaintext: bytes, secret: bytes, iv: bytes = b" " * 16) -> bytes:
    """Encrypt helper using OpenSSL EVP to verify our in-process decryption end-to-end."""
    key = hashlib.pbkdf2_hmac("sha1", secret, b"saltysalt", 1, dklen=16)
    lib = _get_libcrypto()
    lib.EVP_EncryptInit_ex.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
    ]
    lib.EVP_EncryptInit_ex.restype = ctypes.c_int
    lib.EVP_EncryptUpdate.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.POINTER(ctypes.c_int),
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    lib.EVP_EncryptUpdate.restype = ctypes.c_int
    lib.EVP_EncryptFinal_ex.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.POINTER(ctypes.c_int),
    ]
    lib.EVP_EncryptFinal_ex.restype = ctypes.c_int
    ctx = lib.EVP_CIPHER_CTX_new()
    try:
        assert lib.EVP_EncryptInit_ex(ctx, lib.EVP_aes_128_cbc(), None, key, iv) == 1
        out = ctypes.create_string_buffer(len(plaintext) + 32)
        out_len = ctypes.c_int(0)
        assert lib.EVP_EncryptUpdate(ctx, out, ctypes.byref(out_len), plaintext, len(plaintext)) == 1
        final_buf = ctypes.create_string_buffer(32)
        final_len = ctypes.c_int(0)
        assert lib.EVP_EncryptFinal_ex(ctx, final_buf, ctypes.byref(final_len)) == 1
        return out.raw[: out_len.value] + final_buf.raw[: final_len.value]
    finally:
        lib.EVP_CIPHER_CTX_free(ctx)


class YouTubeHelpersTests(unittest.TestCase):
    def test_video_id_validation_and_track_urls(self):
        self.assertEqual(YOUTUBE_APP_IDS, frozenset({"2DB7CC49", "233637DE"}))
        self.assertEqual(validate_video_id("5XxfTFzvAGs"), "5XxfTFzvAGs")
        for bad in (None, "", "short", "waytoolongvideoid", "bad/char123", "https://youtu.be/5XxfTFzvAGs"):
            with self.subTest(bad=bad):
                self.assertEqual(validate_video_id(bad), "")
        self.assertEqual(track_url_for("2DB7CC49", "5XxfTFzvAGs"), "https://music.youtube.com/watch?v=5XxfTFzvAGs")
        self.assertEqual(track_url_for("233637DE", "5XxfTFzvAGs"), "https://www.youtube.com/watch?v=5XxfTFzvAGs")
        self.assertEqual(track_url_for("CC1AD845", "5XxfTFzvAGs"), "")
        self.assertEqual(track_url_for("2DB7CC49", "https://evil.example/x"), "")
        self.assertEqual(youtube_path().name, "youtube.json")

    def test_sapisidhash_math_and_duration_parser(self):
        cookies = {
            "SAPISID": "sap-val",
            "__Secure-1PAPISID": "one-val",
            "__Secure-3PAPISID": "three-val",
        }
        ts = 1700000000
        origin = "https://music.youtube.com"
        header = build_sapisidhash_header(cookies, origin=origin, timestamp=ts)
        h0 = hashlib.sha1(f"{ts} sap-val {origin}".encode()).hexdigest()
        h1 = hashlib.sha1(f"{ts} one-val {origin}".encode()).hexdigest()
        h3 = hashlib.sha1(f"{ts} three-val {origin}".encode()).hexdigest()
        self.assertEqual(header, f"SAPISIDHASH {ts}_{h0} SAPISID1PHASH {ts}_{h1} SAPISID3PHASH {ts}_{h3}")
        self.assertEqual(_parse_duration_text("7:03"), 423.0)
        self.assertEqual(_parse_duration_text("1:02:03"), 3723.0)
        self.assertEqual(_parse_duration_text("invalid"), 0.0)

    def test_chromium_v10_and_v11_v24_decryption(self):
        v10 = b"v10" + _encrypt_aes_128_cbc(b"cookie-v10-value", b"peanuts")
        self.assertEqual(decrypt_chromium_cookie(v10, b"", host_key=".youtube.com", meta_version=23), "cookie-v10-value")

        secret = b"my-kwallet-chrome-secret"
        host_digest = hashlib.sha256(b".youtube.com").digest()
        v11_v24 = b"v11" + _encrypt_aes_128_cbc(host_digest + b"cookie-v11-v24", secret)
        self.assertEqual(
            decrypt_chromium_cookie(v11_v24, secret, host_key=".youtube.com", meta_version=24),
            "cookie-v11-v24",
        )
        with self.assertRaises(ValueError):
            decrypt_chromium_cookie(v11_v24, b"", host_key=".youtube.com", meta_version=24)

    def test_gecko_and_chromium_sqlite_readers(self):
        with tempfile.TemporaryDirectory() as tmp:
            gecko_db = Path(tmp) / "cookies.sqlite"
            with closing(sqlite3.connect(gecko_db)) as conn:
                conn.execute("CREATE TABLE moz_cookies (host TEXT, name TEXT, value TEXT)")
                conn.execute("INSERT INTO moz_cookies VALUES ('.youtube.com', 'SAPISID', 'gecko-sap')")
                conn.execute("INSERT INTO moz_cookies VALUES ('.youtube.com', 'UNRELATED', 'ignored')")
                conn.commit()
            self.assertTrue(_has_gecko_yt_session(gecko_db))
            self.assertEqual(_read_gecko_cookies(gecko_db), {"SAPISID": "gecko-sap"})

            chrome_db = Path(tmp) / "Cookies"
            secret = b"test-secret-key"
            enc_sap = b"v11" + _encrypt_aes_128_cbc(hashlib.sha256(b".youtube.com").digest() + b"chrome-sap", secret)
            with closing(sqlite3.connect(chrome_db)) as conn:
                conn.execute("CREATE TABLE meta (key TEXT, value TEXT)")
                conn.execute("INSERT INTO meta VALUES ('version', '24')")
                conn.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB)")
                conn.execute("INSERT INTO cookies VALUES ('.youtube.com', 'SAPISID', '', ?)", (enc_sap,))
                conn.execute("INSERT INTO cookies VALUES ('.youtube.com', 'OTHER', 'skip', X'')")
                conn.commit()
            self.assertTrue(_has_chromium_yt_session(chrome_db))
            with patch("kcromecast.youtube._read_keystore_secret", return_value=secret):
                self.assertEqual(
                    _read_chromium_cookies(chrome_db, ("Chrome Keys", "Chrome Safe Storage", "chrome")),
                    {"SAPISID": "chrome-sap"},
                )


class YouTubeBrowserAuthTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.path = self.tmp / "youtube.json"
        self.changed = Mock()
        self.account = YouTubeAccount(self.changed, path=self.path)
        self.addCleanup(self.account.close)

    def _make_gecko_profile(self, root: Path, profile_name: str, with_session: bool):
        prof = root / profile_name
        prof.mkdir(parents=True, exist_ok=True)
        db = prof / "cookies.sqlite"
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE moz_cookies (host TEXT, name TEXT, value TEXT)")
            if with_session:
                conn.execute("INSERT INTO moz_cookies VALUES ('.youtube.com', 'SAPISID', 'secret-sap-cookie')")
                conn.execute("INSERT INTO moz_cookies VALUES ('.youtube.com', 'SID', 'secret-sid-cookie')")
            conn.commit()

    def test_default_browser_mapping_and_priority_sorting(self):
        self.assertEqual(_browser_slug_from_desktop("firefox.desktop"), "firefox")
        self.assertEqual(_browser_slug_from_desktop("org.mozilla.firefox.desktop"), "firefox")
        self.assertEqual(_browser_slug_from_desktop("google-chrome.desktop"), "chrome")
        self.assertEqual(_browser_slug_from_desktop("com.google.Chrome.desktop"), "chrome")
        self.assertEqual(_browser_slug_from_desktop("brave-browser.desktop"), "brave")
        self.assertEqual(_browser_slug_from_desktop("vivaldi-stable.desktop"), "vivaldi")
        self.assertEqual(_browser_slug_from_desktop("app.zen_browser.zen.desktop"), "zen")
        self.assertEqual(_browser_slug_from_desktop("io.gitlab.librewolf-community.desktop"), "librewolf")

        ff_dir = self.tmp / "mozilla/firefox"
        self._make_gecko_profile(ff_dir, "secondary.default", with_session=True)
        self._make_gecko_profile(ff_dir, "main.default-release", with_session=True)
        (ff_dir / "installs.ini").write_text("[Install1]\nDefault=main.default-release\n", encoding="utf-8")

        chrome_dir = self.tmp / "google-chrome"
        chrome_prof = chrome_dir / "Default"
        chrome_prof.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(chrome_prof / "Cookies")) as conn:
            conn.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB)")
            conn.execute("INSERT INTO cookies VALUES ('.youtube.com', 'SAPISID', 'chrome-sap', X'')")
            conn.commit()

        with patch("kcromecast.youtube.detect_default_browser", return_value="firefox"), patch(
            "kcromecast.youtube.xdg_path", return_value=self.tmp / "unused_xdg"
        ), patch(
            "kcromecast.youtube._CHROMIUM_BROWSERS",
            (("chrome", "Google Chrome", ("Chrome Keys", "Chrome Safe Storage", "chrome"), (), (str(chrome_dir),)),),
        ), patch(
            "kcromecast.youtube._GECKO_BROWSERS",
            (("firefox", "Firefox", (), (str(ff_dir),)),),
        ):
            browsers = self.account.detect_browsers(force=True)
            self.assertEqual([b["id"] for b in browsers], [
                "firefox:main.default-release",
                "firefox:secondary.default",
                "chrome:Default",
            ])
            self.assertTrue(browsers[0]["is_default"])
            self.assertFalse(browsers[2]["is_default"])

    def test_detect_and_connect_from_browser_persists_without_leaking_cookies(self):
        ff_dir = self.tmp / "firefox"
        self._make_gecko_profile(ff_dir, "empty.default", with_session=False)
        self._make_gecko_profile(ff_dir, "active.default", with_session=True)

        with patch("kcromecast.youtube.detect_default_browser", return_value="firefox"), patch(
            "kcromecast.youtube.xdg_path", return_value=self.tmp / "unused_xdg"
        ), patch("kcromecast.youtube._CHROMIUM_BROWSERS", ()), patch(
            "kcromecast.youtube._GECKO_BROWSERS", (("firefox", "Firefox", (), (str(ff_dir),)),)
        ):
            browsers = self.account.detect_browsers(force=True)
            self.assertEqual(len(browsers), 2)
            self.assertTrue(browsers[0]["has_session"])
            self.assertEqual(browsers[0]["id"], "firefox:active.default")
            self.assertFalse(browsers[1]["has_session"])

            menu_resp = Mock(status_code=200)
            menu_resp.json.return_value = {
                "actions": [{
                    "openPopupAction": {
                        "popup": {
                            "multiPageMenuRenderer": {
                                "header": {
                                    "activeAccountHeaderRenderer": {
                                        "accountName": {"runs": [{"text": "Alex Listener"}]},
                                        "email": {"simpleText": "private@example.com"},
                                    }
                                }
                            }
                        }
                    }
                }]
            }
            with patch("kcromecast.youtube.requests.Session.post", return_value=menu_resp):
                state = self.account.connect_from_browser()
            self.assertTrue(state["connected"])
            self.assertEqual(state["mode"], "browser")
            self.assertEqual(state["browser"], "Firefox")
            self.assertEqual(state["account"], "Alex Listener")
            dumped = json.dumps(state)
            self.assertNotIn("secret-sap-cookie", dumped)
            self.assertNotIn("secret-sid-cookie", dumped)
            self.assertNotIn("private@example.com", dumped)
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

            reloaded = YouTubeAccount(Mock(), path=self.path)
            self.addCleanup(reloaded.close)
            self.assertTrue(reloaded.is_connected())
            self.assertEqual(reloaded.public_state()["mode"], "browser")

    def test_browser_mode_rating_rate_queue_and_auto_reimport(self):
        self.account.credentials = {
            "auth_mode": "browser",
            "browser_id": "chrome:Default",
            "browser_name": "Google Chrome",
            "account": "Alex",
            "cookies": {"SAPISID": "old-sap", "__Secure-3PAPISID": "old-3p"},
        }
        next_resp = Mock(status_code=200)
        next_resp.json.return_value = {
            "responseContext": {"serviceTrackingParams": [{"params": [{"key": "LOGGED_IN", "value": "1"}]}]},
            "contents": {
                "likeButtonRenderer": {"likeStatus": "LIKE", "target": {"videoId": "5XxfTFzvAGs"}},
                "panel": [
                    {
                        "playlistPanelVideoRenderer": {
                            "videoId": "5XxfTFzvAGs",
                            "title": {"runs": [{"text": "Your Face"}]},
                            "longBylineText": {"runs": [{"text": "MODUS DEEP"}, {"text": " • "}, {"text": "Your Face"}, {"text": " • "}, {"text": "2024"}]},
                            "lengthText": {"runs": [{"text": "7:03"}]},
                            "selected": True,
                        }
                    },
                    {
                        "playlistPanelVideoRenderer": {
                            "videoId": "dQw4w9WgXcQ",
                            "title": {"runs": [{"text": "Next Track"}]},
                            "shortBylineText": {"runs": [{"text": "Another Artist"}]},
                            "lengthText": {"runs": [{"text": "3:32"}]},
                            "selected": False,
                        }
                    },
                ],
            },
        }
        done = threading.Event()
        self.account.on_change = done.set
        with patch("kcromecast.youtube.requests.Session.post", return_value=next_resp):
            self.assertEqual(self.account.get_rating("5XxfTFzvAGs"), "")
            self.assertTrue(done.wait(2))
            self.assertEqual(self.account.get_rating("5XxfTFzvAGs"), "like")

            # Dynamic RQ... radio queue works in browser mode!
            q = self.account.queue_for_playlist("RQaaE4IJkEwAWxJPTdjM6_HbSx8oo", video_id="5XxfTFzvAGs")
            self.assertEqual(len(q), 2)
            self.assertTrue(q[0]["current"])
            self.assertEqual(q[0]["title"], "Your Face")
            self.assertEqual(q[0]["artist"], "MODUS DEEP")
            self.assertEqual(q[0]["album"], "Your Face")
            self.assertEqual(q[0]["duration"], 423.0)
            self.assertFalse(q[1]["current"])

        # Auto re-import on 401 during rate()
        expired_resp = Mock(status_code=401)
        ok_resp = Mock(status_code=200)
        ok_resp.json.return_value = {"actions": []}
        with patch("kcromecast.youtube.requests.Session.post", side_effect=[expired_resp, ok_resp]) as post, patch.object(
            self.account, "_reimport_browser_session", return_value=True
        ) as reimport:
            self.account.rate("5XxfTFzvAGs", "dislike")
            reimport.assert_called_once()
            self.assertEqual(post.call_count, 2)
            self.assertTrue(post.call_args.args[0].endswith("/like/dislike"))
            self.assertEqual(self.account.get_rating("5XxfTFzvAGs"), "dislike")

        with patch("kcromecast.youtube.requests.Session.post", return_value=ok_resp) as post:
            self.account.rate("5XxfTFzvAGs", "none")
            self.assertTrue(post.call_args.args[0].endswith("/like/removelike"))
            self.assertEqual(self.account.get_rating("5XxfTFzvAGs"), "")


class YouTubeOAuthTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "youtube.json"
        self.changed = Mock()
        self.account = YouTubeAccount(self.changed, path=self.path)
        self.addCleanup(self.account.close)
        self.client_id = "123456-test.apps.googleusercontent.com"
        self.client_secret = "GOCSPX-super-secret-value"

    def start_auth(self):
        url = self.account.start_auth(self.client_id, self.client_secret)
        return parse_qs(urlsplit(url).query)

    def test_pkce_auth_url_and_client_id_validation(self):
        query = self.start_auth()
        digest = hashlib.sha256(self.account.pending["verifier"].encode()).digest()
        self.assertEqual(query["code_challenge"], [base64.urlsafe_b64encode(digest).decode().rstrip("=")])
        self.assertEqual(query["redirect_uri"], ["http://127.0.0.1:17844/youtube/callback"])
        self.assertEqual(query["scope"], ["https://www.googleapis.com/auth/youtube"])
        self.assertEqual(query["access_type"], ["offline"])
        self.assertEqual(query["prompt"], ["consent"])
        self.assertNotIn("client_secret", query)
        self.assertTrue(self.account.public_state()["configured"])
        self.assertFalse(self.account.public_state()["connected"])
        for bad_id in ("", "short", "bad id with spaces"):
            with self.subTest(bad_id=bad_id), self.assertRaises(ValueError):
                self.account.start_auth(bad_id)

    @patch("kcromecast.youtube.requests.Session.post")
    def test_finish_auth_persists_securely_and_is_single_use(self, post):
        query = self.start_auth()
        post.return_value.json.return_value = {
            "access_token": "secret-access",
            "refresh_token": "secret-refresh",
            "expires_in": 3600,
        }
        ok, _ = self.account.finish_auth("auth-code", query["state"][0])
        self.assertTrue(ok)
        self.assertTrue(self.account.is_connected())
        state = self.account.public_state()
        self.assertEqual(state["mode"], "oauth")
        pub = json.dumps(state)
        self.assertNotIn("secret-", pub)
        self.assertNotIn("GOCSPX", pub)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

        ok2, _ = self.account.finish_auth("auth-code", query["state"][0])
        self.assertFalse(ok2)
        self.assertEqual(post.call_count, 1)

        reloaded = YouTubeAccount(Mock(), path=self.path)
        self.addCleanup(reloaded.close)
        self.assertTrue(reloaded.is_connected())
        self.assertEqual(reloaded.public_state()["mode"], "oauth")

    @patch("kcromecast.youtube.requests.Session.post")
    def test_state_mismatch_never_exchanges_code(self, post):
        self.start_auth()
        ok, message = self.account.finish_auth("auth-code", "wrong-state")
        self.assertFalse(ok)
        self.assertIn("expired", message.lower())
        post.assert_not_called()

    @patch("kcromecast.youtube.requests.Session.post")
    def test_failed_exchange_never_leaks_client_secret(self, post):
        query = self.start_auth()
        post.side_effect = ValueError(f"boom {self.client_secret}")
        ok, message = self.account.finish_auth("auth-code", query["state"][0])
        self.assertFalse(ok)
        self.assertNotIn(self.client_secret, message)

    @patch("kcromecast.youtube.requests.Session.request")
    def test_oauth_get_rating_rate_and_playlist_queue(self, request):
        self.account.credentials = {
            "auth_mode": "oauth",
            "client_id": self.client_id,
            "refresh_token": "refresh",
            "access_token": "access",
            "expires_at": time.time() + 3600,
        }
        done = threading.Event()
        self.account.on_change = done.set
        request.return_value.status_code = 200
        request.return_value.content = b'{"items":[{"rating":"like"}]}'
        request.return_value.json.return_value = {"items": [{"videoId": "5XxfTFzvAGs", "rating": "like"}]}

        self.assertEqual(self.account.get_rating("5XxfTFzvAGs"), "")
        self.assertTrue(done.wait(2))
        self.assertEqual(self.account.get_rating("5XxfTFzvAGs"), "like")

        request.return_value.status_code = 204
        request.return_value.content = b""
        self.account.rate("5XxfTFzvAGs", "dislike")
        self.assertEqual(self.account.get_rating("5XxfTFzvAGs"), "dislike")

        # Dynamic mix skipped in OAuth mode
        request.reset_mock()
        self.assertEqual(self.account.queue_for_playlist("RQaaE4IJkEwAWxJPTdjM6_HbSx8oo"), [])
        request.assert_not_called()

        request.return_value.status_code = 200
        request.return_value.content = b"{}"
        request.return_value.json.return_value = {
            "items": [
                {
                    "snippet": {"title": "Your Face", "videoOwnerChannelTitle": "MODUS DEEP - Topic"},
                    "contentDetails": {"videoId": "5XxfTFzvAGs"},
                }
            ]
        }
        items = self.account.queue_for_playlist("PL1234567890")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["artist"], "MODUS DEEP")

    @patch("kcromecast.youtube.requests.Session.post")
    def test_revoked_token_and_disconnect_wipe_secrets(self, post):
        self.account.credentials = {
            "auth_mode": "oauth",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "refresh_token": "revoked",
            "expires_at": 0,
        }
        post.return_value.status_code = 400
        with self.assertRaisesRegex(ValueError, "sign-in expired"):
            self.account._access_token()
        self.assertFalse(self.account.is_connected())
        self.assertNotIn("GOCSPX", self.path.read_text())

        self.account.credentials = {
            "auth_mode": "browser",
            "browser_id": "chrome:Default",
            "browser_name": "Google Chrome",
            "account": "Alex",
            "cookies": {"SAPISID": "secret-cookie"},
        }
        self.account.disconnect()
        self.assertFalse(self.account.is_connected())
        self.assertNotIn("secret-cookie", self.path.read_text())


if __name__ == "__main__":
    unittest.main()
