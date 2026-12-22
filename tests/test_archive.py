"""Run with python3 -m unittest discover -s tests (no HA installation required)."""

from datetime import UTC, datetime, timedelta
from importlib import import_module
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType
import unittest
from unittest.mock import patch

# Import only the storage module, not the integration's HA setup hooks.
package = ModuleType("_test_recordings")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components" / "reolink_recordings")]
with patch.dict(sys.modules, {package.__name__: package}):
    archive = import_module(f"{package.__name__}.archive")

NOW = datetime(2026, 12, 13, 10, 2, 12, tzinfo=UTC)


class TestArchive(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "archive"
        self.latest = self.root.parent / "beach_camera_latest.mp4"
        self.incoming = self.root.parent / "incoming.mp4"

    def video(self, age):
        day = (NOW - timedelta(days=age)).strftime("%Y/%m/%d")
        stem = archive.archive_clip_stem(day, "10:02:12", "Motion Alert")
        return self.root / "beach_camera" / f"{stem}.mp4"

    def test_retention_and_index(self):
        old = self.video(8)
        old.parent.mkdir(parents=True)
        for clip in (old, self.video(7), self.video(0)):
            for suffix in (".gif", ".jpg", ".mp4"):
                item = clip.with_suffix(suffix)
                item.write_bytes(b"clip")
                os.utime(item, (0, 0))
        archive.link_or_copy(old, self.latest)
        self.assertTrue(old.samefile(self.latest))
        index = archive.refresh_index(self.root, True, 7, NOW)
        self.assertEqual(index, json.loads((self.root / "index.json").read_text()))
        self.assertEqual(index["total_bytes"], 8)
        self.assertEqual(index["total_clips"], 2)
        clips = index["cameras"]["beach_camera"]["clips"]
        self.assertEqual([item["id"] for item in clips], [self.video(0).stem, self.video(7).stem])
        self.assertEqual(clips[0]["event_type"], "Motion Alert")
        self.assertEqual(clips[0]["id"], "2026-12-13_10-02-12_motion_alert_899083")
        self.assertFalse(list(old.parent.glob(old.stem + ".*")))
        self.assertEqual(self.latest.read_bytes(), b"clip")

    def test_disabled_and_duplicate(self):
        for suffix in (".mp4", ".gif", ".jpg"):
            target = self.video(8).with_suffix(suffix)
            latest = self.latest.with_suffix(suffix)
            for data in (b"original", b"duplicate"):
                self.incoming.write_bytes(data)
                archive.commit_file(self.incoming, latest, target, 1)
            self.assertEqual(latest.read_bytes(), b"original")
            self.incoming.write_bytes(b"new")
            archive.commit_file(self.incoming, latest, None, 1)
            self.assertEqual(latest.read_bytes(), b"new")
            self.assertEqual(target.read_bytes(), b"original")
        self.assertEqual(archive.refresh_index(self.root, False, 1, NOW)["total_clips"], 1)
        self.assertFalse((self.root / "index.json").exists())

    def test_failed_replacement_and_copy_fallback(self):
        self.latest.write_bytes(b"good")
        self.incoming.write_bytes(b"stub")
        with self.assertRaises(ValueError):
            archive.commit_file(self.incoming, self.latest, self.video(0), 1024)
        with patch.object(os, "link", side_effect=OSError):
            with patch.object(archive.shutil, "copy2", side_effect=OSError), self.assertRaises(OSError):
                archive.link_or_copy(self.incoming, self.latest)
            self.assertEqual(self.latest.read_bytes(), b"good")
            archive.link_or_copy(self.incoming, self.latest)
        self.assertFalse(self.latest.samefile(self.incoming))
        self.assertEqual(self.latest.read_bytes(), self.incoming.read_bytes())

    def test_skip_unknown_names_and_external_directories(self):
        folder = self.video(8).parent
        folder.mkdir(parents=True)
        unknown = folder / "2025-01-01_01-02-03_personal.mp4"
        unknown.touch()
        external = self.root.parent / self.video(8).name
        external.touch()
        (self.root / "external").symlink_to(self.root.parent)
        self.assertEqual(archive.refresh_index(self.root, True, 1, NOW)["total_clips"], 0)
        self.assertTrue(unknown.exists() and external.exists())
        with self.assertRaises(ValueError):
            archive.archive_clip_stem("../", "12:10:00", "Motion")

    def test_stem_is_stable_for_one_event(self):
        # The hub re-reports a clip's duration while writing it; that must not rename it.
        self.assertEqual(
            archive.archive_clip_stem("2026/12/13", "12:21:23", "Vehicle"),
            archive.archive_clip_stem("2026-12-13", "12:21:23", "Vehicle"),
        )
        self.assertEqual(
            archive.clip_identity(archive.archive_clip_stem("2026/12/13", "12:21:23", "Vehicle")),
            "2026-12-13_12-21-23_vehicle",
        )
        self.assertNotEqual(
            archive.archive_clip_stem("2026/12/13", "12:21:23", "Vehicle"),
            archive.archive_clip_stem("2026/12/13", "12:21:23", "Motion"),
        )

    def test_refresh_compacts_duplicates_keeping_the_largest(self):
        self.check_compaction("3a1fbe")
        self.check_compaction("fa1fbe")

    def check_compaction(self, digest):
        folder = self.video(0).parent
        folder.mkdir(parents=True, exist_ok=True)
        # Exercise both orders of arrival for a legacy duplicate.
        partial = folder / f"2026-12-13_10-02-12_motion_alert_{digest}.mp4"
        complete = folder / "2026-12-13_10-02-12_motion_alert_78f844.mp4"
        partial.write_bytes(b"x" * 4)
        complete.write_bytes(b"y" * 16)
        for clip in (partial, complete):
            for suffix in (".gif", ".jpg"):
                clip.with_suffix(suffix).write_bytes(b"p")
        index = archive.refresh_index(self.root, True, 7, NOW)
        self.assertEqual(index["total_clips"], 1)
        self.assertEqual(index["total_bytes"], 16)
        clips = index["cameras"]["beach_camera"]["clips"]
        self.assertEqual([clip["id"] for clip in clips], [complete.stem])
        self.assertTrue(complete.exists())
        self.assertFalse(list(folder.glob(partial.stem + ".*")))

    def test_commit_file_supersedes_a_shorter_copy_of_the_same_event(self):
        self.latest.parent.mkdir(parents=True, exist_ok=True)
        target = self.video(0)
        target.parent.mkdir(parents=True)
        target.write_bytes(b"stub")
        self.incoming.write_bytes(b"complete clip")
        self.assertTrue(archive.commit_file(self.incoming, self.latest, target, 1, True))
        self.assertEqual(target.read_bytes(), b"complete clip")
        self.assertEqual(self.latest.read_bytes(), b"complete clip")
        # An identical or shorter re-download never churns the stored file.
        self.incoming.write_bytes(b"clip")
        self.assertFalse(archive.commit_file(self.incoming, self.latest, target, 1, True))
        self.assertEqual(target.read_bytes(), b"complete clip")

