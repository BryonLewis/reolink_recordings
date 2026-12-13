# Archive duplicate clips — fix plan (2026-12-13)

## Symptom

The recording-archive card on `hass.bryonlewis.com` lists the same event twice. Observed
index (`/api/reolink_recordings/archive/index.json`): **5 clips for 3 events**.

| Event | Clip A | Clip B |
| --- | --- | --- |
| 12:21:23 Vehicle | 7 s / 1 383 447 B | 8 s / 1 889 670 B |
| 11:09:13 Vehicle | 2 s / 714 827 B | 14 s / 2 662 045 B |
| 10:40:31 Motion | 1 881 479 B | — |

The pairs are not byte-identical: they are **the same hub event downloaded at different
completeness**. The hub re-reports a clip's duration while it is still being written, and
`duration` is part of `recording_id`:

```
0_2026/12/13_12:21:23_0:00:07_Unknown   → sha1[:6] = a00d89
0_2026/12/13_12:21:23_0:00:08_Unknown   → sha1[:6] = 26970a
```

`archive_clip_stem()` hashed `recording_id` into the filename, so a duration change produced
a new name → a second archive entry, while the earlier partial file was left in place.

Beach's own archive stayed clean (3 clips) only because both of its downloads of each event
returned the same duration, so the two names collided and overwrote each other.

## Root cause

Archive identity was keyed on `recording_id`, which contains a field the hub mutates
(`duration`). Filenames must be stable for the event, not for one download of it.

## Changes

1. **`archive.py`**
   - `archive_clip_stem(date, timestamp, event_type)` — digest is now
     `sha1("<iso>|<event_slug>")`, independent of duration/`recording_id`. Camera identity is
     the folder, so one event always resolves to one path. Filename shape (and the
     `_STEM` regex used for pruning) is unchanged.
   - `clip_identity(stem)` — the event a stem names, i.e. the stem without its 6-hex digest.
   - `refresh_index()` — compacts while it indexes: files sharing an identity keep the
     largest (most complete) copy, the rest and their previews are unlinked. This collapses
     both legacy duplicate pairs *and* a legacy file superseded by a new event-keyed one.
     Gated on `archive_enabled`, like retention.
   - `commit_file(..., replace_when_larger=False) -> bool` — a re-download of the same event
     that is bigger supersedes the stored file (a hub clip only ever grows while writing).
     Returns whether the incoming file was published, so previews can be regenerated.
2. **`coordinator.py`**
   - `_archive_target()` no longer passes `recording_id`.
   - Video commit passes `replace_when_larger=True`.
   - `_publish_previews(..., force=...)` regenerates the GIF/JPG when the clip was replaced,
     instead of linking the preview of the superseded shorter copy.
3. **`reolink-archive-card.js`** — one tile per `(camera, date, time, event)`, keeping the
   largest clip, so an index that still holds duplicates renders once.
4. **Tests** — stem stability across a duration change, compaction keeping the largest copy
   (and removing the loser's previews), and `commit_file` supersede/no-churn behaviour.

## Verification

- `python3 -m unittest discover -s tests` — 8 tests pass.
- Replayed against the five real clips fetched from main into a scratch tree:
  `refresh_index()` → **3 clips**, keeping 1 889 670 B / 2 662 045 B / 1 881 479 B.
- After deploy: `archive_count` on main drops 5 → 3 on the first refresh.

## Not changed

- Retention, index schema (`ARCHIVE_INDEX_VERSION`), media source, and the sensor contract.
- Backfill: the hub's own history is untouched — only copy-on-download behaviour changes.
