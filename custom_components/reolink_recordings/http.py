"""Authenticated HTTP views for serving Reolink recording assets."""

from __future__ import annotations

import mimetypes
from pathlib import Path
import re

from aiohttp import web

from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.core import HomeAssistant

from .archive import clip_datetime_from_stem
from .const import DATA_COORDINATOR, DOMAIN

_SLUG_RE = re.compile(r"[a-z0-9_]+")
_ARCHIVE_FILE_RE = re.compile(r"[a-z0-9_-]+\.(mp4|gif|jpg)")
_REGISTERED = f"{DOMAIN}_http_registered"


def iter_coordinators(hass: HomeAssistant):
    """Yield loaded coordinators, ignoring internal integration state."""
    for key, data in hass.data.get(DOMAIN, {}).items():
        if key.startswith("_") or not isinstance(data, dict):
            continue
        if (coordinator := data.get(DATA_COORDINATOR)) is not None:
            yield coordinator


def safe_filename(filename: str) -> bool:
    """Accept only plain media basenames, including legacy camera names."""
    return (
        bool(filename)
        and not any(c in filename for c in "/\\\x00")
        and (Path(filename).suffix.lower() in {".mp4", ".gif", ".jpg", ".jpeg"})
    )


def valid_archive_path(camera: str, filename: str) -> bool:
    """Validate both URL segments before serving or signing an archive path."""
    return bool(
        _SLUG_RE.fullmatch(camera)
        and _ARCHIVE_FILE_RE.fullmatch(filename)
        and clip_datetime_from_stem(Path(filename).stem) is not None
    )


def _find_file(roots: list[Path], camera: str | None, filename: str) -> Path | None:
    """Check files off the event loop. Latest assets are hardlinks or copies."""
    for root in roots:
        try:
            directory = root
            if camera is not None:
                directory = root / camera
                if root.is_symlink() or directory.is_symlink():
                    continue
            candidate = directory / filename
            if not candidate.is_symlink() and candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


async def _serve(hass: HomeAssistant, filename: str, camera: str | None = None) -> web.FileResponse:
    """Serve a file under a configured root with byte-range support."""
    roots = [Path(c.archive_root if camera is not None else c.recordings_dir) for c in iter_coordinators(hass)]
    path = await hass.async_add_executor_job(_find_file, roots, camera, filename)
    if path is None:
        raise web.HTTPNotFound(text="File not found")
    return web.FileResponse(
        path,
        headers={
            "Content-Type": mimetypes.guess_type(filename)[0] or "application/octet-stream",
            "Cache-Control": "private, no-cache",
        },
    )


class ReolinkRecordingsMediaView(HomeAssistantView):
    """Serve recording MP4/GIF/JPG files to authenticated users."""

    url = "/api/reolink_recordings/{filename}"
    name = "api:reolink_recordings:media"
    requires_auth = True

    async def get(self, request: web.Request, filename: str) -> web.StreamResponse:
        """Return the requested recording asset."""
        if not safe_filename(filename):
            raise web.HTTPBadRequest(text="Invalid filename")
        return await _serve(request.app[KEY_HASS], filename)


class ReolinkArchiveIndexView(HomeAssistantView):
    """Serve the coordinator's latest index snapshot without blocking on disk."""

    url = "/api/reolink_recordings/archive/index.json"
    name = "api:reolink_recordings:archive_index"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        """Return the first available archive index."""
        for coordinator in iter_coordinators(request.app[KEY_HASS]):
            if index := coordinator.archive_index:
                return web.json_response(index, headers={"Cache-Control": "no-store"})
        raise web.HTTPNotFound(text="No archive index yet")


class ReolinkArchiveMediaView(HomeAssistantView):
    """Serve an archived clip or thumbnail."""

    url = "/api/reolink_recordings/archive/{camera}/{filename}"
    name = "api:reolink_recordings:archive_media"
    requires_auth = True

    async def get(self, request: web.Request, camera: str, filename: str) -> web.StreamResponse:
        """Return a validated archive asset."""
        if not valid_archive_path(camera, filename):
            raise web.HTTPBadRequest(text="Invalid archive path")
        return await _serve(request.app[KEY_HASS], filename, camera)


def async_setup_http(hass: HomeAssistant) -> None:
    """Register authenticated views once per HA instance, across entry reloads."""
    if hass.data.get(_REGISTERED):
        return
    hass.http.register_view(ReolinkRecordingsMediaView())
    hass.http.register_view(ReolinkArchiveIndexView())
    hass.http.register_view(ReolinkArchiveMediaView())
    hass.data[_REGISTERED] = True
    hass.data.setdefault(DOMAIN, {}).pop("_http_view_registered", None)
