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


def archive_clip_stem(date: str, timestamp: str, event_type: str) -> str:
    """Reject invalid hub times rather than dating a clip by download time.

    The name is keyed on the event (hub start time + event type), never on
    ``recording_id``. The hub re-reports a clip's duration while it is still being
    written, and that duration is part of ``recording_id``, so naming by it archived
    the same event again on every scan once the duration settled. Camera identity is
    the folder, so the same event always resolves to the same file.
    """
    parsed = datetime.strptime(f"{date.replace('/', '-')} {timestamp}", "%Y-%m-%d %H:%M:%S")
    identity = f"{parsed:%Y-%m-%dT%H:%M:%S}|{camera_slug(event_type or 'event')}"
    digest = hashlib.sha1(identity.encode(), usedforsecurity=False).hexdigest()[:6]
    return f"{parsed:%Y-%m-%d_%H-%M-%S}_{camera_slug(event_type or 'event')}_{digest}"


def clip_identity(stem: str) -> str:
    """The event a stem names, without the digest that distinguishes re-downloads."""
    return stem[:-7] if _STEM.fullmatch(stem) else stem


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


def commit_file(
    incoming: Path, latest: Path, archived: Path | None, minimum: int, replace_when_larger: bool = False
) -> bool:
    """Publish validated video or preview without modifying any existing inode.

    Returns whether ``incoming`` became the published file, so callers can refresh a
    preview that belonged to a superseded copy of the same event.
    """
    if incoming.stat().st_size < minimum:
        raise ValueError(f"Incomplete {incoming.suffix} download or preview")
    if archived is None:
        os.replace(incoming, latest)
        return True
    folder = archived.parent
    if folder.parent.is_symlink() or folder.is_symlink():
        raise OSError("Refusing symlinked archive directory")
    folder.mkdir(parents=True, exist_ok=True)
    stale = archived.is_symlink() or not archived.is_file() or archived.stat().st_size < minimum
    # A re-download of the same event only ever arrives more complete (a clip the hub
    # was still writing grows), so a larger file supersedes the stored one.
    if (
        not stale
        and replace_when_larger
        and incoming.stat().st_size > archived.stat().st_size
    ):
        stale = True
    if stale:
        os.replace(incoming, archived)
    link_or_copy(archived, latest)
    return stale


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
    count = size = removed = compacted = 0
    if enabled:
        root.mkdir(exist_ok=True)
    for folder in sorted(root.iterdir()) if root.exists() else ():
        slug = folder.name
        if slug != camera_slug(slug) or folder.is_symlink() or not folder.is_dir():
            continue
        clips = []
        kept: dict[str, tuple[Path, int]] = {}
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
            try:
                length = video.stat().st_size
            except OSError:
                continue
            # One clip per event: a re-download before this naming rule (or a second
            # copy of an event) keeps only the most complete file.
            identity = clip_identity(stem)
            previous = kept.get(identity)
            if previous is not None:
                if length <= previous[1]:
                    if enabled:
                        try:
                            for path in (gif, jpg, video):
                                path.unlink(missing_ok=True)
                            compacted += 1
                        except OSError as err:
                            _LOGGER.warning("Could not compact %s: %s", video.name, err)
                    continue
                if enabled:
                    try:
                        for path in (
                            previous[0].with_suffix(".gif"),
                            previous[0].with_suffix(".jpg"),
                            previous[0],
                        ):
                            path.unlink(missing_ok=True)
                        compacted += 1
                    except OSError as err:
                        _LOGGER.warning("Could not compact %s: %s", previous[0].name, err)
            kept[identity] = (video, length)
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
        if kept:
            # A superseded entry may already have been appended before its twin won.
            kept_ids = {video.stem for video, _ in kept.values()}
            clips = [clip for clip in clips if clip["id"] in kept_ids]
            clips.sort(key=lambda clip: clip["iso"], reverse=True)
            count += len(clips)
            size += sum(clip["size"] for clip in clips)
        if clips:
            cameras[slug] = {"name": slug.replace("_", " ").title(), "latest": f"{slug}_latest.mp4", "clips": clips}
    if removed:
        _LOGGER.info("Archive retention removed %s clip(s) older than %s days", removed, days)
    if compacted:
        _LOGGER.info("Archive compaction removed %s superseded clip file(s)", compacted)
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
