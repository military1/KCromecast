"""YouTube / YouTube Music integration: 1-click browser session import + optional OAuth 2.0 PKCE."""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import configparser
from contextlib import closing
import ctypes
import ctypes.util
import hashlib
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlencode

import requests

from .paths import xdg_path, youtube_path
from .storage import read_json, write_json

LOG = logging.getLogger("kcromecast.youtube")

YOUTUBE_APP_IDS = frozenset({"2DB7CC49", "233637DE"})
YOUTUBE_SCOPE = "https://www.googleapis.com/auth/youtube"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API_BASE = "https://www.googleapis.com/youtube/v3/"

YTM_ORIGIN = "https://music.youtube.com"
YTM_API_BASE = YTM_ORIGIN + "/youtubei/v1/"
YTM_CLIENT_CONTEXT = {
    "client": {
        "clientName": "WEB_REMIX",
        "clientVersion": "1.20250317.01.00",
        "hl": "en",
        "gl": "US",
    }
}
YTM_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"
)

_ALLOWED_COOKIE_NAMES = frozenset({
    "SAPISID",
    "__Secure-3PAPISID",
    "__Secure-1PAPISID",
    "SID",
    "HSID",
    "SSID",
    "APISID",
    "__Secure-1PSID",
    "__Secure-3PSID",
    "__Secure-1PSIDTS",
    "__Secure-3PSIDTS",
    "LOGIN_INFO",
    "PREF",
    "SOCS",
    "YSC",
    "VISITOR_INFO1_LIVE",
})
_YOUTUBE_COOKIE_HOSTS = (
    ".youtube.com",
    "youtube.com",
    "music.youtube.com",
    ".music.youtube.com",
)
_SESSION_COOKIE_NAMES = ("SAPISID", "__Secure-3PAPISID")

_CHROMIUM_BROWSERS = (
    (
        "chrome",
        "Google Chrome",
        ("Chrome Keys", "Chrome Safe Storage", "chrome"),
        ("google-chrome",),
        ("~/.config/google-chrome", "~/.var/app/com.google.Chrome/config/google-chrome"),
    ),
    (
        "chromium",
        "Chromium",
        ("Chromium Keys", "Chromium Safe Storage", "chromium"),
        ("chromium",),
        ("~/.config/chromium", "~/.var/app/org.chromium.Chromium/config/chromium"),
    ),
    (
        "brave",
        "Brave",
        ("Brave Keys", "Brave Safe Storage", "brave"),
        ("BraveSoftware/Brave-Browser",),
        ("~/.config/BraveSoftware/Brave-Browser", "~/.var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser"),
    ),
    (
        "vivaldi",
        "Vivaldi",
        ("Vivaldi Keys", "Vivaldi Safe Storage", "vivaldi"),
        ("vivaldi",),
        ("~/.config/vivaldi", "~/.var/app/com.vivaldi.Vivaldi/config/vivaldi"),
    ),
    (
        "edge",
        "Microsoft Edge",
        ("Edge Keys", "Edge Safe Storage", "microsoft-edge"),
        ("microsoft-edge",),
        ("~/.config/microsoft-edge", "~/.var/app/com.microsoft.Edge/config/microsoft-edge"),
    ),
    (
        "opera",
        "Opera",
        ("Opera Keys", "Opera Safe Storage", "opera"),
        ("opera",),
        ("~/.config/opera",),
    ),
    (
        "yandex",
        "Yandex Browser",
        ("Yandex Keys", "Yandex Safe Storage", "yandex"),
        ("yandex-browser",),
        ("~/.config/yandex-browser",),
    ),
)

_GECKO_BROWSERS = (
    (
        "firefox",
        "Firefox",
        ("mozilla/firefox",),
        (
            "~/.config/mozilla/firefox",
            "~/.mozilla/firefox",
            "~/snap/firefox/common/.mozilla/firefox",
            "~/.var/app/org.mozilla.firefox/.mozilla/firefox",
            "~/.var/app/org.mozilla.firefox/config/mozilla/firefox",
        ),
    ),
    (
        "librewolf",
        "LibreWolf",
        ("librewolf",),
        (
            "~/.config/librewolf",
            "~/.librewolf",
            "~/.var/app/io.gitlab.librewolf-community/.librewolf",
            "~/.var/app/io.gitlab.librewolf-community/config/librewolf",
        ),
    ),
    (
        "zen",
        "Zen Browser",
        ("zen",),
        (
            "~/.config/zen",
            "~/.zen",
            "~/.var/app/app.zen_browser.zen/.zen",
            "~/.var/app/app.zen_browser.zen/config/zen",
        ),
    ),
)

_DESKTOP_BROWSER_PATTERNS = (
    ("librewolf", ("librewolf",)),
    ("zen", ("zen-browser", "zen_browser", "zen.desktop", "/zen")),
    ("firefox", ("firefox",)),
    ("brave", ("brave",)),
    ("vivaldi", ("vivaldi",)),
    ("edge", ("microsoft-edge", "msedge")),
    ("opera", ("opera",)),
    ("yandex", ("yandex",)),
    ("chromium", ("chromium",)),
    ("chrome", ("google-chrome", "chrome")),
)


def _browser_slug_from_desktop(value: str) -> str:
    if not isinstance(value, str):
        return ""
    lowered = value.strip().lower()
    if not lowered:
        return ""
    for slug, patterns in _DESKTOP_BROWSER_PATTERNS:
        if any(pat in lowered for pat in patterns):
            return slug
    return ""


def detect_default_browser() -> str:
    commands = (
        ("xdg-settings", ["xdg-settings", "get", "default-web-browser"]),
        ("xdg-mime", ["xdg-mime", "query", "default", "x-scheme-handler/https"]),
    )
    for binary, cmd in commands:
        if not shutil.which(binary):
            continue
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
            if res.returncode == 0:
                slug = _browser_slug_from_desktop(res.stdout)
                if slug:
                    return slug
        except (OSError, subprocess.SubprocessError):
            pass
    env_browser = os.environ.get("BROWSER", "")
    for item in env_browser.split(os.pathsep):
        slug = _browser_slug_from_desktop(item)
        if slug:
            return slug
    return ""


def _gecko_default_profile_paths(base: Path) -> set[Path]:
    defaults: set[Path] = set()
    for filename in ("installs.ini", "profiles.ini"):
        ini = base / filename
        if not ini.is_file():
            continue
        parser = configparser.RawConfigParser()
        try:
            parser.read(ini, encoding="utf-8")
        except (OSError, configparser.Error):
            continue
        for section in parser.sections():
            if section.startswith("Install") and parser.has_option(section, "Default"):
                rel = parser.get(section, "Default").strip()
                if rel:
                    cand = Path(rel)
                    defaults.add((cand if cand.is_absolute() else base / cand).resolve())
            elif section.startswith("Profile") and parser.get(section, "Default", fallback="0").strip() == "1":
                path_val = parser.get(section, "Path", fallback="").strip()
                if path_val:
                    is_rel = parser.get(section, "IsRelative", fallback="1").strip() != "0"
                    cand = (base / path_val) if is_rel else Path(path_val)
                    defaults.add(cand.resolve())
    return defaults

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_PLAYLIST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,128}$")
_DYNAMIC_LIST_PREFIXES = ("RQ", "RD", "RL")
_RATING_CACHE_TTL = 300.0
_RATING_CACHE_MAX = 256
_BROWSER_CACHE_TTL = 30.0

_LIBCRYPTO_LOCK = threading.Lock()
_LIBCRYPTO = None


def validate_video_id(value: str | None) -> str:
    if not isinstance(value, str):
        return ""
    return value if _VIDEO_ID_RE.match(value) else ""


def track_url_for(app_id: str, content_id: str | None) -> str:
    video_id = validate_video_id(content_id)
    if not video_id:
        return ""
    if app_id == "2DB7CC49":
        return f"https://music.youtube.com/watch?v={video_id}"
    if app_id == "233637DE":
        return f"https://www.youtube.com/watch?v={video_id}"
    return ""


def _valid_oauth_value(value: str, min_length: int = 1, max_length: int = 256) -> bool:
    if not isinstance(value, str):
        return False
    if not min_length <= len(value) <= max_length:
        return False
    return all(33 <= ord(ch) <= 126 for ch in value)


def _get_libcrypto():
    global _LIBCRYPTO
    with _LIBCRYPTO_LOCK:
        if _LIBCRYPTO is not None:
            return _LIBCRYPTO
        name = ctypes.util.find_library("crypto")
        if not name:
            raise ValueError("System crypto library is unavailable.")
        lib = ctypes.CDLL(name)
        lib.EVP_CIPHER_CTX_new.argtypes = []
        lib.EVP_CIPHER_CTX_new.restype = ctypes.c_void_p
        lib.EVP_CIPHER_CTX_free.argtypes = [ctypes.c_void_p]
        lib.EVP_CIPHER_CTX_free.restype = None
        lib.EVP_aes_128_cbc.argtypes = []
        lib.EVP_aes_128_cbc.restype = ctypes.c_void_p
        lib.EVP_DecryptInit_ex.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
        ]
        lib.EVP_DecryptInit_ex.restype = ctypes.c_int
        lib.EVP_DecryptUpdate.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_int),
            ctypes.c_char_p,
            ctypes.c_int,
        ]
        lib.EVP_DecryptUpdate.restype = ctypes.c_int
        lib.EVP_DecryptFinal_ex.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_int),
        ]
        lib.EVP_DecryptFinal_ex.restype = ctypes.c_int
        _LIBCRYPTO = lib
        return lib


def _aes_128_cbc_decrypt(ciphertext: bytes, key: bytes, iv: bytes = b" " * 16) -> bytes:
    if not ciphertext or len(key) != 16 or len(iv) != 16:
        raise ValueError("Invalid AES input")
    lib = _get_libcrypto()
    ctx = lib.EVP_CIPHER_CTX_new()
    if not ctx:
        raise ValueError("Could not initialize AES cipher")
    try:
        if lib.EVP_DecryptInit_ex(ctx, lib.EVP_aes_128_cbc(), None, key, iv) != 1:
            raise ValueError("AES init failed")
        out = ctypes.create_string_buffer(len(ciphertext) + 32)
        out_len = ctypes.c_int(0)
        if lib.EVP_DecryptUpdate(ctx, out, ctypes.byref(out_len), ciphertext, len(ciphertext)) != 1:
            raise ValueError("AES decrypt failed")
        final_buf = ctypes.create_string_buffer(32)
        final_len = ctypes.c_int(0)
        if lib.EVP_DecryptFinal_ex(ctx, final_buf, ctypes.byref(final_len)) != 1:
            raise ValueError("AES padding check failed")
        return out.raw[: out_len.value] + final_buf.raw[: final_len.value]
    finally:
        lib.EVP_CIPHER_CTX_free(ctx)


def decrypt_chromium_cookie(
    encrypted_value: bytes,
    secret: bytes,
    host_key: str = "",
    meta_version: int = 0,
) -> str:
    if not isinstance(encrypted_value, (bytes, bytearray)):
        return ""
    raw = bytes(encrypted_value)
    if len(raw) < 4:
        return ""
    prefix = raw[:3]
    ciphertext = raw[3:]
    if prefix == b"v10":
        derived = hashlib.pbkdf2_hmac("sha1", b"peanuts", b"saltysalt", 1, dklen=16)
    elif prefix == b"v11":
        if not secret:
            raise ValueError("Browser Safe Storage key is unavailable.")
        derived = hashlib.pbkdf2_hmac("sha1", secret, b"saltysalt", 1, dklen=16)
    else:
        return raw.decode("utf-8", errors="ignore")

    plain = _aes_128_cbc_decrypt(ciphertext, derived)
    if meta_version >= 24 and len(plain) >= 32:
        if host_key and plain[:32] == hashlib.sha256(host_key.encode("utf-8")).digest():
            plain = plain[32:]
        else:
            # Chrome meta v24+ prepends a 32-byte domain digest before the cookie value.
            try:
                plain.decode("utf-8")
            except UnicodeDecodeError:
                plain = plain[32:]
    return plain.decode("utf-8", errors="strict")


def build_sapisidhash_header(
    cookies: dict[str, str],
    origin: str = YTM_ORIGIN,
    timestamp: int | None = None,
) -> str:
    ts = int(time.time()) if timestamp is None else int(timestamp)
    parts: list[str] = []
    sapisid = cookies.get("SAPISID") or cookies.get("__Secure-3PAPISID") or ""
    if sapisid:
        digest = hashlib.sha1(f"{ts} {sapisid} {origin}".encode("utf-8")).hexdigest()
        parts.append(f"SAPISIDHASH {ts}_{digest}")
    sapisid_1p = cookies.get("__Secure-1PAPISID") or ""
    if sapisid_1p:
        digest_1p = hashlib.sha1(f"{ts} {sapisid_1p} {origin}".encode("utf-8")).hexdigest()
        parts.append(f"SAPISID1PHASH {ts}_{digest_1p}")
    sapisid_3p = cookies.get("__Secure-3PAPISID") or ""
    if sapisid_3p:
        digest_3p = hashlib.sha1(f"{ts} {sapisid_3p} {origin}".encode("utf-8")).hexdigest()
        parts.append(f"SAPISID3PHASH {ts}_{digest_3p}")
    return " ".join(parts)


def _copy_sqlite_db(db_path: Path, temp_dir: Path) -> Path:
    dest = temp_dir / db_path.name
    shutil.copy2(db_path, dest)
    for suffix in ("-wal", "-shm"):
        sidecar = db_path.with_name(db_path.name + suffix)
        if sidecar.is_file():
            try:
                shutil.copy2(sidecar, temp_dir / sidecar.name)
            except OSError:
                pass
    return dest


def _has_chromium_yt_session(db_path: Path) -> bool:
    try:
        with tempfile.TemporaryDirectory(prefix="kcromecast-cookies-") as tmp:
            copy_path = _copy_sqlite_db(db_path, Path(tmp))
            with closing(sqlite3.connect(f"file:{copy_path}?mode=ro", uri=True)) as conn:
                row = conn.execute(
                    "SELECT 1 FROM cookies "
                    "WHERE host_key IN ('.youtube.com', 'youtube.com', 'music.youtube.com', '.music.youtube.com') "
                    "AND name IN ('SAPISID', '__Secure-3PAPISID') "
                    "AND (value != '' OR length(encrypted_value) > 0) "
                    "LIMIT 1"
                ).fetchone()
                return row is not None
    except (OSError, sqlite3.Error):
        return False


def _has_gecko_yt_session(db_path: Path) -> bool:
    try:
        with tempfile.TemporaryDirectory(prefix="kcromecast-cookies-") as tmp:
            copy_path = _copy_sqlite_db(db_path, Path(tmp))
            with closing(sqlite3.connect(f"file:{copy_path}?mode=ro", uri=True)) as conn:
                row = conn.execute(
                    "SELECT 1 FROM moz_cookies "
                    "WHERE host IN ('.youtube.com', 'youtube.com', 'music.youtube.com', '.music.youtube.com') "
                    "AND name IN ('SAPISID', '__Secure-3PAPISID') "
                    "AND value != '' "
                    "LIMIT 1"
                ).fetchone()
                return row is not None
    except (OSError, sqlite3.Error):
        return False


def _read_keystore_secret(key_spec: tuple[str, str, str]) -> bytes:
    candidates = [key_spec]
    for fallback in (
        ("Chrome Keys", "Chrome Safe Storage", "chrome"),
        ("Chromium Keys", "Chromium Safe Storage", "chromium"),
    ):
        if fallback not in candidates:
            candidates.append(fallback)

    kwallet = shutil.which("kwallet-query")
    if kwallet:
        for folder, entry, _ in candidates:
            try:
                result = subprocess.run(
                    [kwallet, "-r", entry, "-f", folder, "kdewallet"],
                    capture_output=True,
                    timeout=5,
                )
                secret = result.stdout.rstrip(b"\r\n")
                if result.returncode == 0 and secret and not secret.startswith(b"Failed to read"):
                    return secret
            except (OSError, subprocess.SubprocessError):
                pass

    secret_tool = shutil.which("secret-tool")
    if secret_tool:
        for _, _, app in candidates:
            try:
                result = subprocess.run(
                    [secret_tool, "lookup", "application", app],
                    capture_output=True,
                    timeout=5,
                )
                secret = result.stdout.rstrip(b"\r\n")
                if result.returncode == 0 and secret:
                    return secret
            except (OSError, subprocess.SubprocessError):
                pass
    return b""


def _read_chromium_cookies(db_path: Path, key_spec: tuple[str, str, str]) -> dict[str, str]:
    with tempfile.TemporaryDirectory(prefix="kcromecast-cookies-") as tmp:
        copy_path = _copy_sqlite_db(db_path, Path(tmp))
        with closing(sqlite3.connect(f"file:{copy_path}?mode=ro", uri=True)) as conn:
            meta_row = conn.execute("SELECT value FROM meta WHERE key = 'version'").fetchone()
            meta_version = int(meta_row[0]) if meta_row and str(meta_row[0]).isdigit() else 0
            placeholders = ",".join("?" for _ in _YOUTUBE_COOKIE_HOSTS)
            rows = conn.execute(
                f"SELECT host_key, name, value, encrypted_value FROM cookies "
                f"WHERE host_key IN ({placeholders}) "
                f"ORDER BY CASE host_key WHEN 'music.youtube.com' THEN 2 WHEN '.youtube.com' THEN 1 ELSE 0 END",
                _YOUTUBE_COOKIE_HOSTS,
            ).fetchall()

    needs_v11 = any(
        name in _ALLOWED_COOKIE_NAMES and not value and isinstance(enc, (bytes, bytearray)) and bytes(enc).startswith(b"v11")
        for _, name, value, enc in rows
    )
    secret = _read_keystore_secret(key_spec) if needs_v11 else b""

    cookies: dict[str, str] = {}
    for host_key, name, value, enc in rows:
        if name not in _ALLOWED_COOKIE_NAMES:
            continue
        if isinstance(value, str) and value:
            cookies[name] = value
            continue
        if isinstance(enc, (bytes, bytearray)) and enc:
            try:
                decoded = decrypt_chromium_cookie(bytes(enc), secret, host_key=host_key, meta_version=meta_version)
            except ValueError:
                continue
            if decoded:
                cookies[name] = decoded
    return cookies


def _read_gecko_cookies(db_path: Path) -> dict[str, str]:
    with tempfile.TemporaryDirectory(prefix="kcromecast-cookies-") as tmp:
        copy_path = _copy_sqlite_db(db_path, Path(tmp))
        with closing(sqlite3.connect(f"file:{copy_path}?mode=ro", uri=True)) as conn:
            placeholders = ",".join("?" for _ in _YOUTUBE_COOKIE_HOSTS)
            rows = conn.execute(
                f"SELECT host, name, value FROM moz_cookies "
                f"WHERE host IN ({placeholders}) "
                f"ORDER BY CASE host WHEN 'music.youtube.com' THEN 2 WHEN '.youtube.com' THEN 1 ELSE 0 END",
                _YOUTUBE_COOKIE_HOSTS,
            ).fetchall()
    cookies: dict[str, str] = {}
    for _, name, value in rows:
        if name in _ALLOWED_COOKIE_NAMES and isinstance(value, str) and value:
            cookies[name] = value
    return cookies


def _runs_text(obj) -> str:
    if isinstance(obj, str):
        return obj
    if not isinstance(obj, dict):
        return ""
    if isinstance(obj.get("simpleText"), str):
        return obj["simpleText"]
    runs = obj.get("runs")
    if isinstance(runs, list):
        return "".join(str(r.get("text", "")) for r in runs if isinstance(r, dict))
    return ""


def _parse_duration_text(text: str) -> float:
    if not isinstance(text, str):
        return 0.0
    parts = text.strip().split(":")
    if not 2 <= len(parts) <= 3 or not all(p.isdigit() for p in parts):
        return 0.0
    total = 0
    for part in parts:
        total = total * 60 + int(part)
    return float(total)


def _walk_dicts(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk_dicts(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_dicts(item)


def _is_innertube_logged_in(data: dict) -> bool:
    ctx = data.get("responseContext")
    if not isinstance(ctx, dict):
        return False
    for group in ctx.get("serviceTrackingParams") or []:
        if not isinstance(group, dict):
            continue
        for param in group.get("params") or []:
            if isinstance(param, dict) and param.get("key") == "LOGGED_IN":
                return str(param.get("value")) == "1"
    return False


def _extract_account_name(data: dict) -> str | None:
    for node in _walk_dicts(data):
        header = node.get("activeAccountHeaderRenderer")
        if isinstance(header, dict):
            name = _runs_text(header.get("accountName")).strip()
            return name or "YouTube Music"
    return None


def _extract_like_status(data: dict, video_id: str) -> str | None:
    fallback = None
    for node in _walk_dicts(data):
        renderer = node.get("likeButtonRenderer")
        if not isinstance(renderer, dict):
            continue
        raw_status = renderer.get("likeStatus")
        if raw_status not in ("LIKE", "DISLIKE", "INDIFFERENT"):
            continue
        mapped = "like" if raw_status == "LIKE" else "dislike" if raw_status == "DISLIKE" else ""
        target = renderer.get("target")
        if isinstance(target, dict) and target.get("videoId") == video_id:
            return mapped
        if fallback is None:
            fallback = mapped
    return fallback


def _extract_innertube_queue(data: dict, limit: int = 25, current_video_id: str = "") -> list[dict]:
    items: list[dict] = []
    seen_limit = max(1, min(50, int(limit)))
    cur_vid = validate_video_id(current_video_id)
    for node in _walk_dicts(data):
        renderer = node.get("playlistPanelVideoRenderer")
        if not isinstance(renderer, dict):
            continue
        vid = validate_video_id(renderer.get("videoId"))
        if not vid:
            continue
        title = _runs_text(renderer.get("title")).strip()
        byline_obj = renderer.get("longBylineText") or renderer.get("shortBylineText") or {}
        byline_raw = _runs_text(byline_obj)
        segments = [seg.strip() for seg in byline_raw.split("•") if seg.strip()]
        artist = segments[0] if segments else ""
        album = segments[1] if len(segments) >= 2 and not re.fullmatch(r"\d{4}", segments[1]) else ""
        duration = _parse_duration_text(_runs_text(renderer.get("lengthText")))
        selected = bool(renderer.get("selected", False)) or (bool(cur_vid) and vid == cur_vid)
        items.append({
            "id": vid,
            "title": title,
            "artist": artist,
            "album": album,
            "duration": duration,
            "current": selected,
            "url": f"https://music.youtube.com/watch?v={vid}",
        })
        if len(items) >= seen_limit:
            break
    return items


class YouTubeAccount:
    def __init__(
        self,
        on_change,
        redirect_uri: str = "http://127.0.0.1:17844/youtube/callback",
        path: Path | str | None = None,
    ):
        self.path = Path(path) if path is not None else youtube_path()
        self.on_change = on_change
        self.redirect_uri = redirect_uri
        self.lock = threading.RLock()
        self.api_lock = threading.RLock()
        self.http = requests.Session()
        self.credentials = read_json(self.path)
        self.pending: dict | None = None
        self.error = ""
        self.retry_at = 0.0
        self.retry_message = "YouTube is busy. Try again later."
        self.closed = False
        self._ratings: dict[str, tuple[str, float]] = {}
        self._inflight: set[str] = set()
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="youtube")
        self._browsers_cache: list[dict] = []
        self._browsers_checked_at = 0.0
        self._browser_targets: dict[str, tuple[str, str, Path, tuple[str, str, str] | None]] = {}

    def _auth_mode(self, credentials: dict | None = None) -> str:
        creds = credentials if credentials is not None else self.credentials
        mode = creds.get("auth_mode")
        if mode == "browser":
            cookies = creds.get("cookies")
            if isinstance(cookies, dict) and any(cookies.get(name) for name in _SESSION_COOKIE_NAMES):
                return "browser"
            return ""
        if creds.get("refresh_token"):
            return "oauth"
        return ""

    def is_connected(self) -> bool:
        with self.lock:
            return bool(self._auth_mode())

    def detect_browsers(self, force: bool = False) -> list[dict]:
        now = time.monotonic()
        with self.lock:
            if not force and self._browsers_checked_at and (now - self._browsers_checked_at) < _BROWSER_CACHE_TTL:
                return [dict(item) for item in self._browsers_cache]

        default_slug = detect_default_browser()
        xdg_cfg = xdg_path("XDG_CONFIG_HOME", ".config")
        discovered: list[tuple[tuple, dict]] = []
        targets: dict[str, tuple[str, str, Path, tuple[str, str, str] | None]] = {}
        seen_paths: set[Path] = set()

        for slug, display_name, key_spec, xdg_rel_dirs, base_dirs in _CHROMIUM_BROWSERS:
            roots = [xdg_cfg / rel for rel in xdg_rel_dirs] + [Path(raw).expanduser() for raw in base_dirs]
            for base in roots:
                if not base.is_dir():
                    continue
                profile_dirs = []
                default_dir = base / "Default"
                if default_dir.is_dir():
                    profile_dirs.append(default_dir)
                try:
                    profile_dirs.extend(
                        sorted(p for p in base.iterdir() if p.is_dir() and p.name.startswith("Profile "))
                    )
                except OSError:
                    continue
                for prof in profile_dirs:
                    db_path = prof / "Cookies"
                    if not db_path.is_file():
                        continue
                    try:
                        resolved = db_path.resolve()
                    except OSError:
                        resolved = db_path
                    if resolved in seen_paths:
                        continue
                    seen_paths.add(resolved)
                    browser_id = f"{slug}:{prof.name}"
                    if browser_id in targets:
                        browser_id = f"{slug}:{prof.name}:alt"
                    has_session = _has_chromium_yt_session(db_path)
                    is_default = slug == default_slug
                    is_default_profile = prof.name == "Default"
                    entry = {
                        "id": browser_id,
                        "browser": display_name,
                        "profile": prof.name,
                        "has_session": has_session,
                        "is_default": is_default,
                    }
                    sort_key = (
                        not (has_session and is_default),
                        not has_session,
                        not is_default,
                        not is_default_profile,
                        display_name.casefold(),
                        prof.name.casefold(),
                    )
                    discovered.append((sort_key, entry))
                    targets[browser_id] = ("chromium", display_name, db_path, key_spec)

        for slug, display_name, xdg_rel_dirs, base_dirs in _GECKO_BROWSERS:
            roots = [xdg_cfg / rel for rel in xdg_rel_dirs] + [Path(raw).expanduser() for raw in base_dirs]
            for base in roots:
                if not base.is_dir():
                    continue
                default_profiles = _gecko_default_profile_paths(base)
                try:
                    entries = sorted(p for p in base.iterdir() if p.is_dir())
                except OSError:
                    continue
                for prof in entries:
                    db_path = prof / "cookies.sqlite"
                    if not db_path.is_file():
                        continue
                    try:
                        resolved = db_path.resolve()
                        prof_resolved = prof.resolve()
                    except OSError:
                        resolved = db_path
                        prof_resolved = prof
                    if resolved in seen_paths:
                        continue
                    seen_paths.add(resolved)
                    browser_id = f"{slug}:{prof.name}"
                    if browser_id in targets:
                        browser_id = f"{slug}:{prof.name}:alt"
                    has_session = _has_gecko_yt_session(db_path)
                    is_default = slug == default_slug
                    is_default_profile = prof_resolved in default_profiles
                    entry = {
                        "id": browser_id,
                        "browser": display_name,
                        "profile": prof.name,
                        "has_session": has_session,
                        "is_default": is_default,
                    }
                    sort_key = (
                        not (has_session and is_default),
                        not has_session,
                        not is_default,
                        not is_default_profile,
                        display_name.casefold(),
                        prof.name.casefold(),
                    )
                    discovered.append((sort_key, entry))
                    targets[browser_id] = ("gecko", display_name, db_path, None)

        discovered.sort(key=lambda pair: pair[0])
        ordered = [entry for _, entry in discovered]
        with self.lock:
            self._browsers_cache = ordered
            self._browser_targets = targets
            self._browsers_checked_at = time.monotonic()
            return [dict(item) for item in ordered]

    def public_state(self) -> dict:
        browsers = self.detect_browsers(force=False)
        with self.lock:
            mode = self._auth_mode()
            connected = bool(mode)
            configured = bool(mode or self.credentials.get("client_id"))
            browser_name = str(self.credentials.get("browser_name") or "") if mode == "browser" else ""
            account = str(self.credentials.get("account") or "") if mode == "browser" else ""
            return {
                "connected": connected,
                "configured": configured,
                "mode": mode,
                "browser": browser_name,
                "account": account,
                "browsers": browsers,
                "client_id": self.credentials.get("client_id", ""),
                "redirect_uri": self.redirect_uri,
                "error": self.error,
            }

    def _innertube_headers(self, cookies: dict[str, str]) -> dict[str, str]:
        auth = build_sapisidhash_header(cookies, YTM_ORIGIN)
        if not auth:
            raise ValueError("YouTube Music session is missing required cookies.")
        return {
            "Authorization": auth,
            "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items()),
            "Origin": YTM_ORIGIN,
            "X-Origin": YTM_ORIGIN,
            "Referer": YTM_ORIGIN + "/",
            "X-Goog-AuthUser": "0",
            "Content-Type": "application/json",
            "User-Agent": YTM_USER_AGENT,
        }

    def _innertube_request(self, endpoint: str, body: dict, cookies: dict[str, str] | None = None) -> dict:
        if cookies is None:
            with self.lock:
                cookies = dict(self.credentials.get("cookies") or {})
        headers = self._innertube_headers(cookies)
        payload = {"context": YTM_CLIENT_CONTEXT, **body}
        response = self.http.post(
            YTM_API_BASE + endpoint,
            params={"prettyPrint": "false"},
            headers=headers,
            json=payload,
            timeout=10,
        )
        if response.status_code in (401, 403):
            raise PermissionError("YouTube Music session expired.")
        if response.status_code == 429:
            self.retry_at = time.monotonic() + 60
            self.retry_message = "YouTube is busy. Try again later."
            raise ValueError(self.retry_message)
        if response.status_code >= 400:
            raise ValueError("YouTube did not respond. Try again.")
        try:
            data = response.json()
        except ValueError:
            raise ValueError("YouTube did not respond. Try again.") from None
        if not isinstance(data, dict):
            raise ValueError("YouTube did not respond. Try again.")
        return data

    def _import_cookies_for(self, browser_id: str | None) -> tuple[str, str, dict[str, str]]:
        browsers = self.detect_browsers(force=True)
        with self.lock:
            targets = dict(self._browser_targets)

        selected_id = browser_id
        if not selected_id:
            signed_in = next((b["id"] for b in browsers if b["has_session"]), None)
            if not signed_in:
                raise ValueError("Sign in to YouTube Music in your browser first, then try again.")
            selected_id = signed_in

        target = targets.get(selected_id)
        if not target:
            raise ValueError("Selected browser profile was not found.")
        family, display_name, db_path, key_spec = target
        try:
            if family == "chromium":
                cookies = _read_chromium_cookies(db_path, key_spec or ("Chrome Keys", "Chrome Safe Storage", "chrome"))
            else:
                cookies = _read_gecko_cookies(db_path)
        except (OSError, sqlite3.Error, ValueError):
            raise ValueError(f"Could not read YouTube session from {display_name}.") from None

        if not any(cookies.get(name) for name in _SESSION_COOKIE_NAMES):
            raise ValueError(f"No signed-in YouTube Music session found in {display_name}.")
        return selected_id, display_name, cookies

    def connect_from_browser(self, browser_id: str | None = None) -> dict:
        with self.api_lock:
            selected_id, display_name, cookies = self._import_cookies_for(browser_id)
            try:
                menu_data = self._innertube_request("account/account_menu", {}, cookies=cookies)
            except (requests.RequestException, PermissionError, ValueError):
                raise ValueError(
                    f"Could not verify the YouTube Music session from {display_name}. Make sure you are signed in."
                ) from None
            account_name = _extract_account_name(menu_data)
            if not account_name:
                raise ValueError(
                    f"Sign in to YouTube Music in {display_name} first, then try again."
                )
            with self.lock:
                client_id = self.credentials.get("client_id", "")
                creds = {
                    "auth_mode": "browser",
                    "browser_id": selected_id,
                    "browser_name": display_name,
                    "account": account_name,
                    "cookies": cookies,
                }
                if client_id:
                    creds["client_id"] = client_id
                write_json(self.path, creds)
                self.credentials = creds
                self._ratings.clear()
                self.error = ""
                self.retry_at = 0.0
        self.on_change()
        return self.public_state()

    def _reimport_browser_session(self) -> bool:
        with self.lock:
            browser_id = self.credentials.get("browser_id")
        if not isinstance(browser_id, str) or not browser_id:
            return False
        try:
            self.connect_from_browser(browser_id)
            return True
        except ValueError:
            return False

    def _browser_api(self, endpoint: str, body: dict, require_logged_in: bool = True) -> dict:
        with self.api_lock:
            if time.monotonic() < self.retry_at:
                raise ValueError(self.retry_message)
            for attempt in range(2):
                try:
                    data = self._innertube_request(endpoint, body)
                    if require_logged_in and endpoint == "next" and not _is_innertube_logged_in(data) and _extract_like_status(data, body.get("videoId", "")) is None:
                        raise PermissionError("YouTube Music session expired.")
                    return data
                except PermissionError:
                    if attempt == 0 and self._reimport_browser_session():
                        continue
                    with self.lock:
                        self.error = "YouTube Music session expired. Reconnect from your browser."
                    self.on_change()
                    raise ValueError("YouTube Music session expired. Reconnect from your browser.") from None
                except requests.RequestException:
                    raise ValueError("YouTube did not respond. Try again.") from None
        raise ValueError("YouTube Music session expired. Reconnect from your browser.")

    def start_auth(self, client_id: str, client_secret: str = "") -> str:
        clean_id = client_id.strip() if isinstance(client_id, str) else ""
        clean_secret = client_secret.strip() if isinstance(client_secret, str) else ""
        if not _valid_oauth_value(clean_id, min_length=6):
            raise ValueError("Enter a valid Google OAuth Client ID.")
        if clean_secret and not _valid_oauth_value(clean_secret, min_length=1):
            raise ValueError("Enter a valid Google OAuth Client Secret.")
        verifier = secrets.token_urlsafe(64)
        state = secrets.token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()
        ).decode().rstrip("=")
        with self.lock:
            self.pending = {
                "state": state,
                "verifier": verifier,
                "client_id": clean_id,
                "client_secret": clean_secret,
                "expires": time.monotonic() + 600,
            }
            if not self._auth_mode():
                self.credentials = {"client_id": clean_id}
                write_json(self.path, self.credentials)
        self.on_change()
        return AUTH_URL + "?" + urlencode(
            {
                "client_id": clean_id,
                "redirect_uri": self.redirect_uri,
                "response_type": "code",
                "scope": YOUTUBE_SCOPE,
                "access_type": "offline",
                "prompt": "consent",
                "state": state,
                "code_challenge_method": "S256",
                "code_challenge": challenge,
            }
        )

    def finish_auth(self, code: str, state: str) -> tuple[bool, str]:
        with self.lock:
            pending = self.pending
            self.pending = None  # Single-use callback, including denials and mismatches.
            valid_state = (
                bool(pending)
                and time.monotonic() <= pending["expires"]
                and isinstance(state, str)
                and state.isascii()
                and secrets.compare_digest(state, pending["state"])
            )
        if not valid_state:
            return False, "YouTube sign-in expired. Try again."
        if not isinstance(code, str) or not code.strip():
            return False, "YouTube sign-in was cancelled."
        payload = {
            "grant_type": "authorization_code",
            "code": code.strip(),
            "client_id": pending["client_id"],
            "code_verifier": pending["verifier"],
            "redirect_uri": self.redirect_uri,
        }
        if pending["client_secret"]:
            payload["client_secret"] = pending["client_secret"]
        with self.api_lock:
            try:
                response = self.http.post(TOKEN_URL, data=payload, timeout=10)
                response.raise_for_status()
                data = response.json()
                self._save_tokens(data, pending["client_id"], pending["client_secret"])
            except (requests.RequestException, ValueError, KeyError):
                return False, "Could not sign in to YouTube. Check the Client ID and redirect URI."
        self.on_change()
        return True, "YouTube connected."

    def _save_tokens(
        self,
        data: dict,
        client_id: str | None = None,
        client_secret: str | None = None,
    ) -> None:
        if not isinstance(data, dict) or not data.get("access_token"):
            raise ValueError("Missing access token")
        with self.lock:
            credentials = dict(self.credentials)
            credentials["auth_mode"] = "oauth"
            for browser_key in ("cookies", "browser_id", "browser_name", "account"):
                credentials.pop(browser_key, None)
            credentials.update(
                access_token=data["access_token"],
                expires_at=time.time() + float(data.get("expires_in", 3600)),
            )
            if client_id is not None:
                credentials["client_id"] = client_id
                # Never retain an old account's refresh token or secret on a new auth.
                credentials.pop("refresh_token", None)
                credentials.pop("client_secret", None)
                if client_secret:
                    credentials["client_secret"] = client_secret
                self._ratings.clear()
            if data.get("refresh_token"):
                credentials["refresh_token"] = data["refresh_token"]
            if not credentials.get("refresh_token"):
                raise ValueError("Missing refresh token")
            write_json(self.path, credentials)
            self.credentials = credentials
            self.error = ""
            self.retry_at = 0.0

    def disconnect(self) -> None:
        with self.api_lock:
            with self.lock:
                client_id = self.credentials.get("client_id", "")
                self.credentials = {"client_id": client_id} if client_id else {}
                self.pending = None
                self._ratings.clear()
                self.error = ""
                self.retry_at = 0.0
                write_json(self.path, self.credentials)
        self.on_change()

    def _access_token(self) -> str:
        with self.lock:
            credentials = dict(self.credentials)
        if not credentials.get("refresh_token"):
            raise ValueError("Connect your YouTube account first.")
        if credentials.get("expires_at", 0) > time.time() + 45 and credentials.get("access_token"):
            return credentials["access_token"]
        payload = {
            "grant_type": "refresh_token",
            "refresh_token": credentials["refresh_token"],
            "client_id": credentials["client_id"],
        }
        if credentials.get("client_secret"):
            payload["client_secret"] = credentials["client_secret"]
        response = self.http.post(TOKEN_URL, data=payload, timeout=10)
        if response.status_code in (400, 401):
            with self.lock:
                client_id = credentials.get("client_id", "")
                self.credentials = {"client_id": client_id} if client_id else {}
                self._ratings.clear()
                self.error = "YouTube sign-in expired. Try again."
                write_json(self.path, self.credentials)
            self.on_change()
            raise ValueError("YouTube sign-in expired. Try again.")
        response.raise_for_status()
        self._save_tokens(response.json())
        with self.lock:
            return self.credentials["access_token"]

    def _api(self, method: str, endpoint: str, **kwargs) -> dict:
        with self.api_lock:
            if time.monotonic() < self.retry_at:
                raise ValueError(self.retry_message)
            for attempt in range(2):
                token = self._access_token()
                response = self.http.request(
                    method,
                    API_BASE + endpoint,
                    headers={"Authorization": "Bearer " + token},
                    timeout=10,
                    **kwargs,
                )
                if response.status_code == 401 and attempt == 0:
                    with self.lock:
                        self.credentials["expires_at"] = 0
                    continue
                if response.status_code == 429:
                    self.retry_at = time.monotonic() + 60
                    self.retry_message = "YouTube is busy. Try again later."
                    raise ValueError(self.retry_message)
                if response.status_code == 403:
                    quota = False
                    try:
                        body = response.json()
                        errors = (body.get("error") or {}).get("errors") or []
                        quota = any(
                            isinstance(err, dict)
                            and err.get("reason") in ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded")
                            for err in errors
                        )
                    except ValueError:
                        quota = False
                    if quota:
                        self.retry_at = time.monotonic() + 3600
                        self.retry_message = "YouTube API quota is exhausted. Try again later."
                        raise ValueError(self.retry_message)
                    raise ValueError("YouTube rejected this request. Check your OAuth permissions.")
                if response.status_code >= 400:
                    raise ValueError("YouTube did not respond. Try again.")
                if response.status_code == 204 or not response.content:
                    return {}
                try:
                    data = response.json()
                except ValueError:
                    raise ValueError("YouTube did not respond. Try again.") from None
                if not isinstance(data, dict):
                    raise ValueError("YouTube did not respond. Try again.")
                return data
        raise ValueError("YouTube sign-in expired. Try again.")

    def _store_rating(self, video_id: str, rating: str) -> None:
        normalized = rating if rating in ("like", "dislike") else ""
        with self.lock:
            if len(self._ratings) >= _RATING_CACHE_MAX and video_id not in self._ratings:
                self._ratings.pop(next(iter(self._ratings)))
            self._ratings[video_id] = (normalized, time.monotonic())

    def get_rating(self, video_id: str) -> str:
        vid = validate_video_id(video_id)
        if not vid or not self.is_connected():
            return ""
        now = time.monotonic()
        with self.lock:
            cached = self._ratings.get(vid)
            if cached and (now - cached[1]) < _RATING_CACHE_TTL:
                return cached[0]
            stale = cached[0] if cached else ""
            should_fetch = (
                not self.closed
                and vid not in self._inflight
                and now >= self.retry_at
            )
            if should_fetch:
                self._inflight.add(vid)
                try:
                    self._pool.submit(self._fetch_rating, vid)
                except RuntimeError:
                    self._inflight.discard(vid)
        return stale

    def _fetch_rating(self, video_id: str) -> None:
        try:
            with self.lock:
                mode = self._auth_mode()
            if mode == "browser":
                data = self._browser_api("next", {"videoId": video_id})
                parsed = _extract_like_status(data, video_id)
                if parsed is not None:
                    self._store_rating(video_id, parsed)
                    self.on_change()
            elif mode == "oauth":
                data = self._api("GET", "videos/getRating", params={"id": video_id})
                items = data.get("items") or []
                raw = items[0].get("rating", "") if items and isinstance(items[0], dict) else ""
                self._store_rating(video_id, raw)
                self.on_change()
        except (requests.RequestException, ValueError):
            LOG.debug("Could not fetch YouTube track rating", exc_info=True)
        finally:
            with self.lock:
                self._inflight.discard(video_id)

    def rate(self, video_id: str, rating: str) -> None:
        vid = validate_video_id(video_id)
        if not vid:
            raise ValueError("Track cannot be rated.")
        if rating not in ("like", "dislike", "none"):
            raise ValueError("Invalid rating")
        with self.lock:
            mode = self._auth_mode()
        if not mode:
            raise ValueError("Connect your YouTube account first.")
        if mode == "browser":
            endpoint = {
                "like": "like/like",
                "dislike": "like/dislike",
                "none": "like/removelike",
            }[rating]
            self._browser_api(endpoint, {"target": {"videoId": vid}}, require_logged_in=False)
        else:
            try:
                self._api("POST", "videos/rate", params={"id": vid, "rating": rating})
            except requests.RequestException:
                raise ValueError("YouTube did not respond. Try again.") from None
        self._store_rating(vid, rating)
        with self.lock:
            self.error = ""
        self.on_change()

    def queue_for_playlist(self, list_id: str, limit: int = 25, video_id: str = "") -> list[dict]:
        with self.lock:
            mode = self._auth_mode()
        if not mode:
            return []
        try:
            max_results = max(1, min(50, int(limit)))
        except (TypeError, ValueError):
            max_results = 25

        if mode == "browser":
            vid = validate_video_id(video_id)
            valid_list = list_id if isinstance(list_id, str) and _PLAYLIST_ID_RE.match(list_id) else ""
            if not valid_list and not vid:
                return []
            body: dict[str, str] = {}
            if valid_list:
                body["playlistId"] = valid_list
            if vid:
                body["videoId"] = vid
            try:
                data = self._browser_api("next", body, require_logged_in=False)
            except (requests.RequestException, ValueError):
                return []
            return _extract_innertube_queue(data, limit=max_results, current_video_id=vid)

        if (
            not isinstance(list_id, str)
            or not _PLAYLIST_ID_RE.match(list_id)
            or list_id.startswith(_DYNAMIC_LIST_PREFIXES)
        ):
            return []
        try:
            data = self._api(
                "GET",
                "playlistItems",
                params={
                    "part": "snippet,contentDetails",
                    "playlistId": list_id,
                    "maxResults": max_results,
                },
            )
        except (requests.RequestException, ValueError):
            return []
        items = []
        for entry in data.get("items") or []:
            if not isinstance(entry, dict):
                continue
            snippet = entry.get("snippet") if isinstance(entry.get("snippet"), dict) else {}
            details = entry.get("contentDetails") if isinstance(entry.get("contentDetails"), dict) else {}
            resource = snippet.get("resourceId") if isinstance(snippet.get("resourceId"), dict) else {}
            vid = validate_video_id(details.get("videoId") or resource.get("videoId"))
            if not vid:
                continue
            artist = snippet.get("videoOwnerChannelTitle") or snippet.get("channelTitle") or ""
            if isinstance(artist, str) and artist.endswith(" - Topic"):
                artist = artist[:-8]
            items.append(
                {
                    "id": vid,
                    "title": str(snippet.get("title") or ""),
                    "artist": str(artist or ""),
                    "album": "",
                    "duration": 0.0,
                    "current": False,
                    "url": f"https://music.youtube.com/watch?v={vid}",
                }
            )
        return items

    def close(self) -> None:
        with self.lock:
            self.closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)
        self.http.close()

    stop = close
