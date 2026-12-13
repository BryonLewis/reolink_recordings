"""Local clip storage. Run filesystem operations in the HA executor."""

from datetime import UTC, datetime, timedelta
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from typing import Any

from .const import ARCHIVE_INDEX_VERSION

_LOGGER = logging.getLogger(__name__)
_STEM = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}-[0-9]{2}_[a-z0-9]+(?:_[a-z0-9]+)*_[0-9a-f]{6}")


def camera_slug(name: str) -> str:
    """Normalize a single path component."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "camera"


def archive_clip_stem(date: str, timestamp: str, event_type: str, recording_id: str) -> str:
    """Reject invalid hub times rather than dating a clip by download time."""
    parsed = datetime.strptime(f"{date.replace('/', '-')} {timestamp}", "%Y-%m-%d %H:%M:%S")
    digest = hashlib.sha1(recording_id.encode(), usedforsecurity=False).hexdigest()[:6]
    return f"{parsed:%Y-%m-%d_%H-%M-%S}_{camera_slug(event_type or 'event')}_{digest}"


def clip_datetime_from_stem(stem: str) -> datetime | None:
    """Only strictly recognized archive files are candidates for deletion."""
    if not _STEM.fullmatch(stem):
        return None
    try:
        return datetime.strptime(stem[:19], "%Y-%m-%d_%H-%M-%S")
    except ValueError:
        return None


def link_or_copy(source: Path, latest: Path) -> None:
    """Stage beside latest so even a failed fallback copy preserves the old file."""
    with TemporaryDirectory(dir=latest.parent) as folder:
        staged = Path(folder) / latest.name
        try:
            os.link(source, staged)
        except OSError:
            shutil.copy2(source, staged)
        os.replace(staged, latest)


def commit_file(incoming: Path, latest: Path, archived: Path | None, minimum: int) -> None:
    """Publish validated video or preview without modifying any existing inode."""
    if incoming.stat().st_size < minimum:
        raise ValueError(f"Incomplete {incoming.suffix} download or preview")
    if archived is None:
        os.replace(incoming, latest)
        return
    folder = archived.parent
    if folder.parent.is_symlink() or folder.is_symlink():
        raise OSError("Refusing symlinked archive directory")
    folder.mkdir(parents=True, exist_ok=True)
    if archived.is_symlink() or not archived.is_file() or archived.stat().st_size < minimum:
        os.replace(incoming, archived)
    link_or_copy(archived, latest)


def _preview(path: Path) -> str | None:
    if not path.is_symlink() and path.is_file() and path.stat().st_size:
        return f"{path.parent.name}/{path.name}"
    return None


def refresh_index(root: Path, enabled: bool, days: int, now: datetime) -> dict[str, Any]:
    """Prune and index in one pass, comparing local hub and HA wall times."""
    if root.is_symlink():
        raise OSError("Refusing symlinked archive root")
    if not 1 <= days <= 30:
        raise ValueError("Invalid retention period")
    cutoff = now.replace(tzinfo=None, microsecond=0) - timedelta(days=days)
    cameras = {}
    count = size = removed = 0
    if enabled:
        root.mkdir(exist_ok=True)
    for folder in sorted(root.iterdir()) if root.exists() else ():
        slug = folder.name
        if slug != camera_slug(slug) or folder.is_symlink() or not folder.is_dir():
            continue
        clips = []
        for video in sorted(folder.glob("*.mp4"), reverse=True):
            stem = video.stem
            stamp = clip_datetime_from_stem(stem)
            if stamp is None or video.is_symlink() or not video.is_file():
                continue
            gif, jpg = video.with_suffix(".gif"), video.with_suffix(".jpg")
            if enabled and stamp < cutoff:
                try:
                    for path in (gif, jpg, video):
                        path.unlink(missing_ok=True)
                    removed += 1
                    continue
                except OSError as err:
                    _LOGGER.warning("Could not prune %s: %s", video.name, err)
            length = video.stat().st_size
            size += length
            count += 1
            clips.append(
                {
                    "id": stem,
                    "file": f"{slug}/{video.name}",
                    "gif": _preview(gif),
                    "jpg": _preview(jpg),
                    "date": stamp.date().isoformat(),
                    "time": stamp.time().isoformat(),
                    "iso": stamp.isoformat(),
                    "event_type": stem[20:-7].replace("_", " ").title(),
                    "duration": None,
                    "size": length,
                }
            )
        if clips:
            cameras[slug] = {"name": slug.replace("_", " ").title(), "latest": f"{slug}_latest.mp4", "clips": clips}
    if removed:
        _LOGGER.info("Archive retention removed %s clip(s) older than %s days", removed, days)
    index = {
        "version": ARCHIVE_INDEX_VERSION,
        "generated": now.astimezone(UTC).isoformat(),
        "archive_enabled": enabled,
        "retention_days": days,
        "total_clips": count,
        "total_bytes": size,
        "cameras": cameras,
    }
    if enabled:
        with TemporaryDirectory(dir=root) as folder_name:
            staged = Path(folder_name) / "index.json"
            staged.write_text(json.dumps(index), encoding="utf-8")
            os.replace(staged, root / "index.json")
    return index
