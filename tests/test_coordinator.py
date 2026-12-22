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
        coord._download_file = AsyncMock(side_effect=asyncio.CancelledError)
        item = {"camera": "Beach", "camera_index": 0, "media_content_id": "video"}
        with self.assertRaises(asyncio.CancelledError):
            await coord._download_recordings([item, item])
        coord._download_file.assert_awaited_once()
        coord.hass.bus.async_fire.assert_not_called()

    async def test_refresh(self):
        mod, coord = self.make_coordinator()
        hass, entry = coord.hass, coord.entry
        events = []
        hass.bus.async_fire.side_effect = lambda *_: events.append(coord.archive_index["total_clips"])
        coord.camera_index_map[0] = "Beach Camera"
        coord._get_auth_token = AsyncMock(return_value="")
        coord._ws_resolve = AsyncMock(return_value="")
        coord._download_file = AsyncMock(side_effect=lambda _, headers, dest: dest.write_bytes(payload))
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
