from pathlib import Path
import os
import shutil
import subprocess
import sys
import unittest


CONTROL_PROBE = """
import asyncio, socket, tempfile
from pathlib import Path
from unittest.mock import Mock
from dbus_fast.aio import MessageBus
from pychromecast.controllers.media import CMD_SUPPORT_DISLIKE, CMD_SUPPORT_LIKE, CMD_SUPPORT_PAUSE, CMD_SUPPORT_QUEUE_NEXT, CMD_SUPPORT_QUEUE_PREV, CMD_SUPPORT_SEEK, MediaStatus
from kcromecast.desktop import DesktopRuntime
from kcromecast.service import Device, Manager, StatusListener, media_snapshot

with tempfile.TemporaryDirectory() as tmp:
    manager = Manager(tmp, network=False, cache_dir=Path(tmp) / "art")
    status = MediaStatus()
    status.player_state, status.duration, status.current_time = "PLAYING", 200, 50
    status.media_session_id = 11
    status.supported_media_commands = (
        CMD_SUPPORT_PAUSE | CMD_SUPPORT_SEEK | CMD_SUPPORT_QUEUE_NEXT
        | CMD_SUPPORT_QUEUE_PREV | CMD_SUPPORT_LIKE | CMD_SUPPORT_DISLIKE
    )
    status.media_metadata = {"title": "Track", "artist": "Artist"}
    cast = Mock()
    cast.media_controller.status = status
    cast.status.volume_level, cast.status.volume_muted = 0.2, False
    device = Device("group", "Group", "Cast Group", True, cast, True, media_snapshot(status))
    manager.devices = {"group": device}
    StatusListener(manager, "group", cast).new_cast_status(
        Mock(volume_level=0.2, volume_muted=False, display_name="Plex", app_id="9AC194DC")
    )
    manager.update_media("group", status, cast)
    manager.selected = "group"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    runtime = DesktopRuntime(manager, "test-token", port)
    runtime.start()
    try:
        async def check():
            bus = await MessageBus().connect()
            try:
                introspection = await bus.introspect("org.kcromecast.Service", "/org/kcromecast/Control")
                proxy = bus.get_proxy_object("org.kcromecast.Service", "/org/kcromecast/Control", introspection)
                ctrl = proxy.get_interface("org.kcromecast.Control")
                await ctrl.call_toggle()
                cast.media_controller.pause.assert_called_once()
                await ctrl.call_next()
                cast.media_controller.queue_next.assert_called_once()
                await ctrl.call_previous()
                cast.media_controller.queue_prev.assert_called_once()
                await ctrl.call_seek_delta(10)
                cast.media_controller.seek.assert_called_with(60.0, timeout=8)
                await ctrl.call_volume_delta(5.0)
                assert abs(cast.set_volume.call_args.args[0] - 0.25) < 1e-6
                await ctrl.call_mute()
                cast.set_volume_muted.assert_called_once_with(True, timeout=8)
                await ctrl.call_rate("like")
                cast.media_controller.send_message.assert_called_with(
                    {"type": "USER_ACTION", "userAction": "LIKE", "clear": False, "mediaSessionId": 11},
                    inc_session_id=True,
                )
                await ctrl.call_recover()
                cast.media_controller.update_status.assert_called_once()
                cast.media_controller.play.assert_called_once_with(timeout=8)
            finally:
                bus.disconnect()
        asyncio.run(check())
    finally:
        runtime.stop()
        manager.stop()
"""


class DesktopIntegrationTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("dbus-run-session"), "dbus-run-session is not installed")
    def test_isolated_mpris_and_event_stream(self):
        result = subprocess.run(["dbus-run-session", "--", sys.executable,
                                 str(Path(__file__).with_name("desktop_probe.py")), "-v"],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(shutil.which("dbus-run-session"), "dbus-run-session is not installed")
    def test_control_dbus_interface(self):
        env = dict(os.environ)
        backend_dir = str(Path(__file__).resolve().parents[1] / "backend")
        env["PYTHONPATH"] = backend_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        result = subprocess.run(["dbus-run-session", "--", sys.executable, "-c", CONTROL_PROBE],
                                env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
