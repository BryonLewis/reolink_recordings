# Reolink Recordings — 7-Day Archive & Retention Implementation Plan

> **For Hermes:** implement task-by-task; each task ends with a verification command. Deploy is a separate, final phase — do not touch either HA instance until every local check passes.

**Goal:** Keep a rolling 7 days of Reolink Home Hub clips on **each** Home Assistant instance (main `hass.bryonlewis.com` and beach `beach.bryonlewis.com`), auto-delete older clips, and add a browsable archive view (HA media browser + a Lovelace card) so older recordings can be opened from either dashboard.

**Architecture:** The integration stops treating the download target as a single overwritable `*_latest.mp4`. Each successful download lands first in a per-camera archive directory under a timestamped name, and `*_latest.mp4` / `*_latest.gif` become links to the newest archive entry. A pruner runs at the end of every refresh cycle, an `index.json` describes what survives, and two new authenticated HTTP views plus an extended media source and a new card expose it. No new runtime dependencies, no cross-instance traffic.

**Tech Stack:** Home Assistant custom component (Python 3.12, aiohttp views, media_source models), vanilla-JS Lovelace card (no build step), HACS for deployment, existing CI (`hassfest`, `ruff`, `eslint`).

---

## 1. Context verified before writing this plan (2026-12-13)

| Fact | Evidence |
| --- | --- |
| Main's entry pulls from `https://beach.bryonlewis.com` (unique_id), stores at `reolink_recordings` → `/config/reolink_recordings` | `ha_get_integration` on main: entry `01M0QRYV…`, options `storage_path: reolink_recordings`, `resolution_preference: high`, `scan_interval: 60` |
| Beach's entry pulls from `http://homeassistant:80` (its own box), same storage path | `ha_get_integration` on beach: entry `01M0GJQM…` |
| Both instances already download every clip independently — archiving on both adds no new downloads | the two entries above |
| Only `<camera>_latest.mp4` is kept; the previous file is **deleted** before each write | `coordinator.py:706-720` (`os.remove(dest_path)`) |
| Media browsing exposes one playable item per camera, no time dimension | `media_source.py:110-151` |
| Only `reolink_recordings.refresh` is a service | `services.yaml` |
| Clip payload is HEVC/H.265 | downloaded main's clip, box scan: `hvc1` at offset 457, `mp4a` audio |
| Clip size ≈ 1.65 MB mp4 + 0.12 MB gif | HTTP `Content-Length` on `/api/reolink_recordings/beach_camera_latest.mp4` |
| ~18 recordings in the last 6.5 days (all `Motion`) → **≈ 30 MB/week** | `/api/history/period` on `sensor.beach_camera_latest_recording`, 2026-12-06 → 12-13 |
| No test suite; CI = hassfest + ruff + eslint | `.github/workflows/validate.yml`, no `tests/` |
| No `node`, no `ruff` in the Hermes container | `node -v` → 127, `python3 -m ruff` → missing (lint runs in CI only) |

**Consequence:** retention cost is negligible (≈30 MB/week/instance, ≈1.5 GB/year if retention were 1 year). The engineering risk is *playback and discoverability*, not disk.

## 2. Design decisions

1. **Archive the new clip, not the old one.** Download to `*_incoming.mp4`, validate size, then `os.replace()` into the archive name and link `*_latest.mp4` to it. This is idempotent: if the archive name already exists (same recording re-fetched), drop the incoming temp file and proceed. Never delete a valid latest before a new one is proven good.
2. **Clip timestamps come from the hub metadata** (`date` + `timestamp` attributes, e.g. `2026/12/13`, `10:02:12`), never from `now()` or file mtime. Retention and sorting must survive a re-download or a restore from backup.
3. **One clip name, stable and collision-free:** `<YYYY-MM-DD>_<HH-MM-SS>_<event>_<rid6>.<ext>` where `rid6` is `sha1(recording_id)[:6]`. Sorts lexicographically by time within a camera.
4. **Prune by clip timestamp in the filename** (no `stat()` needed), keep `*_latest.*` outside the pruned tree.
5. **The card reads a JSON index, not the filesystem.** One small authenticated endpoint so the frontend needs no directory scraping.
6. **No cross-instance proxy.** Both boxes archive locally (user's decision). The card is identical on both.
7. **Reuse the existing GIF generation** for per-clip thumbnails instead of generating twice: render `<clip>.gif` in the archive dir, then link it to `<slug>_latest.gif`.

## 3. On-disk layout

```
/config/reolink_recordings/
├── metadata/recordings.json          # unchanged (integration state)
├── recordings/
│   ├── beach_camera_latest.mp4       # hardlink (fallback: copy) → newest archive clip
│   ├── beach_camera_latest.gif
│   └── archive/
│       ├── index.json                # what the card fetches
│       └── beach_camera/
│           ├── 2026-12-13_10-02-12_motion_a1b2c3.mp4
│           ├── 2026-12-13_10-02-12_motion_a1b2c3.gif
│           └── 2026-12-12_18-41-55_vehicle_9f3d21.mp4
```

`index.json` schema (v1):

```json
{
  "version": 1,
  "generated": "2026-12-13T16:20:11+00:00",
  "retention_days": 7,
  "total_clips": 18,
  "total_bytes": 31457280,
  "cameras": {
    "beach_camera": {
      "name": "Beach Camera",
      "latest": "beach_camera_latest.mp4",
      "clips": [
        {
          "id": "2026-12-13_10-02-12_motion_a1b2c3",
          "file": "beach_camera/2026-12-13_10-02-12_motion_a1b2c3.mp4",
          "gif": "beach_camera/2026-12-13_10-02-12_motion_a1b2c3.gif",
          "date": "2026-12-13",
          "time": "10:02:12",
          "iso": "2026-12-13T10:02:12",
          "event_type": "Motion",
          "duration": "0:00:08",
          "size": 1734429
        }
      ]
    }
  }
}
```

`file`/`gif` are **relative to the archive root** so the card never needs to know the storage path.

## 4. Tasks

### Task 1: Constants and helpers

**Files:**
- Modify: `custom_components/reolink_recordings/const.py` (append)
- Modify: `custom_components/reolink_recordings/helpers.py` (append)
- Test: `python3 -m py_compile custom_components/reolink_recordings/const.py custom_components/reolink_recordings/helpers.py`

**const.py — append:**

```python
# Archive / retention
CONF_ARCHIVE_ENABLED = "archive_enabled"
DEFAULT_ARCHIVE_ENABLED = True
CONF_RETENTION_DAYS = "retention_days"
DEFAULT_RETENTION_DAYS = 7
ARCHIVE_INDEX_VERSION = 1
ARCHIVE_DIRNAME = "archive"
```

**helpers.py — append (keep `from __future__` imports at top, add `hashlib`/`re` if missing):**

```python
_ARCHIVE_NAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_(\d{2}-\d{2}-\d{2})_")


def camera_slug(name: str) -> str:
    """Return a filesystem-safe slug for a camera name."""
    return re.sub(r"[^a-z0-9]+", "_", (name or "camera").lower()).strip("_") or "camera"


def archive_clip_stem(date: str, timestamp: str, event_type: str, recording_id: str) -> str:
    """Build a sortable, collision-resistant clip stem from hub metadata."""
    day = (date or "").replace("/", "-").strip()
    clock = (timestamp or "").replace(":", "-").strip()
    if not day or not clock:
        raise ValueError("archive_clip_stem requires date and timestamp")
    rid = hashlib.sha1((recording_id or "").encode()).hexdigest()[:6]
    return f"{day}_{clock}_{camera_slug(event_type or 'event')}_{rid}"


def clip_datetime_from_stem(stem: str) -> datetime | None:
    """Parse the recording timestamp out of an archive clip stem."""
    match = _ARCHIVE_NAME_RE.match(stem)
    if not match:
        return None
    try:
        return datetime.strptime(f"{match.group(1)} {match.group(2)}", "%Y-%m-%d %H-%M-%S")
    except ValueError:
        return None
```

Requires `import hashlib`, `import re`, `from datetime import datetime` in `helpers.py`.

**Verify:** `python3 -m py_compile …` → exit 0; `python3 -c "import sys; sys.path.insert(0,'custom_components'); from reolink_recordings.helpers import archive_clip_stem; print(archive_clip_stem('2026/12/13','10:02:12','Motion','abc'))"` → `2026-12-13_10-02-12_motion_<6 hex>`.

### Task 2: Archive directories and options on the coordinator

**Files:**
- Modify: `custom_components/reolink_recordings/coordinator.py:103-152` (options block in `__init__`), `:153-183` (`_update_config_from_options`)

**Step 1:** after the `self.jpg_snapshot_paths` block in `__init__`, add:

```python
        # Archive / retention preferences
        self.archive_enabled = DEFAULT_ARCHIVE_ENABLED
        self.retention_days = DEFAULT_RETENTION_DAYS
        if entry:
            self.archive_enabled = entry.options.get(CONF_ARCHIVE_ENABLED, DEFAULT_ARCHIVE_ENABLED)
            self.retention_days = int(entry.options.get(CONF_RETENTION_DAYS, DEFAULT_RETENTION_DAYS))
```

**Step 2:** immediately after `self.recordings_dir = storage_dir / "recordings"` / `os.makedirs(...)` add:

```python
        # Archive root: <storage>/recordings/archive/<camera_slug>/
        self.archive_root = self.recordings_dir / ARCHIVE_DIRNAME
        os.makedirs(self.archive_root, exist_ok=True)
        self.archive_index_path = self.archive_root / "index.json"
```

**Step 3:** in `_update_config_from_options`, mirror the same two keys so an options-flow change applies without a restart:

```python
        if self.entry:
            self.archive_enabled = self.entry.options.get(CONF_ARCHIVE_ENABLED, DEFAULT_ARCHIVE_ENABLED)
            self.retention_days = int(
                self.entry.options.get(CONF_RETENTION_DAYS, DEFAULT_RETENTION_DAYS)
            )
```

Update the module imports from `.const` with `ARCHIVE_DIRNAME`, `CONF_ARCHIVE_ENABLED`, `CONF_RETENTION_DAYS`, `DEFAULT_ARCHIVE_ENABLED`, `DEFAULT_RETENTION_DAYS`, `ARCHIVE_INDEX_VERSION`; from `.helpers` with `archive_clip_stem`, `camera_slug`, `clip_datetime_from_stem`.

**Verify:** `python3 -m py_compile custom_components/reolink_recordings/coordinator.py` → exit 0.

### Task 3: Replace the destructive overwrite with archive-then-link

**Files:**
- Modify: `custom_components/reolink_recordings/coordinator.py:706-796`

**Step 1:** delete the `os.remove(dest_path)` block (`:712-720`) and change the destination to a temp incoming file:

```python
            # Download into a temp file, then commit to the archive — never destroy
            # the current latest until the new clip is proven good on disk.
            filename = f"{consistent_camera_name.replace(' ', '_').lower()}_latest.mp4"
            dest_path = self.recordings_dir / filename
            incoming_path = self.recordings_dir / f"{camera_slug}_incoming.mp4"
```

and pass `incoming_path` to `self._download_file(url, headers, incoming_path)`.

**Step 2:** replace the size guard and everything from `self.recording_paths[camera_name] = str(dest_path)` down to the end of the snapshot block with the commit sequence:

```python
                if incoming_path.exists() and incoming_path.stat().st_size < MIN_RECORDING_BYTES:
                    raise RuntimeError(
                        f"Downloaded recording is only {incoming_path.stat().st_size} bytes"
                    )

                # Clip metadata drives the archive name so names are stable across
                # re-downloads and restores.
                clip_stem = archive_clip_stem(
                    camera_data.get("date", ""),
                    camera_data.get("timestamp", ""),
                    camera_data.get("event_type", "event"),
                    recording_id or "",
                )
                camera_dir = self.archive_root / camera_slug
                os.makedirs(camera_dir, exist_ok=True)
                archive_video = camera_dir / f"{clip_stem}.mp4"

                if archive_video.exists() and _recording_file_is_usable(archive_video):
                    _LOGGER.debug("Archive already holds %s — dropping re-download", archive_video.name)
                    incoming_path.unlink(missing_ok=True)
                else:
                    os.replace(incoming_path, archive_video)

                _link_or_copy(archive_video, dest_path)

                self.recording_paths[camera_name] = str(dest_path)
                if camera_name != consistent_camera_name:
                    self.recording_paths[consistent_camera_name] = str(dest_path)

                if recording_id:
                    self.recording_cache[consistent_camera_name] = {
                        "recording_id": recording_id,
                        "timestamp": camera_data.get("timestamp"),
                        "event_type": camera_data.get("event_type"),
                        "duration": camera_data.get("duration"),
                        "path": str(dest_path),
                    }
```

**Step 3:** in the snapshot block, write the GIF/JPG next to the archived clip and link the latest names at them:

```python
                camera_slug_name = camera_slug
                if self.snapshot_format in [SNAPSHOT_FORMAT_GIF, SNAPSHOT_FORMAT_BOTH]:
                    gif_path = camera_dir / f"{clip_stem}.gif"
                    await self._generate_gif_snapshot(archive_video, gif_path)
                    if gif_path.exists():
                        latest_gif = self.recordings_dir / f"{camera_slug_name}_latest.gif"
                        _link_or_copy(gif_path, latest_gif)
                        self.snapshot_paths[camera_name] = str(latest_gif)
                        self.snapshot_paths[consistent_camera_name] = str(latest_gif)

                if self.snapshot_format in [SNAPSHOT_FORMAT_JPG, SNAPSHOT_FORMAT_BOTH]:
                    jpg_path = camera_dir / f"{clip_stem}.jpg"
                    await self._generate_jpg_snapshot(archive_video, jpg_path)
                    if jpg_path.exists():
                        latest_jpg = self.recordings_dir / f"{camera_slug_name}_latest.jpg"
                        _link_or_copy(jpg_path, latest_jpg)
                        self.jpg_snapshot_paths[camera_name] = str(latest_jpg)
                        self.jpg_snapshot_paths[consistent_camera_name] = str(latest_jpg)
```

**Step 4:** add module-level helpers near `_recording_file_is_usable`:

```python
def _link_or_copy(src: Path, dest: Path) -> None:
    """Point dest at src, preferring a hardlink and falling back to a copy."""
    dest.unlink(missing_ok=True)
    try:
        os.link(src, dest)
    except OSError:
        shutil.copy2(src, dest)
```

(add `import shutil` if absent.)

**Why the hardlink:** `_latest.mp4` and the archive entry stay one inode → no double disk use, and pruning the archive cannot leave a dangling latest (it unlinks the directory entry, not the data).

**Verify:** `python3 -m py_compile …`. After deployment (Task 11 verification) confirm two different `Last-Modified` values across two events and that `/config/reolink_recordings/recordings/archive/<cam>/` grows.

### Task 4: Index builder + pruner

**Files:**
- Modify: `custom_components/reolink_recordings/coordinator.py` (new methods after `_load_cached_metadata`, and a call at the end of `async_refresh`)

```python
    async def _rebuild_archive_index(self) -> dict[str, Any]:
        """Scan the archive tree and atomically write index.json."""
        return await self.hass.async_add_executor_job(self._rebuild_archive_index_sync)

    def _rebuild_archive_index_sync(self) -> dict[str, Any]:
        cameras: dict[str, Any] = {}
        total_clips = 0
        total_bytes = 0
        for camera_dir in sorted(p for p in self.archive_root.iterdir() if p.is_dir()):
            clips: list[dict[str, Any]] = []
            for video in sorted(camera_dir.glob("*.mp4"), reverse=True):
                stem = video.stem
                parsed = clip_datetime_from_stem(stem)
                if parsed is None:
                    continue
                parts = stem.split("_")
                event = parts[3].title() if len(parts) > 3 else "Event"
                gif = video.with_suffix(".gif")
                jpg = video.with_suffix(".jpg")
                size = video.stat().st_size
                total_clips += 1
                total_bytes += size
                clips.append(
                    {
                        "id": stem,
                        "file": f"{camera_dir.name}/{video.name}",
                        "gif": f"{camera_dir.name}/{gif.name}" if gif.exists() else None,
                        "jpg": f"{camera_dir.name}/{jpg.name}" if jpg.exists() else None,
                        "date": parsed.strftime("%Y-%m-%d"),
                        "time": parsed.strftime("%H:%M:%S"),
                        "iso": parsed.isoformat(),
                        "event_type": event,
                        "duration": None,
                        "size": size,
                    }
                )
            if clips:
                cameras[camera_dir.name] = {
                    "name": camera_dir.name.replace("_", " ").title(),
                    "latest": f"{camera_dir.name}_latest.mp4",
                    "clips": clips,
                }

        index = {
            "version": ARCHIVE_INDEX_VERSION,
            "generated": datetime.now(timezone.utc).isoformat(),
            "retention_days": self.retention_days,
            "total_clips": total_clips,
            "total_bytes": total_bytes,
            "cameras": cameras,
        }
        tmp = self.archive_index_path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(index, fh, indent=1)
        os.replace(tmp, self.archive_index_path)
        return index

    async def _prune_archive(self) -> int:
        """Delete archive clips older than retention_days; return deleted count."""
        if not self.archive_enabled or self.retention_days <= 0:
            return 0
        return await self.hass.async_add_executor_job(self._prune_archive_sync)

    def _prune_archive_sync(self) -> int:
        cutoff = datetime.now() - timedelta(days=self.retention_days)
        removed = 0
        for camera_dir in (p for p in self.archive_root.iterdir() if p.is_dir()):
            for video in camera_dir.glob("*.mp4"):
                parsed = clip_datetime_from_stem(video.stem)
                if parsed is None or parsed >= cutoff:
                    continue
                for path in (video, video.with_suffix(".gif"), video.with_suffix(".jpg")):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError as err:
                        _LOGGER.warning("Could not prune %s: %s", path, err)
                removed += 1
        if removed:
            _LOGGER.info("Archive retention removed %s clip(s) older than %s days",
                         removed, self.retention_days)
        return removed
```

**Call site** — at the end of `async_refresh`, after the download/event work and before/next to the existing metadata save:

```python
            await self._prune_archive()
            await self._rebuild_archive_index()
```

Also run both once from `async_setup_entry` (or on the first refresh) so a restart populates the index without waiting for a new clip.

**Important:** the pruner compares *clip* time (`parsed`) to `now()`, so the hub's clock and HA's clock must agree within a day; note this in the README and read it back via `sensor.<cam>_latest_recording`'s `date`/`timestamp` if clips vanish or linger.

**Verify:**
- `python3 -m py_compile …`
- Unit-style check without HA: import the helpers, build fake files in `/tmp/arch/beach_camera/2026-12-01_10-00-00_motion_aaaaaa.mp4`, run the sync prune with `retention_days=7` → file gone; with a today-stamped name → file kept.

### Task 5: New authenticated HTTP views

**Files:**
- Modify: `custom_components/reolink_recordings/http.py` (new views + registration in `async_setup_http`)

```python
class ReolinkArchiveIndexView(HomeAssistantView):
    """Serve the archive index to the dashboard card."""

    url = "/api/reolink_recordings/archive/index.json"
    name = "api:reolink_recordings:archive_index"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        for _key, entry_data in hass.data.get(DOMAIN, {}).items():
            if not isinstance(entry_data, dict):
                continue
            coordinator = entry_data.get(DATA_COORDINATOR)
            if coordinator and coordinator.archive_index_path.is_file():
                return web.FileResponse(
                    coordinator.archive_index_path,
                    headers={"Content-Type": "application/json", "Cache-Control": "no-store"},
                )
        raise web.HTTPNotFound(text="No archive index yet")


class ReolinkArchiveMediaView(HomeAssistantView):
    """Serve an archived clip/thumbnail by camera slug and filename."""

    url = "/api/reolink_recordings/archive/{camera}/{filename}"
    name = "api:reolink_recordings:archive_media"
    requires_auth = True

    async def get(self, request: web.Request, camera: str, filename: str) -> web.StreamResponse:
        if not _SLUG_RE.match(camera) or _safe_filename(filename) is None:
            raise web.HTTPBadRequest(text="Invalid archive path")
        hass: HomeAssistant = request.app["hass"]
        for _key, entry_data in hass.data.get(DOMAIN, {}).items():
            if not isinstance(entry_data, dict):
                continue
            coordinator = entry_data.get(DATA_COORDINATOR)
            if coordinator is None:
                continue
            candidate = (coordinator.archive_root / camera / filename).resolve()
            try:
                candidate.relative_to(coordinator.archive_root.resolve())
            except ValueError:
                raise web.HTTPBadRequest(text="Invalid archive path") from None
            if candidate.is_file():
                mime_type, _ = mimetypes.guess_type(str(candidate))
                return web.FileResponse(
                    candidate,
                    headers={"Content-Type": mime_type or "application/octet-stream"},
                )
        raise web.HTTPNotFound(text="File not found")
```

Add `_SLUG_RE = re.compile(r"^[a-z0-9_]+$")` and `import re`. Register both in `async_setup_http` (aiohttp resolves the 3-segment route separately from the existing 1-segment `{filename}` route; `archive/index.json` is claimed by the dedicated view).

**Verify:** `curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $HASS_TOKEN" https://hass.bryonlewis.com/api/reolink_recordings/archive/index.json` → 200; the same URL **without** the header → 401.

### Task 6: Media-source browsing with a real time dimension

**Files:**
- Modify: `custom_components/reolink_recordings/media_source.py:37-151`

**Identifier contract** (document at the top of the file):

| identifier | meaning | resolves to |
| --- | --- | --- |
| `None` | root, lists cameras | — |
| `camera:<slug>` | one camera's clips | — |
| `latest:<slug>` | that camera's newest clip | `/api/reolink_recordings/<slug>_latest.mp4` |
| `clip:<slug>/<file>` | one archived clip | `/api/reolink_recordings/archive/<slug>/<file>` |
| `thumb:<slug>/<file>` | archived GIF/JPG | `/api/reolink_recordings/archive/<slug>/<file>` |

Implementation outline:

1. In `async_resolve_media`, parse the identifier prefix; for `clip:`/`thumb:` return `PlayMedia(_api_media_url(f"archive/{rest}"), mime)` / `MediaSource` image; for `latest:`/bare filename keep today's behaviour. Keep the existing basename lookup as a fallback so old dashboards do not break.
2. `_async_browse_cameras`: children become one directory per camera (`identifier=f"camera:{slug}"`, `can_expand=True`, `thumbnail` = latest gif via `_api_media_url`), `children_media_class=MEDIA_CLASS_VIDEO`.
3. New `_async_browse_camera(slug)` reading the coordinator's cached index (`self._archive_index` refreshed from `index.json` on each browse — cheap at ~20 clips), producing one playable child per clip, `title` = `"2026-12-13 10:02 · Motion"`, `thumbnail` = the clip's GIF, plus a first child for the live latest clip.
4. Guard: unknown slug or missing index → `MediaSourceError` with a clear message.

**Verify:** HA UI → Media → "Reolink Recordings" → Beach Camera shows every archived clip; playing one from a Safari/iOS browser returns 200 on the archive URL in the network panel. (HEVC caveat — see Task 9.)

### Task 7: Options UI + translations

**Files:**
- Modify: `custom_components/reolink_recordings/config_flow.py:146-197`
- Modify: `custom_components/reolink_recordings/translations/en.json` (options step labels + errors)

```python
            vol.Optional(
                CONF_ARCHIVE_ENABLED,
                default=current_options.get(CONF_ARCHIVE_ENABLED, DEFAULT_ARCHIVE_ENABLED),
            ): bool,
            vol.Optional(
                CONF_RETENTION_DAYS,
                default=current_options.get(CONF_RETENTION_DAYS, DEFAULT_RETENTION_DAYS),
            ): vol.All(vol.Coerce(int), vol.Range(min=1, max=30)),
```

Translations: `"archive_enabled": "Keep an archive of past clips"`, `"retention_days": "Delete archived clips after (days)"`.

**Verify:** in HA, integration → Configure shows both fields with the current values; saving with `retention_days: 7` leaves `entry.options` containing `"retention_days": 7` (read back via `ha_get_integration`).

### Task 8: Surface archive counts on the sensor

**Files:**
- Modify: `custom_components/reolink_recordings/sensor.py` (attribute assembly, near `:251`)

Add to the attributes dict:

```python
            attributes["archive_count"] = len(self.coordinator.archive_clips_for(self._camera_name))
            attributes["archive_retention_days"] = self.coordinator.retention_days
```

with a small coordinator accessor `archive_clips_for(name)` returning the camera's clip list from the cached index (empty list when unknown). This gives the card a cheap header count and gives automations something to assert on.

**Verify:** `sensor.beach_camera_latest_recording` attributes include `archive_count` ≥ 1 after the first new clip.

### Task 9: The archive card

**Files:**
- Create: `custom_components/reolink_recordings/frontend/reolink-archive-card.js`
- Modify: `custom_components/reolink_recordings/frontend.py:14-17` (`CARD_FILES`)

Behaviour (keep it dependency-free, XSS-safe, and use `textContent` for all dynamic strings — the other two cards already follow this and ESLint enforces the globals):

1. `setConfig(config)` accepts `{ camera?: string, days?: number, columns?: number, show_filters?: boolean }`; invalid config throws so the card editor complains early.
2. Fetch `reolink_recordings/archive/index.json` through `this._hass.callApi('GET', …)` (auth + base URL handled by the frontend); fall back to `fetch('/api/…', {credentials:'same-origin'})` if `callApi` is unavailable.
3. Render a header: `N clips · X MB · 7-day retention`, then day sections (`Today`, `Yesterday`, then `Sat 13 Dec`), each a grid of tiles: thumbnail (`<img src="{gif}">` with `loading="lazy"`), event badge, time, duration.
4. Clicking a tile opens a dialog with `<video controls autoplay src="{file}">` **and** a `Download`/`Open` link plus the GIF as a visible fallback. If the video element fires `error` (HEVC in Chrome/Firefox), swap to the GIF and show "This browser can't play HEVC — open the file to view it."
5. Re-fetch on `hass.connection.subscribeEvents` for `reolink_recordings_updated` and on a 5-minute timer; reasonable card height with internal scroll.
6. Register `customElements.define('reolink-archive-card', …)` plus an editor class like the existing cards.

Add `"reolink-archive-card.js"` to `CARD_FILES` so `setup_frontend` copies it to `www/`.

**Verify:** `npm ci && npm run lint` locally if node exists (it does not in the Hermes container — rely on CI); after deploy, add the card to a dashboard and check the tiles render with real clips.

### Task 10: README + version bump

**Files:**
- Modify: `README.md` (features list, options table, "Viewing older recordings" section, resource URL `/local/reolink-archive-card.js?v=<version>`)
- Modify: `custom_components/reolink_recordings/manifest.json` → `"version": "0.4.0"`
- Modify: `hacs.json` unchanged

README must state plainly: retention is per-instance, pruning happens at the end of each refresh, clips are HEVC and may need Safari/iOS or a download for playback, and `*_latest.*` is never pruned.

**Verify:** `python3 -c "import json;print(json.load(open('custom_components/reolink_recordings/manifest.json'))['version'])"` → `0.4.0`.

### Task 11: Local smoke test without HA

**Files:** none (throwaway script in `/tmp`)

1. `python3 -m py_compile custom_components/reolink_recordings/*.py`
2. Drive `archive_clip_stem`, `clip_datetime_from_stem`, and the sync pruner against a scratch tree: create clips stamped 8 days old, 7 days old, today; run prune with `retention_days=7`; assert only the 8-day-old files disappear and the `_latest` names survive.
3. `python3 -c "import json;json.load(open('hacs.json'))"`.

**Expected:** compile exit 0, prune removes exactly 1 clip (plus its sidecars), latest files untouched.

### Task 12: Deploy to both instances (user's call, after review)

1. Branch + commit (identity must be `Bryon Lewis <61746913+BryonLewis@users.noreply.github.com>`; `main` is protected — push branch, `gh pr create`, `gh pr merge --merge`).
2. `git tag -a v0.4.0 && git push origin v0.4.0 && gh release create v0.4.0`.
3. Per instance (main, then beach): `ha_manage_hacs {action:"download", repository_id:"BryonLewis/reolink_recordings", version:"v0.4.0"}` → `ha_restart {confirm:true}`.
4. Verify per instance: `ha_get_integration {domain:"reolink_recordings", include_diagnostics:true}` reports `0.4.0`; `archive/index.json` returns 200 with clips; a new event appears in the archive within one refresh (~60 min scan or immediately via the event-driven path); `*_latest.mp4` still serves.
5. Retention proof: temporarily set `retention_days: 1` on **beach only**, wait for a refresh, confirm the prune log line and that today's clips remain; restore to 7.

## 5. Files likely to change

| File | Change |
| --- | --- |
| `custom_components/reolink_recordings/const.py` | 5 new constants |
| `custom_components/reolink_recordings/helpers.py` | slug/name/parse helpers |
| `custom_components/reolink_recordings/coordinator.py` | archive commit, index, prune, options |
| `custom_components/reolink_recordings/http.py` | 2 new authenticated views |
| `custom_components/reolink_recordings/media_source.py` | camera→clip browsing |
| `custom_components/reolink_recordings/config_flow.py` | 2 options |
| `custom_components/reolink_recordings/sensor.py` | `archive_count`, `archive_retention_days` |
| `custom_components/reolink_recordings/frontend.py` | ship the new card |
| `custom_components/reolink_recordings/frontend/reolink-archive-card.js` | new |
| `custom_components/reolink_recordings/translations/en.json` | labels |
| `custom_components/reolink_recordings/manifest.json` | 0.4.0 |
| `README.md` | docs |

## 6. Risks and tradeoffs

| Risk | Why it matters | Mitigation |
| --- | --- | --- |
| **HEVC playback in browsers** | clips are `hvc1`; Chrome/Firefox cannot decode → tile opens a black player | GIF thumbnail + explicit "open/download" link; detect `<video>` error and fall back; document Safari/iOS requirement. An on-demand H.264 transcode cache is a follow-up, not v1 (Pi 5 transcode cost). |
| Pruning by hub clock | `date`/`timestamp` come from the hub; if it drifts, clips linger or vanish early | Retention compares clip time to HA time; log a warning when a clip's time is >1 day in the past/future |
| Hardlink across filesystems | `_latest` and archive are under the same `storage_path`, so links work — unless `storage_path` is remapped mid-life | `_link_or_copy` falls back to `shutil.copy2` |
| Duplicate archive on both boxes | ~30 MB/week each; Pi SD-card writes | acceptable per user decision; card identical on both; retention is per-instance |
| ffmpeg GIF cost per clip | same count as today (one GIF per new clip), just written into the archive dir | reuse the single generation, link to `_latest.gif` |
| Race with `_scan_existing_files` | startup scan looks for `*_latest.mp4`; archive subdir must be excluded | it globs the recordings dir non-recursively — verify after the change |
| Index written on every refresh | trivial at ~20 clips | atomic `os.replace`; no-store cache header |

## 7. Decisions (settled 2026-12-13)

1. **Both dashboards get the archive card** — same card, same config, on main and beach.
2. **Retention is configurable, not hardcoded:** `archive_enabled` (default on) and `retention_days` (default 7, range 1–30). Turning `archive_enabled` off stops archiving and pruning but leaves existing files in place (no destructive surprise).
3. **No size cap.** Days alone govern retention; ~30 MB/week makes a byte cap pointless.

## 8. Open questions

1. Should **event types** be filterable in the card v1 (Motion/Person/Vehicle/Animal), or is one chronological feed enough? (Currently all beach events are `Motion`.)
2. Per-clip `duration` is `None` in the index v1 (the archive filename does not carry it). Persisting it needs a sidecar JSON per clip — worth it only if the card needs it.
3. Beach is a Pi: confirm free space on `/config` before enabling (30 MB/week makes this nearly certain).
