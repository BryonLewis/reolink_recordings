"""Reolink media identifiers: None lists cameras; camera:<slug> lists videos.

latest:<slug> and legacy basenames resolve to the original authenticated API.
clip:<slug>/<file> and thumb:<slug>/<file> resolve to archive videos and images.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
import mimetypes
from pathlib import Path
from urllib.parse import quote

from homeassistant.components.http.auth import async_sign_path
from homeassistant.components.media_player.const import MediaClass, MediaType
from homeassistant.components.media_source.error import MediaSourceError, Unresolvable
from homeassistant.components.media_source.models import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
)
from homeassistant.core import HomeAssistant

from .archive import camera_slug
from .const import DOMAIN
from .http import iter_coordinators, safe_filename, valid_archive_path


@dataclass
class _Camera:
    name: str
    latest: str | None = None
    preview: str | None = None
    clips: list[dict] = field(default_factory=list)


def _api_media_url(path: str) -> str:
    return f"/api/{DOMAIN}/{quote(path)}"


async def async_get_media_source(hass: HomeAssistant) -> MediaSource:
    """Set up Reolink Recordings media source."""
    return ReolinkRecordingsMediaSource(hass)


class ReolinkRecordingsMediaSource(MediaSource):
    """Provide Reolink recordings as media sources."""

    name = "Reolink Recordings"

    def __init__(self, hass: HomeAssistant):
        super().__init__(DOMAIN)
        self.hass = hass

    def _cameras(self) -> dict[str, _Camera]:
        """Join current paths with each coordinator's most recent index snapshot."""
        cameras = {}
        for coordinator in iter_coordinators(self.hass):
            for name, path in coordinator.recording_paths.items():
                # Several camera aliases may point at the same latest file.
                slug = camera_slug(Path(path).stem.removesuffix("_latest"))
                camera = cameras.setdefault(slug, _Camera(name))
                camera.latest = Path(path).name
                preview = coordinator.snapshot_paths.get(name) or coordinator.jpg_snapshot_paths.get(name)
                if preview:
                    camera.preview = Path(preview).name
            for slug, entry in coordinator.archive_index.get("cameras", {}).items():
                camera = cameras.setdefault(slug, _Camera(entry["name"]))
                camera.clips = entry["clips"]
        return cameras

    def _thumbnail(self, path: str | None) -> str | None:
        """Image elements cannot send a bearer header. Sign only preview paths."""
        if not path:
            return None
        return async_sign_path(self.hass, _api_media_url(path), timedelta(minutes=10))

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        """Return relative API paths; HA handles signing for playback."""
        identifier = item.identifier or ""
        kind, separator, rest = identifier.partition(":")
        path = None
        if separator and kind in ("clip", "thumb"):
            slug, _, filename = rest.partition("/")
            extensions = (".mp4",) if kind == "clip" else (".gif", ".jpg")
            if filename.endswith(extensions) and valid_archive_path(slug, filename):
                camera = self._cameras().get(slug)
                if camera and any(rest in (c["file"], c.get("gif"), c.get("jpg")) for c in camera.clips):
                    path = f"archive/{rest}"
        elif separator and kind == "latest":
            if camera := self._cameras().get(rest):
                path = camera.latest
        elif safe_filename(identifier):
            for coordinator in iter_coordinators(self.hass):
                if any(
                    Path(p).name == identifier
                    for paths in (
                        coordinator.recording_paths,
                        coordinator.snapshot_paths,
                        coordinator.jpg_snapshot_paths,
                    )
                    for p in paths.values()
                ):
                    path = identifier
                    break
        if not path:
            raise Unresolvable("Unknown Reolink recording or preview")
        return PlayMedia(_api_media_url(path), mimetypes.guess_type(path)[0] or "application/octet-stream")

    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        """Browse camera directories and newest-first clip listings."""
        cameras = self._cameras()
        if not item.identifier:
            children = [
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=f"camera:{slug}",
                    title=camera.name,
                    media_class=MediaClass.DIRECTORY,
                    media_content_type="",
                    children_media_class=MediaClass.VIDEO,
                    can_play=False,
                    can_expand=True,
                    thumbnail=self._thumbnail(camera.preview),
                )
                for slug, camera in sorted(cameras.items(), key=lambda pair: pair[1].name)
            ]
            return BrowseMediaSource(
                domain=DOMAIN,
                identifier=None,
                title=self.name,
                media_class=MediaClass.DIRECTORY,
                media_content_type="",
                children_media_class=MediaClass.DIRECTORY,
                can_play=False,
                can_expand=bool(children),
                children=children,
            )
        kind, _, slug = item.identifier.partition(":")
        if kind != "camera" or slug not in cameras:
            raise MediaSourceError("Unknown Reolink camera or missing archive index")
        camera = cameras[slug]
        children = []
        if camera.latest:
            children.append(self._video(f"latest:{slug}", "Latest", camera.preview))
        for clip in camera.clips:
            title = f"{clip['date']} {clip['time'][:5]} · {clip['event_type']}"
            preview = clip.get("gif") or clip.get("jpg")
            children.append(self._video(f"clip:{clip['file']}", title, f"archive/{preview}" if preview else None))
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=item.identifier,
            title=camera.name,
            media_class=MediaClass.DIRECTORY,
            media_content_type="",
            children_media_class=MediaClass.VIDEO,
            can_play=False,
            can_expand=True,
            children=children,
        )

    def _video(self, identifier: str, title: str, preview: str | None) -> BrowseMediaSource:
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=identifier,
            title=title,
            media_class=MediaClass.VIDEO,
            media_content_type=MediaType.VIDEO,
            can_play=True,
            can_expand=False,
            thumbnail=self._thumbnail(preview),
        )
