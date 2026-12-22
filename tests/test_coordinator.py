"""Exercise the real coordinator write path with simulated HA, hub and ffmpeg."""

import asyncio
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch


def media_response(*chunks, playlist=""):
    """Simulate an aiohttp response with streamed bytes or an interrupted transfer."""
    async def stream(_size):
        for chunk in chunks:
            if isinstance(chunk, BaseException):
                raise chunk
            yield chunk

    response = MagicMock()
    response.__aenter__.return_value = response
    response.headers = {}
    response.text = AsyncMock(return_value=playlist)
    response.content.iter_chunked.side_effect = stream
    return response


class TestCoordinator(unittest.IsolatedAsyncioTestCase):
    def make_coordinator(self):
        package = ModuleType("_test_coordinator")
        package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components" / "reolink_recordings")]
        modules = {
            name: MagicMock()
            for name in (
                "websockets",
                "homeassistant.config_entries",
                "homeassistant.core",
                "homeassistant.helpers.aiohttp_client",
                "homeassistant.util",
                "homeassistant.util.ssl",
            )
        }
        modules[package.__name__] = package
        with patch.dict(sys.modules, modules):
            mod = import_module(f"{package.__name__}.coordinator")
        mod.dt_util.now.return_value = datetime(2026, 12, 13, 12, tzinfo=UTC)
        root = Path(self.enterContext(TemporaryDirectory()))
        hass = SimpleNamespace(async_add_executor_job=asyncio.to_thread, bus=MagicMock())
        entry = SimpleNamespace(options={"snapshot_format": "both"})
        coord = mod.ReolinkRecordingsCoordinator(hass, "entry", "host", "", root, entry)
        return mod, coord

    def test_remote_and_local_websocket_contexts(self):
        mod, coord = self.make_coordinator()
        coord.host = "https://remote.example:8123/"
        coord._connect_websocket()
        mod.websockets.connect.assert_called_once_with(
            "wss://remote.example:8123/api/websocket", ssl=mod.get_default_context.return_value
        )
        coord.host = "http://homeassistant:80"
        coord._connect_websocket()
        mod.websockets.connect.assert_called_with("ws://homeassistant:80/api/websocket")
        mod.get_default_context.assert_called_once_with()

    async def test_motion_replacement_survives_old_task_cleanup(self):
        _, coord = self.make_coordinator()
        coord.upload_delay = 3600
        coord._discover_and_download_camera = AsyncMock()
        await coord._schedule_motion_triggered_discovery("Beach", "motion")
        first = coord._pending_discoveries["Beach"]
        await asyncio.sleep(0)
        await coord._schedule_motion_triggered_discovery("Beach", "motion")
        second = coord._pending_discoveries["Beach"]
        await first
        self.assertIs(coord._pending_discoveries.get("Beach"), second)
        await coord.cleanup()
        await asyncio.wait_for(second, timeout=1)
        self.assertFalse(coord._pending_discoveries)
        coord._discover_and_download_camera.assert_not_awaited()

    async def test_cancelled_download_stops_camera_batch(self):
        _, coord = self.make_coordinator()
        coord.archive_enabled = False
        coord.camera_index_map[0] = "Beach"
        coord._ws_resolve = AsyncMock(return_value="video")
        coord.session.get.return_value = media_response(b"partial", asyncio.CancelledError())
        before = set(coord.recordings_dir.iterdir())
        item = {"camera": "Beach", "camera_index": 0, "media_content_id": "video"}
        with self.assertRaises(asyncio.CancelledError):
            await coord._download_recordings([item, item])
        coord.session.get.assert_called_once()
        self.assertEqual(set(coord.recordings_dir.iterdir()), before)
        coord.hass.bus.async_fire.assert_not_called()

    async def test_hls_assembly(self):
        mod, coord = self.make_coordinator()
        base = "https://example.test/media/"
        url = base + "playlist.m3u8?token=example"
        playlist = '#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\npart1.m4s\npart2.m4s'
        coord.session.get.side_effect = [
            media_response(playlist=playlist), media_response(b"init"),
            media_response(b"one", b"two"), media_response(b"three"),
        ]
        dest = coord.recordings_dir / "incoming.mp4"
        size = await mod.download_file(coord.hass, coord.session, url, {}, dest)
        self.assertEqual(dest.read_bytes(), b"initonetwothree")
        self.assertEqual(size, dest.stat().st_size)
        self.assertEqual(
            [call.args[0] for call in coord.session.get.call_args_list],
            [url, base + "init.mp4", base + "part1.m4s", base + "part2.m4s"],
        )

    async def test_empty_segment_after_valid_data(self):
        mod, coord = self.make_coordinator()
        coord.session.get.side_effect = [
            media_response(playlist="#EXTM3U\nfirst.m4s\nempty.m4s"),
            media_response(b"x" * 2048), media_response(),
        ]
        dest = coord.recordings_dir / "incoming.mp4"
        with self.assertRaisesRegex(RuntimeError, "Empty recording"):
            await mod.download_file(coord.hass, coord.session, "https://example.test/index.m3u8", {}, dest)

    async def test_failed_segment_preserves_latest(self):
        mod, coord = self.make_coordinator()
        coord.archive_enabled = False
        coord.camera_index_map[0] = "Beach"
        coord._ws_resolve = AsyncMock(return_value="https://example.test/media/playlist.m3u8")
        coord.session.get.side_effect = [
            media_response(playlist="#EXTM3U\npart.m4s"),
            media_response(b"x" * 2048, ConnectionError("stream interrupted")),
        ]
        latest = coord.recordings_dir / "beach_latest.mp4"
        latest.write_bytes(b"previous")
        item = {"camera": "Beach", "camera_index": 0, "media_content_id": "video"}
        with self.assertLogs(mod.__name__, level="ERROR") as logs:
            await coord._download_recordings([item])
        self.assertIn("stream interrupted", logs.output[0])
        self.assertEqual(latest.read_bytes(), b"previous")
        coord.hass.bus.async_fire.assert_not_called()

    async def test_scan_restores_only_missing_cameras_in_executor(self):
        mod, coord = self.make_coordinator()
        coord.hass.async_add_executor_job = AsyncMock(side_effect=asyncio.to_thread)
        root = coord.recordings_dir
        for file in ("front_door_latest.mp4", "side_gate_latest.mp4", "side_gate_latest.gif"):
            (root / file).write_bytes(b"data")
        cameras = [{"camera": "Front-Door"}]
        await coord._scan_existing_files(cameras)
        coord.hass.async_add_executor_job.assert_awaited_once_with(mod._scan_latest, root, {"front_door"})
        self.assertEqual([item["camera"] for item in cameras], ["Front-Door", "Side Gate"])
        self.assertTrue(cameras[1]["restored"])
        self.assertEqual(coord.recording_paths["Side Gate"], str(root / "side_gate_latest.mp4"))
        self.assertEqual(coord.snapshot_paths["Side Gate"], str(root / "side_gate_latest.gif"))
        self.assertFalse(coord.jpg_snapshot_paths)

    async def test_refresh(self):
        mod, coord = self.make_coordinator()
        hass, entry = coord.hass, coord.entry
        events = []
        hass.bus.async_fire.side_effect = lambda *_: events.append(coord.archive_index["total_clips"])
        coord.camera_index_map[0] = "Beach Camera"
        coord._get_auth_token = AsyncMock(return_value="")
        coord._ws_resolve = AsyncMock(return_value="")
        coord.session.get.side_effect = lambda *_args, **_kwargs: media_response(payload)
        coord._generate_gif_snapshot = AsyncMock(side_effect=lambda _, dest: dest.write_bytes(b"gif"))
        coord._generate_jpg_snapshot = AsyncMock(side_effect=lambda _, dest: dest.write_bytes(b"jpg"))
        data = {
            "camera": "Beach Camera",
            "camera_index": 0,
            "date": "2026/12/13",
            "timestamp": "10:02:12",
            "recording_id": "abc",
            "event_type": "Motion",
            "media_content_id": "video",
        }
        payload = b"a" * 2048
        await coord._download_recordings([data])
        await coord._download_recordings([data])
        self.assertEqual(events, [1])
        self.assertEqual(coord._generate_gif_snapshot.await_count, 1)
        self.assertEqual(coord._generate_jpg_snapshot.await_count, 1)
        first = coord.archive_clips_for("Beach Camera")[0]
        latest = coord.recordings_dir / "beach_camera_latest.mp4"
        for key, suffix in [("file", ".mp4"), ("gif", ".gif"), ("jpg", ".jpg")]:
            self.assertTrue(latest.with_suffix(suffix).samefile(coord.archive_root / first[key]))
        data.update(recording_id="def", timestamp="11:00:00")
        payload = b"stub"
        with self.assertLogs(mod.__name__, level="ERROR"):
            await coord._download_recordings([data])
        self.assertEqual(latest.read_bytes(), b"a" * 2048)
        self.assertEqual(events, [1])
        payload = b"b" * 2048
        await coord._download_recordings([data])
        self.assertEqual(events, [1, 2])
        self.assertEqual(latest.read_bytes(), payload)
        entry.options.update(archive_enabled=False, retention_days=1)
        coord._update_config_from_options()
        data.update(recording_id="ghi", timestamp="11:10:00")
        payload = b"c" * 2048
        await coord._download_recordings([data])
        self.assertEqual(events, [1, 2, 2])
        self.assertEqual(latest.read_bytes(), payload)
        self.assertEqual((coord.archive_root / first["file"]).read_bytes(), b"a" * 2048)
