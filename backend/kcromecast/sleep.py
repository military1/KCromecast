"""A persistent wall-clock or end-of-track sleep timer; no periodic wakeups while inactive."""
import logging
import math
import threading
import time

from .storage import read_json, write_json

LOG = logging.getLogger("kcromecast.sleep")
_ACTIVE_STATES = ("PLAYING", "BUFFERING")
_END_OF_TRACK_MAX_AGE = 6 * 3600


class SleepTimer:
    def __init__(self, path, get_state, command, changed):
        self.path, self.get_state, self.command, self.changed = path, get_state, command, changed
        self.condition = threading.Condition(threading.RLock())
        self.wake_event = threading.Event()
        self.closed = False
        self.data = self._load_saved(read_json(path))
        self.state_lock = threading.Lock()
        self.public_data = dict(self.data)
        self._media_hint = None
        self.thread = threading.Thread(target=self._run, name="sleep-timer", daemon=True)

    @staticmethod
    def _load_saved(raw):
        if not isinstance(raw, dict) or not raw:
            return {}
        try:
            mode = raw.get("mode", "timer")
            if mode not in ("timer", "end_of_track"):
                raise ValueError
            device = raw.get("device")
            fade = int(raw.get("fade_seconds", 0))
            if not (isinstance(device, str) and device and 0 <= fade <= 300):
                raise ValueError
            if mode == "timer":
                deadline = float(raw.get("deadline", 0))
                minutes = float(raw.get("minutes", 0))
                if not (math.isfinite(deadline) and math.isfinite(minutes) and 0 < minutes <= 1440):
                    raise ValueError
                loaded = {
                    "device": device,
                    "mode": "timer",
                    "deadline": deadline,
                    "minutes": minutes,
                    "fade_seconds": fade,
                }
            else:
                track_key = raw.get("track_key", "")
                deadline = float(raw.get("deadline", 0))
                created_at = float(raw.get("created_at", time.time()))
                if not (
                    isinstance(track_key, str)
                    and math.isfinite(deadline)
                    and deadline >= 0
                    and math.isfinite(created_at)
                    and (time.time() - created_at) <= _END_OF_TRACK_MAX_AGE
                ):
                    raise ValueError
                loaded = {
                    "device": device,
                    "mode": "end_of_track",
                    "track_key": track_key,
                    "deadline": deadline,
                    "minutes": 0,
                    "fade_seconds": fade,
                    "created_at": created_at,
                }
            for key in ("original_volume", "last_volume"):
                if key in raw:
                    loaded[key] = float(raw[key])
            if ("original_volume" in loaded) != ("last_volume" in loaded):
                raise ValueError
            for key in ("original_volume", "last_volume"):
                if key in loaded and not (math.isfinite(loaded[key]) and 0 <= loaded[key] <= 100):
                    raise ValueError
            return loaded
        except (TypeError, ValueError, OverflowError):
            return {}

    def start(self):
        self.thread.start()

    def snapshot(self):
        # Network commands during a fade must never block the UI/event loop.
        with self.state_lock:
            data = self.public_data
            deadline = data.get("deadline", 0)
            return {
                "device": data.get("device", ""),
                "mode": data.get("mode", "timer") if data else "timer",
                "minutes": data.get("minutes", 0),
                "deadline": deadline,
                "remaining": max(0, math.ceil(deadline - time.time())) if deadline else 0,
                "fade_seconds": data.get("fade_seconds", 0),
                "fading": "original_volume" in data,
            }

    @staticmethod
    def _track_key_from_state(state):
        if not isinstance(state, dict) or not state.get("title"):
            return ""
        return "\0".join(str(state.get(key, "")) for key in ("title", "artist", "duration"))

    def set(self, device, minutes=0, fade_seconds=0, mode="timer", track_key=""):
        if mode not in ("timer", "end_of_track"):
            raise ValueError("Invalid sleep timer")
        try:
            fade_seconds = int(fade_seconds)
        except (ValueError, TypeError, OverflowError):
            raise ValueError("Invalid sleep timer") from None
        if not 0 <= fade_seconds <= 300:
            raise ValueError("Invalid sleep timer")

        if mode == "end_of_track":
            if not isinstance(device, str) or not device:
                raise ValueError("Invalid sleep timer")
            self.cancel(restore=True)
            state = self.get_state(device) or {}
            resolved_key = str(track_key) if isinstance(track_key, str) and track_key else self._track_key_from_state(state)
            duration = float(state.get("duration") or 0)
            position = float(state.get("position") or 0)
            initial_deadline = 0.0
            if state.get("state") in _ACTIVE_STATES and duration > 0 and math.isfinite(duration) and math.isfinite(position):
                initial_deadline = time.time() + max(0.0, duration - position)
            with self.condition:
                self.data = {
                    "device": device,
                    "mode": "end_of_track",
                    "track_key": resolved_key,
                    "minutes": 0,
                    "deadline": initial_deadline,
                    "fade_seconds": fade_seconds,
                    "created_at": time.time(),
                }
                with self.state_lock:
                    self._media_hint = None
                self._save()
                self.wake_event.set()
            self.changed()
            return self.snapshot()

        try:
            minutes = float(minutes)
        except (ValueError, TypeError, OverflowError):
            raise ValueError("Invalid sleep timer") from None
        if not math.isfinite(minutes) or not 0 <= minutes <= 1440:
            raise ValueError("Invalid sleep timer")
        self.cancel(restore=True)
        if minutes:
            with self.condition:
                self.data = {
                    "device": device,
                    "mode": "timer",
                    "deadline": time.time() + minutes * 60,
                    "minutes": minutes,
                    "fade_seconds": min(fade_seconds, int(minutes * 60)),
                }
                self._save()
                self.wake_event.set()
            self.changed()
        return self.snapshot()

    def notify_media(self, device_id, state, track_key, position, duration):
        # Cast callbacks must never wait for self.condition; record latest hint under state_lock.
        with self.state_lock:
            if not (self.public_data.get("mode") == "end_of_track" and self.public_data.get("device") == device_id):
                return
            self._media_hint = (
                device_id,
                str(state or ""),
                str(track_key or ""),
                float(position or 0.0),
                float(duration or 0.0),
                time.monotonic(),
            )
        self.wake_event.set()

    def _save(self):
        write_json(self.path, self.data)
        with self.state_lock:
            self.public_data = dict(self.data)

    def _restore(self, data):
        if "original_volume" not in data:
            return
        state = self.get_state(data["device"])
        # A volume changed by the phone must never be overwritten by the timer.
        if state and state.get("connected") and abs(state.get("volume", -100) - data.get("last_volume", -200)) <= 1:
            try:
                self.command(data["device"], "volume", data["original_volume"])
            except Exception:
                LOG.debug("Could not restore sleep volume", exc_info=True)

    def cancel(self, restore=True):
        # Serialize cancellation with a fade step; no late command may follow it.
        with self.condition:
            old, self.data = self.data, {}
            with self.state_lock:
                self._media_hint = None
            if not old:
                return
            self._save()
            if restore:
                self._restore(old)
            self.wake_event.set()
        self.changed()

    def user_volume(self, device):
        with self.condition:
            fading = self.data.get("device") == device and "original_volume" in self.data
        if fading:
            self.cancel(restore=False)

    def wake(self):
        # Cast callbacks must never wait for the command lock: the timer itself
        # may be waiting for an acknowledgement from that same receiver thread.
        self.wake_event.set()

    def _finish_pause(self, data, state):
        if state and state.get("state") in _ACTIVE_STATES:
            self.command(data["device"], "pause", None)
        self._restore(data)
        self.data = {}
        with self.state_lock:
            self._media_hint = None
        self._save()
        self.changed()
        return None

    def _apply_fade_step(self, data, state, remaining, fade):
        volume = state.get("volume", 0)
        if "original_volume" not in data:
            data["original_volume"] = volume
            data["last_volume"] = volume
            self._save()
            self.changed()
        elif abs(volume - data["last_volume"]) > 1:
            # An external volume change during fading cancels the timer.
            self.data = {}
            with self.state_lock:
                self._media_hint = None
            self._save()
            self.changed()
            return None
        level = max(0, round(data["original_volume"] * remaining / max(1, fade)))
        if level != data["last_volume"]:
            self.command(data["device"], "volume", level)
            data["last_volume"] = level
            self._save()
        # Spotify is a cloud API; avoid per-second volume writes/rate limits.
        return min(5 if data["device"].startswith("spotify:") else 1, max(0.2, remaining))

    def _step_end_of_track(self):
        data = self.data
        if (time.time() - data.get("created_at", time.time())) > _END_OF_TRACK_MAX_AGE:
            self.data = {}
            self._save()
            self.changed()
            return None

        with self.state_lock:
            hint = self._media_hint
            self._media_hint = None

        state = self.get_state(data["device"])
        if not state or not state.get("connected"):
            return 3

        if hint and hint[0] == data["device"]:
            _, playback_state, current_key, position, duration, hinted_at = hint
            if playback_state == "PLAYING":
                position += max(0.0, time.monotonic() - hinted_at)
        else:
            playback_state = str(state.get("state") or "")
            current_key = self._track_key_from_state(state)
            position = float(state.get("position") or 0.0)
            duration = float(state.get("duration") or 0.0)

        if playback_state not in (*_ACTIVE_STATES, "PAUSED"):
            self._restore(data)
            self.data = {}
            self._save()
            self.changed()
            return None

        saved_key = data.get("track_key", "")
        if not saved_key and current_key:
            data["track_key"] = current_key
            saved_key = current_key
            self._save()

        if saved_key and current_key and current_key != saved_key:
            if playback_state in _ACTIVE_STATES:
                self.command(data["device"], "pause", None)
            self._restore(data)
            self.data = {}
            self._save()
            self.changed()
            return None

        if playback_state == "PAUSED":
            if data.get("deadline"):
                data["deadline"] = 0.0
                self._save()
                self.changed()
            return None

        if not (math.isfinite(duration) and duration > 0 and math.isfinite(position)):
            return None

        remaining = max(0.0, duration - position)
        new_deadline = time.time() + remaining
        if abs(new_deadline - data.get("deadline", 0.0)) > 1.5:
            data["deadline"] = new_deadline
            self._save()
            self.changed()

        if remaining <= 1.0:
            return self._finish_pause(data, state)

        fade = data.get("fade_seconds", 0)
        if fade > 0 and remaining <= fade:
            return self._apply_fade_step(data, state, remaining, fade)

        return min(15.0, max(0.5, remaining - max(fade, 1.0)))

    def _step(self):
        """Run with the condition held. Returns delay until the next useful work."""
        if not self.data:
            return None
        data = self.data
        if data.get("mode") == "end_of_track":
            return self._step_end_of_track()
        remaining = data["deadline"] - time.time()
        if remaining < -120:
            self.data = {}
            self._save()
            self.changed("Sleep timer expired while the computer or speakers were unavailable.")
            return None
        fade = data.get("fade_seconds", 0)
        if remaining > fade:
            return remaining - fade
        state = self.get_state(data["device"])
        if not state or not state.get("connected"):
            return 3
        if remaining <= 0 or state.get("state") not in _ACTIVE_STATES:
            return self._finish_pause(data, state)
        return self._apply_fade_step(data, state, remaining, fade)

    def _run(self):
        while not self.closed:
            self.wake_event.clear()
            with self.condition:
                if self.closed:
                    break
                try:
                    delay = self._step()
                except Exception:
                    LOG.debug("Sleep action failed; retrying", exc_info=True)
                    delay = 3
            if not self.closed:
                self.wake_event.wait(delay)

    def stop(self):
        self.closed = True
        self.wake_event.set()
        if self.thread.is_alive():
            self.thread.join(timeout=8)
