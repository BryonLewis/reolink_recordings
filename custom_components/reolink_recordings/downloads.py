"""Stream direct and fragmented MP4 downloads into private staging files."""

from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import urljoin

CHUNK_SIZE = 4 * 1024 * 1024


@asynccontextmanager
async def staging_directory(hass, root: Path):
    """Keep staging and cleanup off the event loop, including on cancellation."""
    folder = await hass.async_add_executor_job(partial(TemporaryDirectory, dir=root))
    try:
        yield Path(folder.name)
    finally:
        await hass.async_add_executor_job(folder.cleanup)


def playlist_urls(playlist_url: str, playlist: str) -> list[str]:
    """Order the fMP4 initialization section before the media segments."""
    if "#EXT-X-KEY" in playlist:
        raise RuntimeError("HLS playlist is encrypted; cannot assemble the recording")

    base_url = playlist_url.split("?")[0].rsplit("/", 1)[0] + "/"
    init_uri = None
    segments: list[str] = []
    for line in playlist.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#EXT-X-MAP:"):
            match = re.search(r'URI="([^"]+)"', line)
            if match:
                init_uri = match.group(1)
            continue
        if line.startswith("#"):
            continue
        segments.append(line)

    if not segments:
        raise RuntimeError("HLS playlist contains no media segments")

    uris = [init_uri] if init_uri else []
    uris.extend(segments)

    return [urljoin(base_url, uri) for uri in uris]


async def download_file(hass, session, url: str, headers: dict[str, str], dest: Path) -> int:
    """Write into a fresh staging directory owned by the caller."""
    urls = [url]
    if ".m3u8" in url.split("?")[0].lower():
        async with session.get(url, headers=headers) as response:
            response.raise_for_status()
            urls = playlist_urls(url, await response.text())

    size = 0
    handle = await hass.async_add_executor_job(dest.open, "wb")
    try:
        for part in urls:
            start = size
            async with session.get(part, headers=headers) as response:
                response.raise_for_status()
                if "mpegurl" in (response.headers.get("content-type") or "").lower():
                    raise RuntimeError("Expected video data but received a playlist")
                async for chunk in response.content.iter_chunked(CHUNK_SIZE):
                    if chunk:
                        size += await hass.async_add_executor_job(handle.write, chunk)
            if size == start:
                raise RuntimeError("Empty recording or HLS segment")
    finally:
        await hass.async_add_executor_job(handle.close)
    return size
