"""Persistent Cast connections and an authenticated, loopback-only UI API.

SPDX-License-Identifier: GPL-3.0-or-later
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs
import json
import logging
import math
from pathlib import Path
import secrets
import signal
import threading
import time

import pychromecast
from pychromecast.controllers import BaseController
from pychromecast.controllers.media import (
    CMD_SUPPORT_DISLIKE,
    CMD_SUPPORT_EDIT_TRACKS,
    CMD_SUPPORT_FOLLOW,
    CMD_SUPPORT_LIKE,
    CMD_SUPPORT_PAUSE,
    CMD_SUPPORT_PLAYBACK_RATE,
    CMD_SUPPORT_QUEUE_NEXT,
    CMD_SUPPORT_QUEUE_PREV,
    CMD_SUPPORT_QUEUE_REPEAT_ALL,
    CMD_SUPPORT_QUEUE_REPEAT_ONE,
    CMD_SUPPORT_QUEUE_SHUFFLE,
    CMD_SUPPORT_SEEK,
    CMD_SUPPORT_SKIP_AD,
    CMD_SUPPORT_SKIP_BACKWARD,
    CMD_SUPPORT_SKIP_FORWARD,
    CMD_SUPPORT_STREAM_MUTE,
    CMD_SUPPORT_STREAM_TRANSFER,
    CMD_SUPPORT_STREAM_VOLUME,
    CMD_SUPPORT_UNFOLLOW,
    MediaController,
)
from pychromecast.discovery import AbstractCastListener, CastBrowser
from pychromecast.error import RequestFailed, RequestTimeout
from pychromecast.response_handler import WaitResponse
from zeroconf import Zeroconf

from . import __version__
from .artwork import ArtworkCache
from .sleep import SleepTimer
from .storage import read_json, write_json
from .paths import CONFIG_DIR, CACHE_DIR
from .youtube import YOUTUBE_APP_IDS, YouTubeAccount, track_url_for, validate_video_id

LOG = logging.getLogger("kcromecast")
CONFIG = CONFIG_DIR / "service.json"
CACHE = CACHE_DIR / "artwork"
ACTIVE = {"PLAYING", "PAUSED", "BUFFERING"}
SUPPORTED_COMMAND_BITS = (
    (CMD_SUPPORT_PAUSE, "pause"),
    (CMD_SUPPORT_SEEK, "seek"),
    (CMD_SUPPORT_STREAM_VOLUME, "stream_volume"),
    (CMD_SUPPORT_STREAM_MUTE, "stream_mute"),
    (CMD_SUPPORT_SKIP_FORWARD, "skip_forward"),
    (CMD_SUPPORT_SKIP_BACKWARD, "skip_backward"),
    (CMD_SUPPORT_QUEUE_NEXT, "queue_next"),
    (CMD_SUPPORT_QUEUE_PREV, "queue_prev"),
    (CMD_SUPPORT_QUEUE_SHUFFLE, "queue_shuffle"),
    (CMD_SUPPORT_SKIP_AD, "skip_ad"),
    (CMD_SUPPORT_QUEUE_REPEAT_ALL, "queue_repeat_all"),
    (CMD_SUPPORT_QUEUE_REPEAT_ONE, "queue_repeat_one"),
    (CMD_SUPPORT_EDIT_TRACKS, "edit_tracks"),
    (CMD_SUPPORT_PLAYBACK_RATE, "playback_rate"),
    (CMD_SUPPORT_LIKE, "like"),
    (CMD_SUPPORT_DISLIKE, "dislike"),
    (CMD_SUPPORT_FOLLOW, "follow"),
    (CMD_SUPPORT_UNFOLLOW, "unfollow"),
    (CMD_SUPPORT_STREAM_TRANSFER, "stream_transfer"),
)
REPEAT_TO_CAST = {
    "off": "REPEAT_OFF",
    "track": "REPEAT_SINGLE",
    "context": "REPEAT_ALL",
}
CAST_TO_REPEAT = {
    "REPEAT_OFF": ("off", None),
    "REPEAT_SINGLE": ("track", None),
    "REPEAT_ALL": ("context", None),
    "REPEAT_ALL_AND_SHUFFLE": ("context", True),
}


def disconnect_cast(cast):
    # PyChromecast's zero-timeout disconnect signals the thread correctly, then
    # join(0) raises while it is still exiting. This is normal asynchronous close.
    try:
        cast.disconnect(timeout=0)
    except (TimeoutError, RuntimeError):
        pass


def service_name(app):
    name = str(app or "").casefold()
    if "spotify" in name:
        return "spotify"
    if "youtube" in name:
        return "youtube_music" if "music" in name else "youtube"
    return "cast"


def metadata_text(value):
    if isinstance(value, list):
        return ", ".join(filter(None, (metadata_text(item) for item in value)))
    if isinstance(value, dict):
        return str(value.get("name") or "")
    return str(value or "")


def finite(value, default=0.0):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (ValueError, TypeError):
        return default


def artwork_url(images):
    if not isinstance(images, list):
        return ""
    candidates = sorted((image for image in images if isinstance(image, dict)),
                        key=lambda image: finite(image.get("width")), reverse=True)
    for image in candidates:
        url = image.get("url")
        if not isinstance(url, str):
            continue
        try:
            parsed = urlsplit(url)
            if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password:
                return url
        except ValueError:
            continue
    return ""


def decode_supported_commands(mask):
    try:
        bits = int(mask or 0)
    except (ValueError, TypeError):
        return []
    return [name for bit, name in SUPPORTED_COMMAND_BITS if bits & bit]


def normalize_tracks(raw_tracks):
    if not isinstance(raw_tracks, list):
        return []
    result = []
    for item in raw_tracks:
        if not isinstance(item, dict):
            continue
        track_id = item.get("trackId")
        track_type = item.get("type")
        if not isinstance(track_id, int) or isinstance(track_id, bool) or track_type not in ("TEXT", "AUDIO"):
            continue
        language = str(item.get("language") or "")
        name = str(item.get("name") or language or f"Track {track_id}")
        result.append({"id": track_id, "type": track_type, "name": name, "language": language})
    return result


def normalize_active_tracks(raw_active):
    if not isinstance(raw_active, list):
        return []
    return [item for item in raw_active if isinstance(item, int) and not isinstance(item, bool)]


def track_key_for(media):
    if not isinstance(media, dict) or not media.get("title"):
        return ""
    return "\0".join(str(media.get(key, "")) for key in ("title", "artist", "duration"))


def parse_caf_rating(status_data):
    states = status_data.get("userActionStates")
    if not isinstance(states, list):
        media = status_data.get("media")
        states = media.get("userActionStates") if isinstance(media, dict) else None
    if not isinstance(states, list):
        return None
    for entry in states:
        if not isinstance(entry, dict):
            continue
        action = str(entry.get("userAction") or "").upper()
        if action == "LIKE":
            return "like"
        if action == "DISLIKE":
            return "dislike"
    return ""


def normalize_queue_item(item, current_item_id=None, app_id=""):
    if not isinstance(item, dict):
        return None
    item_id = item.get("itemId")
    media = item.get("media") if isinstance(item.get("media"), dict) else {}
    metadata = media.get("metadata") if isinstance(media.get("metadata"), dict) else {}
    title = metadata_text(metadata.get("title"))
    artist = metadata_text(metadata.get("artist") or metadata.get("artists") or metadata.get("albumArtist"))
    album = metadata_text(metadata.get("albumName") or metadata.get("album"))
    duration = max(0, finite(media.get("duration")))
    url = track_url_for(app_id, media.get("contentId")) if app_id else ""
    return {
        "id": item_id if isinstance(item_id, int) and not isinstance(item_id, bool) else str(item_id or ""),
        "title": title,
        "artist": artist,
        "album": album,
        "duration": duration,
        "current": item_id is not None and item_id == current_item_id,
        "url": url,
    }


def _safe_int_mask(value):
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return 0


def _safe_str(value):
    return value if isinstance(value, str) else ""


def media_snapshot(status):
    """Normalize receiver data; never expose media URLs, tokens or session IDs."""
    metadata = status.media_metadata if isinstance(status.media_metadata, dict) else {}
    artwork = artwork_url(metadata.get("images"))
    state = status.player_state
    duration = max(0, finite(status.duration))
    position = max(0, finite(status.adjusted_current_time))
    supported = _safe_int_mask(getattr(status, "supported_media_commands", 0))
    rate = finite(getattr(status, "playback_rate", 1.0), 1.0)
    if rate <= 0:
        rate = 1.0
    return {
        "state": state if state in ACTIVE else "IDLE",
        "title": metadata_text(metadata.get("title")),
        "artist": metadata_text(metadata.get("artist") or metadata.get("artists") or metadata.get("albumArtist")),
        "album": metadata_text(metadata.get("albumName") or metadata.get("album")),
        "duration": duration,
        "position": min(position, duration) if duration else position,
        "can_pause": bool(status.supports_pause),
        "can_seek": bool(status.supports_seek and duration > 0),
        "can_next": bool(status.supports_queue_next),
        "can_previous": bool(status.supports_queue_prev),
        "can_playback_rate": bool(supported & CMD_SUPPORT_PLAYBACK_RATE),
        "playback_rate": rate,
        "can_shuffle": bool(supported & CMD_SUPPORT_QUEUE_SHUFFLE),
        "can_repeat": bool(supported & (CMD_SUPPORT_QUEUE_REPEAT_ALL | CMD_SUPPORT_QUEUE_REPEAT_ONE)),
        "can_tracks": bool(supported & CMD_SUPPORT_EDIT_TRACKS),
        "tracks": normalize_tracks(getattr(status, "subtitle_tracks", None)),
        "active_tracks": normalize_active_tracks(getattr(status, "current_subtitle_tracks", None)),
        "artwork_remote": artwork,
    }


@dataclass
class Device:
    id: str
    name: str
    model: str
    group: bool
    cast: object = None
    connected: bool = False
    media: dict = field(default_factory=lambda: {"state": "IDLE"})
    receiver: dict = field(default_factory=lambda: {"volume": 0, "muted": False, "app": ""})
    updated: float = field(default_factory=time.monotonic)
    artwork: str = ""
    artwork_remote: str = ""
    connection: str = "CONNECTING"
    command_lock: threading.Lock = field(default_factory=threading.Lock)
    app_id: str = ""
    content_id: str = ""
    list_id: str = ""
    supported_commands_mask: int = 0
    shuffle: bool = False
    repeat: str = "off"
    caf_rating: str = ""
    queue_items: list = field(default_factory=list)
    current_item_id: int | None = None
    was_playing: bool = False


class MediaExtraController(BaseController):
    """Passive observer for Cast MEDIA_STATUS fields PyChromecast does not store."""

    def __init__(self, manager, device_id, cast):
        super().__init__("urn:x-cast:com.google.cast.media")
        self.manager, self.device_id, self.cast = manager, device_id, cast

    def receive_message(self, _message, data):
        if not isinstance(data, dict) or data.get("type") != "MEDIA_STATUS":
            return False
        statuses = data.get("status")
        if not isinstance(statuses, list) or not statuses or not isinstance(statuses[0], dict):
            return False
        status_data = statuses[0]
        changed = False
        with self.manager.lock:
            device = self.manager.devices.get(self.device_id)
            if not device or device.cast is not self.cast:
                return True
            repeat_mode = status_data.get("repeatMode")
            if repeat_mode in CAST_TO_REPEAT:
                repeat_val, shuffle_override = CAST_TO_REPEAT[repeat_mode]
                if device.repeat != repeat_val:
                    device.repeat = repeat_val
                    changed = True
                if shuffle_override is not None and device.shuffle != shuffle_override:
                    device.shuffle = shuffle_override
                    changed = True
            if isinstance(status_data.get("shuffle"), bool) and device.shuffle != status_data["shuffle"]:
                device.shuffle = status_data["shuffle"]
                changed = True
            if "items" in status_data and isinstance(status_data["items"], list):
                device.queue_items = list(status_data["items"])
                changed = True
            if "currentItemId" in status_data:
                cur = status_data.get("currentItemId")
                cur_id = cur if isinstance(cur, int) and not isinstance(cur, bool) else None
                if device.current_item_id != cur_id:
                    device.current_item_id = cur_id
                    changed = True
            rating = parse_caf_rating(status_data)
            if rating is not None and device.caf_rating != rating:
                device.caf_rating = rating
                changed = True
        if changed:
            self.manager.changed()
        return True

    def channel_disconnected(self):
        with self.manager.lock:
            device = self.manager.devices.get(self.device_id)
            if not device or device.cast is not self.cast:
                return
            device.queue_items = []
            device.current_item_id = None
            device.caf_rating = ""
            device.shuffle = False
            device.repeat = "off"


class StatusListener:
    def __init__(self, manager, device_id, cast=None):
        self.manager, self.device_id, self.cast = manager, device_id, cast

    def device(self):
        device = self.manager.devices.get(self.device_id)
        return device if device and (self.cast is None or device.cast is self.cast) else None

    def new_media_status(self, status):
        if self.device():
            self.manager.update_media(self.device_id, status, self.cast)

    def load_media_failed(self, queue_item_id, error_code):
        LOG.info("Receiver reported a media error: %s", error_code)

    def new_cast_status(self, status):
        with self.manager.lock:
            device = self.device()
            if device:
                device.receiver = {
                    "volume": round(max(0, min(1, finite(status.volume_level))) * 100),
                    "muted": bool(status.volume_muted),
                    "app": str(status.display_name or ""),
                    "service": service_name(status.display_name),
                }
                device.app_id = _safe_str(getattr(status, "app_id", ""))
        self.manager.changed()

    def new_connection_status(self, status):
        with self.manager.lock:
            device = self.device()
            if device:
                device.connected = status.status == "CONNECTED"
                device.connection = str(status.status)
        self.manager.changed()
        self.manager.sleep.wake()


class DiscoveryListener(AbstractCastListener):
    def __init__(self, manager):
        self.manager = manager

    def add_cast(self, uuid, service):
        self.manager.discover(uuid)

    def update_cast(self, uuid, service):
        self.manager.discover(uuid)

    def remove_cast(self, uuid, service, cast_info):
        # Group leader changes must not delete a group's identity/session.
        pass


class Manager:
    def __init__(self, state_dir=None, network=True, cache_dir=None):
        self.lock = threading.RLock()
        self.discovery_lock = threading.Lock()
        self.devices = {}
        self.connecting = {}
        self.network_generation = 0
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="cast")
        self.stopping = threading.Event()
        self.listeners = set()
        self.revision = 0
        self.instance = secrets.token_hex(8)
        self.error = ""
        self.state_dir = Path(state_dir or CONFIG.parent)
        saved_selection = read_json(self.state_dir / "selection.json")
        self.selected = str(saved_selection.get("device", ""))
        self.prefs_hidden = self._clean_id_list(saved_selection.get("hidden"))
        self.prefs_pinned = self._clean_id_list(saved_selection.get("pinned"))
        self.prefs_follow_active = bool(saved_selection.get("follow_active", False))
        self.sleep = SleepTimer(self.state_dir / "sleep.json", self.device_snapshot,
                               lambda key, action, value: self.command(key, action, value, origin="timer"), self.changed)
        self.artwork = ArtworkCache(cache_dir or CACHE, self.artwork_ready, self.protected_artwork)
        self.spotify = None
        self.youtube = None
        self._spotify_playing = set()
        self.zc = Zeroconf() if network else None
        self.browser = CastBrowser(DiscoveryListener(self), self.zc) if network else None
        self.recovering = False

    @staticmethod
    def _clean_id_list(value):
        if not isinstance(value, list):
            return []
        result = []
        for item in value:
            if isinstance(item, str) and item and item not in result:
                result.append(item)
        return result

    def _save_selection(self):
        write_json(
            self.state_dir / "selection.json",
            {
                "device": self.selected,
                "hidden": list(self.prefs_hidden),
                "pinned": list(self.prefs_pinned),
                "follow_active": bool(self.prefs_follow_active),
            },
        )

    def _effective_app_id(self, device):
        if device.app_id:
            return device.app_id
        service = device.receiver.get("service", "")
        if service == "youtube_music":
            return "2DB7CC49"
        if service == "youtube":
            return "233637DE"
        return ""

    def _is_youtube_device(self, device):
        return device.app_id in YOUTUBE_APP_IDS or device.receiver.get("service") in ("youtube", "youtube_music")

    def _device_content_id(self, device):
        if device.content_id:
            return device.content_id
        cast = device.cast
        media = getattr(cast, "media_controller", None)
        status = getattr(media, "status", None)
        return _safe_str(getattr(status, "content_id", ""))

    def _device_supported_mask(self, device):
        if device.supported_commands_mask:
            return device.supported_commands_mask
        cast = device.cast
        media = getattr(cast, "media_controller", None)
        status = getattr(media, "status", None)
        return _safe_int_mask(getattr(status, "supported_media_commands", 0))

    def _is_device_playing(self, key):
        if not key:
            return False
        device = self.devices.get(key)
        if device:
            return bool(device.connected and device.media.get("state") == "PLAYING")
        if self.spotify and key.startswith("spotify:"):
            for item in self.spotify.devices_snapshot():
                if item.get("id") == key:
                    return bool(item.get("connected") and item.get("state") == "PLAYING")
        return False

    def _maybe_follow_active(self, key):
        if not self.prefs_follow_active or not key or key == self.selected:
            return
        if key in self.prefs_hidden:
            return
        if self._is_device_playing(self.selected):
            return
        self.selected = key
        self._save_selection()

    def _on_spotify_changed(self):
        notify = getattr(self.sleep, "notify_media", None)
        if self.spotify:
            try:
                devices = self.spotify.devices_snapshot()
            except Exception:
                devices = []
            with self.lock:
                current_playing = set()
                for item in devices:
                    dev_id = item.get("id", "")
                    if not dev_id:
                        continue
                    is_playing = bool(item.get("connected") and item.get("state") == "PLAYING")
                    if is_playing:
                        current_playing.add(dev_id)
                        if dev_id not in self._spotify_playing:
                            self._maybe_follow_active(dev_id)
                self._spotify_playing = current_playing
            if callable(notify):
                for item in devices:
                    dev_id = item.get("id", "")
                    if dev_id:
                        notify(dev_id, item.get("state", "IDLE"), track_key_for(item),
                               finite(item.get("position")), finite(item.get("duration")))
        self.changed()

    def subscribe(self, callback):
        with self.lock:
            self.listeners.add(callback)

    def unsubscribe(self, callback):
        with self.lock:
            self.listeners.discard(callback)

    def changed(self, error=None):
        with self.lock:
            if error:
                self.error = error
            self.revision += 1
            callbacks = tuple(self.listeners)
        for callback in callbacks:
            try:
                callback()
            except Exception:
                LOG.debug("State subscriber failed", exc_info=True)

    def start(self):
        if self.browser:
            self.browser.start_discovery()
        self.sleep.start()
        if self.spotify:
            self.spotify.start()

    def discover(self, uuid):
        key = str(uuid)
        info = self.browser.devices.get(uuid) if self.browser else None
        if not info:
            return
        with self.lock:
            existing = self.devices.get(key)
            if existing:
                renamed = existing.name != (info.friendly_name or "Chromecast")
                existing.name = info.friendly_name or "Chromecast"
                if existing.cast.socket_client.is_alive() and not existing.cast.socket_client.stop.is_set():
                    if renamed:
                        self.changed()
                    return
            if key in self.connecting or self.stopping.is_set():
                return
            generation, zc = self.network_generation, self.zc
            self.connecting[key] = generation
        self.pool.submit(self.connect, info, generation, zc)

    def connect(self, info, generation, zc):
        key, cast = str(info.uuid), None
        try:
            cast = pychromecast.get_chromecast_from_cast_info(info, zc, timeout=6, retry_wait=3)
            device = Device(key, info.friendly_name or "Chromecast", info.model_name or "",
                            cast.cast_type == "group", cast)
            with self.lock:
                if generation != self.network_generation or self.stopping.is_set():
                    disconnect_cast(cast)
                    return
                old = self.devices.get(key)
                self.devices[key] = device
            if old:
                disconnect_cast(old.cast)
            listener = StatusListener(self, key, cast)
            cast.register_status_listener(listener)
            cast.register_connection_listener(listener)
            cast.media_controller.register_status_listener(listener)
            cast.register_handler(MediaExtraController(self, key, cast))
            cast.start()
            self.changed()
        except Exception:
            LOG.debug("Could not connect to a Cast receiver", exc_info=True)
            if cast:
                disconnect_cast(cast)
        finally:
            with self.lock:
                if self.connecting.get(key) == generation:
                    self.connecting.pop(key, None)

    def reconnect(self):
        self.sleep.wake()
        if self.spotify:
            self.spotify.wake()
        with self.lock:
            if self.recovering or self.stopping.is_set() or not self.browser:
                return
            self.recovering = True
        self.pool.submit(self._recover)

    def _recover(self):
        try:
            with self.discovery_lock:
                if self.stopping.is_set():
                    return
                self.browser.stop_discovery()
                with self.lock:
                    self.network_generation += 1
                    self.connecting.clear()
                    devices = list(self.devices.values())
                for device in devices:
                    disconnect_cast(device.cast)
                    with self.lock:
                        device.connected, device.connection = False, "CONNECTING"
                old_zc = self.zc
                # Zeroconf sockets belong to the old interface addresses. Both
                # discovery and Cast connections must use a fresh instance.
                self.zc = Zeroconf()
                self.browser = CastBrowser(DiscoveryListener(self), self.zc)
                self.browser.start_discovery()
                old_zc.close()
        except Exception:
            LOG.debug("Discovery recovery failed", exc_info=True)
        finally:
            with self.lock:
                self.recovering = False
            self.changed()

    def update_media(self, key, status, cast=None):
        snapshot = media_snapshot(status)
        url = snapshot.pop("artwork_remote")
        content_id = _safe_str(getattr(status, "content_id", ""))
        custom_data = getattr(status, "media_custom_data", None)
        list_id = _safe_str(custom_data.get("listId")) if isinstance(custom_data, dict) else ""
        supported_mask = _safe_int_mask(getattr(status, "supported_media_commands", 0))
        with self.lock:
            device = self.devices.get(key)
            if not device or (cast is not None and device.cast is not cast):
                return
            prev_playing = device.was_playing
            now_playing = snapshot["state"] == "PLAYING"
            device.media, device.updated = snapshot, time.monotonic()
            device.content_id = content_id if snapshot["state"] in ACTIVE else ""
            device.list_id = list_id if snapshot["state"] in ACTIVE else ""
            device.supported_commands_mask = supported_mask
            device.was_playing = now_playing
            if snapshot["state"] not in ACTIVE:
                device.caf_rating = ""
                device.queue_items = []
                device.current_item_id = None
            if device.artwork_remote != url:
                device.artwork_remote, device.artwork = url, ""
            needs_artwork = url and not device.artwork
            if now_playing and not prev_playing and device.connected:
                self._maybe_follow_active(key)
            media_track_key = track_key_for(snapshot)
        if needs_artwork:
            self.artwork.request(url)
        notify = getattr(self.sleep, "notify_media", None)
        if callable(notify):
            notify(key, snapshot["state"], media_track_key, snapshot["position"], snapshot["duration"])
        self.changed()

    def protected_artwork(self):
        with self.lock:
            protected = {device.artwork for device in self.devices.values() if device.artwork}
        if self.spotify:
            protected.update(device["artwork"] for device in self.spotify.devices_snapshot() if device.get("artwork"))
        return protected

    def artwork_ready(self, url, path):
        with self.lock:
            for device in self.devices.values():
                if device.artwork_remote == url:
                    device.artwork = path
        if self.spotify:
            self.spotify.artwork_ready(url, path)
        self.changed()

    def _cast_snapshots(self):
        now = time.monotonic()
        devices = []
        with self.lock:
            for device in self.devices.values():
                media = dict(device.media)
                state = media.get("state", "IDLE")
                active = state in ACTIVE
                if state == "PLAYING" and device.connected:
                    media["position"] = media.get("position", 0) + now - device.updated
                    if media.get("duration"):
                        media["position"] = min(media["position"], media["duration"])
                content_id = self._device_content_id(device) if active else ""
                mask = self._device_supported_mask(device)
                app_id = self._effective_app_id(device)
                is_yt = self._is_youtube_device(device)
                vid = validate_video_id(content_id) if active else ""
                track_url = track_url_for(app_id, content_id) if active else ""
                if is_yt:
                    if active and vid:
                        yt_connected = bool(self.youtube and self.youtube.is_connected())
                        can_like, can_dislike = True, True
                        rating_needs_auth = not yt_connected
                        rating = self.youtube.get_rating(vid) if yt_connected else ""
                    else:
                        can_like, can_dislike, rating_needs_auth, rating = False, False, False, ""
                else:
                    can_like = bool(active and (mask & CMD_SUPPORT_LIKE))
                    can_dislike = bool(active and (mask & CMD_SUPPORT_DISLIKE))
                    rating_needs_auth = False
                    rating = device.caf_rating if (can_like or can_dislike) else ""
                can_queue = bool(
                    device.connected and active and (
                        device.queue_items
                        or media.get("can_next")
                        or media.get("can_previous")
                        or (is_yt and device.list_id)
                    )
                )
                diagnostics = {
                    "app_id": device.app_id,
                    "model": device.model,
                    "connection": device.connection,
                    "transport": "cast",
                    "service": device.receiver.get("service", "cast"),
                    "supported_commands": decode_supported_commands(mask),
                }
                devices.append({
                    "id": device.id,
                    "name": device.name,
                    "model": device.model,
                    "group": device.group,
                    "connected": device.connected,
                    "connection": device.connection,
                    "transport": "cast",
                    **media,
                    **device.receiver,
                    "artwork": device.artwork,
                    "pinned": device.id in self.prefs_pinned,
                    "hidden": device.id in self.prefs_hidden,
                    "track_url": track_url,
                    "can_like": can_like,
                    "can_dislike": can_dislike,
                    "rating": rating,
                    "rating_needs_auth": rating_needs_auth,
                    "can_playback_rate": bool(media.get("can_playback_rate", bool(mask & CMD_SUPPORT_PLAYBACK_RATE))),
                    "playback_rate": finite(media.get("playback_rate", 1.0), 1.0) or 1.0,
                    "can_shuffle": bool(media.get("can_shuffle", bool(mask & CMD_SUPPORT_QUEUE_SHUFFLE))),
                    "shuffle": bool(device.shuffle),
                    "can_repeat": bool(media.get("can_repeat", bool(mask & (CMD_SUPPORT_QUEUE_REPEAT_ALL | CMD_SUPPORT_QUEUE_REPEAT_ONE)))),
                    "repeat": device.repeat,
                    "can_tracks": bool(media.get("can_tracks", bool(mask & CMD_SUPPORT_EDIT_TRACKS))),
                    "tracks": list(media.get("tracks") or []),
                    "active_tracks": list(media.get("active_tracks") or []),
                    "can_queue": can_queue,
                    "diagnostics": diagnostics,
                })
        return devices

    def device_snapshot(self, key):
        return next((device for device in self.all_devices() if device["id"] == key), None)

    def all_devices(self):
        devices = self._cast_snapshots()
        if self.spotify:
            with self.lock:
                pinned = set(self.prefs_pinned)
                hidden = set(self.prefs_hidden)
            for item in self.spotify.devices_snapshot():
                copy = dict(item)
                copy.setdefault("pinned", copy.get("id", "") in pinned)
                copy.setdefault("hidden", copy.get("id", "") in hidden)
                copy["pinned"] = copy.get("id", "") in pinned
                copy["hidden"] = copy.get("id", "") in hidden
                devices.append(copy)
        devices.sort(key=lambda device: (
            not device.get("pinned", False),
            not device.get("group", False),
            device["name"].casefold(),
            device["id"],
        ))
        return devices

    def snapshot(self):
        with self.lock:
            devices = self.all_devices()
            if not self.selected and devices:
                visible = [device for device in devices if not device.get("hidden")] or devices
                selected = next((device for device in visible if device.get("group") and device.get("state") in ACTIVE),
                                next((device for device in visible if device.get("state") in ACTIVE), visible[0]))
                self.selected = selected["id"]
            selected, revision, error = self.selected, self.revision, self.error
            return {
                "version": __version__,
                "instance": self.instance,
                "revision": revision,
                "sampled_at": time.monotonic(),
                "selected": selected,
                "devices": devices,
                "sleep": self.sleep.snapshot(),
                "error": error,
                "spotify": self.spotify.public_state() if self.spotify else {"connected": False},
                "youtube": self.youtube.public_state() if self.youtube else {
                    "connected": False,
                    "configured": False,
                    "mode": "",
                    "browser": "",
                    "account": "",
                    "browsers": [],
                    "error": "",
                },
                "preferences": {
                    "hidden": list(self.prefs_hidden),
                    "pinned": list(self.prefs_pinned),
                    "follow_active": bool(self.prefs_follow_active),
                },
            }

    def select(self, key):
        if not isinstance(key, str) or not self.device_snapshot(key):
            raise ValueError("The speakers are unavailable. Check your network connection.")
        with self.lock:
            self.selected, self.error = key, ""
            self._save_selection()
        self.changed()

    def update_preferences(self, data):
        if not isinstance(data, dict) or not data:
            raise ValueError("Invalid preferences")
        allowed = {"hide", "unhide", "pin", "unpin", "follow_active"}
        if not any(key in data for key in allowed):
            raise ValueError("Invalid preferences")
        for key in ("hide", "unhide", "pin", "unpin"):
            if key in data and (not isinstance(data[key], str) or not data[key]):
                raise ValueError("Invalid device identifier")
        if "follow_active" in data and not isinstance(data["follow_active"], bool):
            raise ValueError("Invalid follow_active preference")
        with self.lock:
            if "hide" in data:
                target = data["hide"]
                if target not in self.prefs_hidden:
                    self.prefs_hidden.append(target)
            if "unhide" in data:
                target = data["unhide"]
                self.prefs_hidden = [item for item in self.prefs_hidden if item != target]
            if "pin" in data:
                target = data["pin"]
                if target not in self.prefs_pinned:
                    self.prefs_pinned.append(target)
            if "unpin" in data:
                target = data["unpin"]
                self.prefs_pinned = [item for item in self.prefs_pinned if item != target]
            if "follow_active" in data:
                self.prefs_follow_active = data["follow_active"]
            self.error = ""
            self._save_selection()
        self.changed()

    @staticmethod
    def _send_media_command(media, command_data, timeout=8, expect_response=False):
        status = getattr(media, "status", None)
        session_id = getattr(status, "media_session_id", None)
        if session_id is None:
            if isinstance(media, MediaController):
                raise ValueError("Start music on your phone first.")
            session_id = 1
        payload = {**command_data, "mediaSessionId": session_id}
        if isinstance(media, MediaController):
            waiter = WaitResponse(timeout, str(command_data.get("type", "media command")).lower())
            media.send_message(payload, inc_session_id=True, callback_function=waiter.callback)
            waiter.wait_response()
            return waiter.response if expect_response else None
        result = media.send_message(payload, inc_session_id=True)
        return result if expect_response else None

    @staticmethod
    def _sync_media_status(media, timeout=4.0):
        if isinstance(media, MediaController):
            waiter = WaitResponse(timeout, "update status")
            try:
                media.update_status(callback_function=waiter.callback)
                waiter.wait_response()
            except (RequestTimeout, RequestFailed, Exception):
                LOG.debug("Media status refresh did not complete", exc_info=True)
        else:
            media.update_status()

    def queue(self, key):
        if isinstance(key, str) and key.startswith("spotify:"):
            if self.spotify and hasattr(self.spotify, "queue"):
                return self.spotify.queue()
            return {"supported": False, "items": [], "current_index": None, "reason": "Spotify is not connected."}
        with self.lock:
            device = self.devices.get(key)
            if not device or not device.connected:
                return {"supported": False, "items": [], "current_index": None, "reason": "The speakers are unavailable."}
            inline_items = list(device.queue_items)
            current_item_id = device.current_item_id
            app_id = self._effective_app_id(device)
            is_yt = self._is_youtube_device(device)
            list_id = device.list_id
            content_id = self._device_content_id(device)
            active = device.media.get("state") in ACTIVE
        if not active:
            return {"supported": False, "items": [], "current_index": None, "reason": "Start music on your phone first."}
        if inline_items:
            items = [item for item in (normalize_queue_item(raw, current_item_id, app_id) for raw in inline_items) if item]
            current_index = next((idx for idx, item in enumerate(items) if item["current"]), None)
            return {"supported": True, "items": items, "current_index": current_index, "reason": ""}
        with device.command_lock:
            media = device.cast.media_controller
            try:
                ids_resp = self._send_media_command(media, {"type": "QUEUE_GET_ITEM_IDS"}, timeout=4, expect_response=True)
            except Exception:
                ids_resp = None
            if isinstance(ids_resp, dict) and ids_resp.get("type") == "QUEUE_ITEM_IDS":
                raw_ids = [i for i in (ids_resp.get("itemIds") or []) if isinstance(i, int) and not isinstance(i, bool)]
                if raw_ids:
                    if current_item_id in raw_ids:
                        pos = raw_ids.index(current_item_id)
                        start = max(0, pos - 5)
                        batch = raw_ids[start:start + 25]
                    else:
                        batch = raw_ids[:25]
                    try:
                        items_resp = self._send_media_command(
                            media, {"type": "QUEUE_GET_ITEMS", "itemIds": batch}, timeout=4, expect_response=True
                        )
                    except Exception:
                        items_resp = None
                    if isinstance(items_resp, dict) and items_resp.get("type") == "QUEUE_ITEMS":
                        raw_items = items_resp.get("items") or []
                        items = [item for item in (normalize_queue_item(raw, current_item_id, app_id) for raw in raw_items) if item]
                        if items:
                            current_index = next((idx for idx, item in enumerate(items) if item["current"]), None)
                            return {"supported": True, "items": items, "current_index": current_index, "reason": ""}
        vid = validate_video_id(content_id)
        if is_yt and (list_id or vid) and self.youtube and self.youtube.is_connected():
            yt_items = self.youtube.queue_for_playlist(list_id, limit=25, video_id=vid)
            if yt_items:
                items = []
                current_index = None
                for idx, entry in enumerate(yt_items):
                    copy = dict(entry)
                    is_current = bool(copy.get("current") or (vid and copy.get("id") == vid))
                    copy["current"] = is_current
                    if is_current and current_index is None:
                        current_index = idx
                    items.append(copy)
                return {"supported": True, "items": items, "current_index": current_index, "reason": ""}
        return {
            "supported": False,
            "items": [],
            "current_index": None,
            "reason": "This app does not expose its playback queue.",
        }

    def command(self, key, action, value=None, origin="user"):
        if action == "sleep":
            settings = value if isinstance(value, dict) else {"minutes": value}
            mode = settings.get("mode", "timer")
            if mode not in ("timer", "end_of_track"):
                raise ValueError("Invalid sleep timer")
            cancelling = mode == "timer" and finite(settings.get("minutes"), -1) == 0
            snap = self.device_snapshot(key)
            if not snap and not (cancelling and self.sleep.snapshot()["device"] == key):
                raise ValueError("The speakers are unavailable. Check your network connection.")
            if mode == "end_of_track":
                with self.lock:
                    dev = self.devices.get(key)
                    t_key = track_key_for(dev.media) if dev else track_key_for(snap or {})
                self.sleep.set(key, 0, settings.get("fade_seconds", 0), mode="end_of_track", track_key=t_key)
            else:
                self.sleep.set(key, settings.get("minutes"), settings.get("fade_seconds", 0))
            with self.lock:
                self.error = ""
            self.changed()
            return
        if origin != "timer" and action in ("volume", "volume_delta", "mute"):
            self.sleep.user_volume(key)
        if isinstance(key, str) and key.startswith("spotify:") and self.spotify:
            self.spotify.command(key, action, value)
            return
        with self.lock:
            device = self.devices.get(key)
            if action == "recover":
                if not device:
                    raise ValueError("The speakers are unavailable. Check your network connection.")
                if not device.connected:
                    self.error = ""
                    disconnected = True
                else:
                    disconnected = False
            else:
                disconnected = False
                if not device or not device.connected:
                    raise ValueError("The speakers are unavailable. Check your network connection.")
        if action == "recover" and disconnected:
            self.reconnect()
            return
        with device.command_lock:
            media = device.cast.media_controller
            state = media_snapshot(media.status)
            if action in ("toggle", "play", "pause"):
                if state["state"] not in ACTIVE:
                    raise ValueError("Start music on your phone first.")
                pause = action == "pause" or (action == "toggle" and state["state"] in ("PLAYING", "BUFFERING"))
                if pause:
                    if not state["can_pause"]:
                        raise ValueError("This service does not support pausing.")
                    media.pause(timeout=8)
                else:
                    media.play(timeout=8)
            elif action in ("next", "previous"):
                if not state["can_" + action]:
                    raise ValueError("No track is available in this queue.")
                (media.queue_next if action == "next" else media.queue_prev)(timeout=8)
            elif action == "seek":
                if not state["can_seek"]:
                    raise ValueError("Seeking is unavailable for this stream.")
                position = finite(value, -1)
                if not 0 <= position <= state["duration"]:
                    raise ValueError("Invalid playback position")
                was_paused = state["state"] == "PAUSED"
                media.seek(position, timeout=8)
                if was_paused:
                    media.pause(timeout=8)
            elif action == "seek_delta":
                if state["state"] not in ACTIVE or not state["can_seek"]:
                    raise ValueError("Seeking is unavailable for this stream.")
                delta = finite(value, float("nan"))
                if not -30 <= delta <= 30:
                    raise ValueError("Invalid seek offset")
                position = max(0.0, min(state["duration"], state["position"] + delta))
                was_paused = state["state"] == "PAUSED"
                media.seek(position, timeout=8)
                if was_paused:
                    media.pause(timeout=8)
            elif action == "playback_rate":
                if state["state"] not in ACTIVE or not state["can_playback_rate"]:
                    raise ValueError("Playback speed is unavailable for this stream.")
                rate = finite(value, -1)
                if not 0.5 <= rate <= 2.0:
                    raise ValueError("Invalid playback speed")
                media.set_playback_rate(rate, timeout=8)
            elif action == "shuffle":
                if state["state"] not in ACTIVE or not state["can_shuffle"]:
                    raise ValueError("Shuffle is unavailable for this stream.")
                if not isinstance(value, bool):
                    raise ValueError("Invalid shuffle setting")
                self._send_media_command(media, {"type": "QUEUE_UPDATE", "shuffle": value}, timeout=8)
                with self.lock:
                    device.shuffle = value
            elif action == "repeat":
                if state["state"] not in ACTIVE or not state["can_repeat"]:
                    raise ValueError("Repeat is unavailable for this stream.")
                if value not in REPEAT_TO_CAST:
                    raise ValueError("Invalid repeat mode")
                self._send_media_command(media, {"type": "QUEUE_UPDATE", "repeatMode": REPEAT_TO_CAST[value]}, timeout=8)
                with self.lock:
                    device.repeat = value
            elif action == "tracks":
                if state["state"] not in ACTIVE or not state["can_tracks"]:
                    raise ValueError("Track selection is unavailable for this stream.")
                track_types = {track["id"]: track["type"] for track in state["tracks"]}
                if isinstance(value, list):
                    if any(not isinstance(item, int) or isinstance(item, bool) for item in value):
                        raise ValueError("Invalid track selection")
                    if track_types and any(item not in track_types for item in value):
                        raise ValueError("Invalid track selection")
                    active_ids = list(dict.fromkeys(value))
                elif isinstance(value, dict):
                    active_ids = list(state["active_tracks"])
                    if "audio" in value:
                        active_ids = [tid for tid in active_ids if track_types.get(tid) != "AUDIO"]
                        audio_id = value["audio"]
                        if audio_id is not None:
                            if not isinstance(audio_id, int) or isinstance(audio_id, bool):
                                raise ValueError("Invalid track selection")
                            if track_types and track_types.get(audio_id) != "AUDIO":
                                raise ValueError("Invalid track selection")
                            active_ids.append(audio_id)
                    if "subtitle" in value:
                        active_ids = [tid for tid in active_ids if track_types.get(tid) != "TEXT"]
                        sub_id = value["subtitle"]
                        if sub_id is not None:
                            if not isinstance(sub_id, int) or isinstance(sub_id, bool):
                                raise ValueError("Invalid track selection")
                            if track_types and track_types.get(sub_id) != "TEXT":
                                raise ValueError("Invalid track selection")
                            active_ids.append(sub_id)
                    active_ids = list(dict.fromkeys(active_ids))
                else:
                    raise ValueError("Invalid track selection")
                self._send_media_command(media, {"type": "EDIT_TRACKS_INFO", "activeTrackIds": active_ids}, timeout=8)
                media.status.current_subtitle_tracks = list(active_ids)
                with self.lock:
                    device.media["active_tracks"] = list(active_ids)
            elif action == "rate":
                if value not in ("like", "dislike", "none"):
                    raise ValueError("Invalid rating")
                if state["state"] not in ACTIVE:
                    raise ValueError("Start music on your phone first.")
                with self.lock:
                    is_yt = self._is_youtube_device(device)
                    content_id = self._device_content_id(device)
                    mask = self._device_supported_mask(device)
                    prev_caf = device.caf_rating
                if is_yt:
                    vid = validate_video_id(content_id)
                    if not vid:
                        raise ValueError("This track cannot be rated.")
                    if not self.youtube or not self.youtube.is_connected():
                        raise ValueError("Connect your YouTube account first.")
                    self.youtube.rate(vid, value)
                else:
                    if value == "like" and not (mask & CMD_SUPPORT_LIKE):
                        raise ValueError("This service does not support likes.")
                    if value == "dislike" and not (mask & CMD_SUPPORT_DISLIKE):
                        raise ValueError("This service does not support dislikes.")
                    if value == "none" and not (mask & (CMD_SUPPORT_LIKE | CMD_SUPPORT_DISLIKE)):
                        raise ValueError("This service does not support ratings.")
                    if value == "like":
                        user_action, clear = "LIKE", False
                    elif value == "dislike":
                        user_action, clear = "DISLIKE", False
                    else:
                        user_action = "DISLIKE" if prev_caf == "dislike" else "LIKE"
                        clear = True
                    self._send_media_command(
                        media,
                        {"type": "USER_ACTION", "userAction": user_action, "clear": clear},
                        timeout=8,
                    )
                    with self.lock:
                        device.caf_rating = "" if value == "none" else value
            elif action == "recover":
                self._sync_media_status(media)
                fresh = media_snapshot(media.status)
                if fresh["state"] in ACTIVE:
                    if fresh["can_seek"]:
                        media.seek(max(0.0, fresh["position"] - 1.0), timeout=8)
                        media.play(timeout=8)
                    else:
                        media.play(timeout=8)
            elif action == "queue_jump":
                if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                    raise ValueError("Invalid queue item")
                if state["state"] not in ACTIVE:
                    raise ValueError("Start music on your phone first.")
                self._send_media_command(media, {"type": "QUEUE_UPDATE", "currentItemId": value}, timeout=8)
            elif action in ("volume", "volume_delta"):
                volume = finite(value, -1000)
                if action == "volume_delta":
                    if not -10 <= volume <= 10:
                        raise ValueError("Invalid volume change")
                    volume += finite(device.cast.status.volume_level) * 100
                elif not 0 <= volume <= 100:
                    raise ValueError("Invalid volume")
                device.cast.set_volume(max(0, min(100, volume)) / 100, timeout=8)
            elif action == "mute":
                device.cast.set_volume_muted(not device.cast.status.volume_muted, timeout=8)
            elif action == "stop":
                media.stop(timeout=8)
            else:
                raise ValueError("Unknown command")
            with self.lock:
                self.error = ""
        self.changed()

    def stop(self):
        self.stopping.set()
        self.sleep.stop()
        if self.spotify:
            self.spotify.stop()
        if self.youtube:
            self.youtube.close()
        with self.discovery_lock:
            if self.browser:
                self.browser.stop_discovery()
        with self.lock:
            casts = [device.cast for device in self.devices.values()]
        for cast in casts:
            try:
                disconnect_cast(cast)
            except Exception:
                LOG.debug("Receiver disconnect failed", exc_info=True)
        if self.zc:
            self.zc.close()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.artwork.stop()


class LocalServer(ThreadingHTTPServer):
    """Bound request concurrency and prevent a stalled client from holding a worker."""
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        self.slots = threading.BoundedSemaphore(12)
        super().__init__(*args, **kwargs)

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(12)
        return connection, address

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "KCromecast/1"

    def log_message(self, *args):
        pass  # Never log authorization headers or media metadata.

    def reply(self, status, data):
        body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def authorized(self):
        expected_host = f"127.0.0.1:{self.server.server_port}"
        auth = self.headers.get("Authorization", "")
        valid = (self.headers.get("Host") == expected_host and auth.isascii() and
                 secrets.compare_digest(auth, "Bearer " + self.server.token))
        if not valid:
            self.reply(403, {"error": "Unauthorized"})
        return valid

    def _reply_oauth_html(self, status, text):
        body = ("<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
                "<title>KCromecast</title><style>body{font:18px system-ui;max-width:36em;margin:15vh auto;padding:2em;background:#202528;color:#e8eef0}</style>"
                "<h1>KCromecast</h1><p>" + text + "</p>").encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        parsed = urlsplit(self.path)
        if parsed.path == "/spotify/callback" and self.server.manager.spotify:
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                self.reply(403, {"error": "Unauthorized"})
                return
            language = "ru" if self.headers.get("Accept-Language", "").split(",")[0].lower().startswith("ru") else "en"
            try:
                language = self.server.manager.spotify.callback(parse_qs(parsed.query))
                text = "Spotify подключён. Можно закрыть эту вкладку и вернуться к KCromecast." if language == "ru" else "Spotify connected. Close this tab and return to KCromecast."
                status = 200
            except (ValueError, OSError):
                text = "Не удалось подключить Spotify. Вернитесь в KCromecast и повторите вход." if language == "ru" else "Spotify sign-in failed. Return to KCromecast and try again."
                status = 400
            self._reply_oauth_html(status, text)
            return
        if parsed.path == "/youtube/callback" and self.server.manager.youtube:
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                self.reply(403, {"error": "Unauthorized"})
                return
            language = "ru" if self.headers.get("Accept-Language", "").split(",")[0].lower().startswith("ru") else "en"
            query = parse_qs(parsed.query)
            state = query.get("state", [""])[0]
            code = "" if query.get("error") else query.get("code", [""])[0]
            ok, _ = self.server.manager.youtube.finish_auth(code, state)
            if ok:
                text = "YouTube подключён. Можно закрыть эту вкладку и вернуться к KCromecast." if language == "ru" else "YouTube connected. Close this tab and return to KCromecast."
                status = 200
            else:
                text = "Не удалось подключить YouTube. Вернитесь в KCromecast и повторите вход." if language == "ru" else "YouTube sign-in failed. Return to KCromecast and try again."
                status = 400
            self._reply_oauth_html(status, text)
            return
        if not self.authorized():
            return
        if parsed.path == "/v1/state":
            self.reply(200, self.server.manager.snapshot())
            return
        if parsed.path == "/v1/queue":
            query = parse_qs(parsed.query)
            device_id = query.get("device", [""])[0] or self.server.manager.selected
            self.reply(200, self.server.manager.queue(device_id))
            return
        self.reply(404, {"error": "Not found"})

    def do_POST(self):
        if not self.authorized():
            return
        allowed_paths = (
            "/v1/command",
            "/v1/select",
            "/v1/reconnect",
            "/v1/preferences",
            "/v1/spotify/authorize",
            "/v1/spotify/disconnect",
            "/v1/youtube/authorize",
            "/v1/youtube/disconnect",
            "/v1/youtube/import_browser",
            "/v1/youtube/refresh_browsers",
        )
        if self.path not in allowed_paths:
            self.reply(404, {"error": "Not found"})
            return
        try:
            raw_length = self.headers.get("Content-Length", "0")
            if not raw_length.isdecimal() or len(raw_length) > 4:
                raise ValueError("Invalid request")
            length = int(raw_length)
            if not 0 < length <= 4096:
                raise ValueError("Invalid request")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("Invalid request")
            manager = self.server.manager
            if self.path == "/v1/select":
                manager.select(data.get("device"))
            elif self.path == "/v1/reconnect":
                manager.reconnect()
            elif self.path == "/v1/preferences":
                manager.update_preferences(data)
            elif self.path == "/v1/spotify/authorize" and manager.spotify:
                url = manager.spotify.authorize(data.get("client_id"), data.get("language", "en"))
                self.reply(200, {"authorization_url": url})
                return
            elif self.path == "/v1/spotify/disconnect" and manager.spotify:
                manager.spotify.disconnect()
            elif self.path == "/v1/youtube/authorize":
                if not manager.youtube:
                    raise ValueError("YouTube integration is unavailable.")
                url = manager.youtube.start_auth(data.get("client_id", ""), data.get("client_secret", ""))
                self.reply(200, {"ok": True, "url": url})
                return
            elif self.path == "/v1/youtube/disconnect":
                if not manager.youtube:
                    raise ValueError("YouTube integration is unavailable.")
                manager.youtube.disconnect()
                self.reply(200, {"ok": True})
                return
            elif self.path == "/v1/youtube/import_browser":
                if not manager.youtube:
                    raise ValueError("YouTube integration is unavailable.")
                browser_id = data.get("browser")
                if browser_id is not None and not isinstance(browser_id, str):
                    raise ValueError("Invalid browser identifier")
                manager.youtube.connect_from_browser(browser_id or None)
                manager.changed()
                self.reply(200, {"ok": True, "youtube": manager.youtube.public_state()})
                return
            elif self.path == "/v1/youtube/refresh_browsers":
                if not manager.youtube:
                    raise ValueError("YouTube integration is unavailable.")
                manager.youtube.detect_browsers(force=True)
                manager.changed()
                self.reply(200, {"ok": True, "youtube": manager.youtube.public_state()})
                return
            else:
                if not isinstance(data.get("device"), str) or not isinstance(data.get("action"), str):
                    raise ValueError("Invalid request")
                manager.command(data["device"], data["action"], data.get("value"))
            self.reply(200, self.server.manager.snapshot())
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            message = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError) else "Invalid request"
            self.reply(400, {"error": message})
        except Exception:
            LOG.exception("Receiver command failed")
            self.reply(502, {"error": "The speakers did not respond. Try again."})


def main():
    parser = argparse.ArgumentParser(description="KCromecast background service")
    parser.add_argument("--port", type=int, default=17844)
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--events-port", type=int, default=17845)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    config = json.loads(args.config.read_text())
    from .desktop import DesktopRuntime
    from .spotify import SpotifyConnect
    manager = Manager(state_dir=args.config.parent)
    manager.spotify = SpotifyConnect(args.config.parent, manager._on_spotify_changed, manager.artwork, args.port)
    manager.youtube = YouTubeAccount(
        manager.changed,
        redirect_uri=f"http://127.0.0.1:{args.port}/youtube/callback",
        path=args.config.parent / "youtube.json",
    )
    server = LocalServer(("127.0.0.1", args.port), Handler)
    server.manager, server.token = manager, config["token"]
    def desktop_failed():
        threading.Thread(target=server.shutdown, daemon=True).start()
    desktop = DesktopRuntime(manager, config["token"], args.events_port, failure_callback=desktop_failed)
    def shutdown(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        manager.start()
        desktop.start()
        LOG.info("KCromecast %s ready on loopback", __version__)
        server.serve_forever(poll_interval=.3)
        if desktop.failure:
            raise RuntimeError("Desktop event server stopped") from desktop.failure
    finally:
        desktop.stop()
        manager.stop()
        server.server_close()


if __name__ == "__main__":
    main()
