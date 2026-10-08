#!/usr/bin/env python3
"""
Save everything Spotify says about the tracks of one or more of your playlists,
including the original "added on" timestamp (`added_at`) and who added it, before
you merge, rename or delete them. Spotify cannot restore an added_at later: any
track added to another playlist gets "now" as its date.

Writes, per playlist, to ~/.config/spotidal/logs/:
  spotify-snapshot-<name>-<time>.json   the raw API items, nothing dropped
  spotify-snapshot-<name>-<time>.csv    one readable row per entry

Read-only on Spotify; touches no database.

    poetry run python scripts/export_spotify_playlist.py "Shazam" "My Shazam Tracks"
"""
import csv
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

OUT_DIR = Path("~/.config/spotidal/logs").expanduser()
FIELDS = [
    "playlist", "position", "added_at", "added_by", "track_id", "uri", "name", "artists",
    "album", "album_release_date", "duration_ms", "isrc", "explicit", "popularity",
    "disc_number", "track_number", "is_local", "available_markets",
]


def flatten(playlist_name, position, item):
    """One API playlist item -> one readable row. Entries whose track is gone
    (removed from Spotify's catalogue) keep their added_at and have empty track columns."""
    track = item.get("track") or {}
    album = track.get("album") or {}
    return {
        "playlist": playlist_name,
        "position": position,
        "added_at": item.get("added_at") or "",
        "added_by": (item.get("added_by") or {}).get("id", ""),
        "track_id": track.get("id") or "",
        "uri": track.get("uri") or "",
        "name": track.get("name") or "",
        "artists": ", ".join(a.get("name", "") for a in track.get("artists") or []),
        "album": album.get("name") or "",
        "album_release_date": album.get("release_date") or "",
        "duration_ms": track.get("duration_ms") or "",
        "isrc": (track.get("external_ids") or {}).get("isrc", ""),
        "explicit": track.get("explicit", ""),
        "popularity": track.get("popularity", ""),
        "disc_number": track.get("disc_number", ""),
        "track_number": track.get("track_number", ""),
        "is_local": bool(item.get("is_local") or track.get("is_local")),
        "available_markets": len(track.get("available_markets") or []),
    }


def summarize(rows):
    """(first added_at, last added_at, {year: entries}) over the rows that have a date."""
    dated = sorted(r["added_at"] for r in rows if r["added_at"])
    years = Counter(d[:4] for d in dated)
    return (dated[0] if dated else None, dated[-1] if dated else None, dict(sorted(years.items())))


def fetch_items(sp, playlist_id):
    items, offset = [], 0
    while True:
        page = sp.playlist_items(playlist_id, limit=100, offset=offset, additional_types=("track",))
        items.extend(page["items"])
        if not page.get("next"):
            return items
        offset += 100


def slug(text):
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower() or "playlist"


def snapshot(sp, playlist, stamp):
    """Write the json + csv snapshot of one playlist (an item of
    current_user_playlists). Returns (rows, base path without extension)."""
    name = playlist["name"]
    items = fetch_items(sp, playlist["id"])
    rows = [flatten(name, i, item) for i, item in enumerate(items, 1)]
    base = OUT_DIR / f"spotify-snapshot-{slug(name)}-{stamp}"
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    base.with_suffix(".json").write_text(
        json.dumps({"playlist": {k: playlist.get(k) for k in ("id", "name", "owner", "snapshot_id", "description")},
                    "taken_at": stamp, "items": items}, ensure_ascii=False, indent=1), encoding="utf-8")
    with open(base.with_suffix(".csv"), "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return rows, base


def main():
    names = sys.argv[1:]
    if not names:
        raise SystemExit(__doc__)
    import spotidal.model.auth as auth

    sp = auth.open_sp_session()
    playlists, offset = [], 0
    while True:
        page = sp.current_user_playlists(limit=50, offset=offset)
        playlists.extend(page["items"])
        if not page.get("next"):
            break
        offset += 50

    stamp = time.strftime("%Y%m%d-%H%M%S")
    for name in names:
        matches = [p for p in playlists if p["name"] == name]
        if not matches:
            print(f"no playlist named {name!r} in your Spotify library")
            continue
        rows, base = snapshot(sp, matches[0], stamp)
        first, last, years = summarize(rows)
        print(f"\n{name}: {len(rows)} entries (snapshot_id {matches[0].get('snapshot_id')})")
        print(f"  added between {first} and {last}")
        print(f"  per year: {years}")
        print(f"  added by: {dict(Counter(r['added_by'] for r in rows))}")
        print(f"  without a track (removed from the catalogue): {sum(1 for r in rows if not r['track_id'])}")
        print(f"  files: {base.with_suffix('.json')} / .csv")


if __name__ == "__main__":
    main()
