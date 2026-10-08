#!/usr/bin/env python3
"""
Copy the original Spotify "added on" dates from the snapshots made by
export_spotify_playlist.py / merge_spotify_playlists.py into the library db:
tracks.first_added_at (earliest ever seen for the track) and, for playlists
that are linked to Spotify, playlist_tracks.added_at. The earliest date always
wins, so importing twice, or importing snapshots taken after a merge, can only
move a date earlier. Nothing is created: a snapshot entry that matches no db
track is just counted.

Matching: Spotify track id, else ISRC, else title + first artist.

Dry run by default (reads a copy of the db). --apply backs the db up first.
Close spotidal before --apply.

    poetry run python scripts/import_added_at.py
    poetry run python scripts/import_added_at.py --apply [snapshot.json ...]
"""
import argparse
import importlib.util
import json
import shutil
import sqlite3
import tempfile
import time
from collections import defaultdict
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "check_sp", Path(__file__).resolve().parent / "check_spotify_playlists.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

LOGS = Path("~/.config/spotidal/logs").expanduser()


def read_merge_record(path):
    """merge_spotify_playlists.py record -> [(target playlist name, spotify track id, original added_at, title, artists)]
    for the tracks that were really inserted (skipped duplicates keep the target's own date)."""
    import csv

    rows = []
    with open(path, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if row["inserted_at_position"].startswith("skipped") or not row["original_added_at"]:
                continue
            rows.append((row["target"], row["uri"].rsplit(":", 1)[-1], row["original_added_at"],
                         row["name"], row["artists"]))
    return rows


def build_index(rows):
    """rows: (track_id, spotify_id, isrc, title, artist) -> three lookup dicts."""
    by_spotify, by_isrc, by_text = defaultdict(list), defaultdict(list), defaultdict(list)
    for track_id, spotify_id, isrc, title, artist in rows:
        if spotify_id:
            by_spotify[spotify_id].append(track_id)
        if isrc:
            by_isrc[isrc].append(track_id)
        by_text[check.track_key(None, title, artist)].append(track_id)
    return by_spotify, by_isrc, by_text


def match(track, index):
    """A snapshot item's track (Spotify API shape) -> db track ids ([] if none)."""
    by_spotify, by_isrc, by_text = index
    if track.get("id") in by_spotify:
        return by_spotify[track["id"]]
    isrc = (track.get("external_ids") or {}).get("isrc")
    if isrc and isrc in by_isrc:
        return by_isrc[isrc]
    artists = ", ".join(a.get("name", "") for a in track.get("artists") or [])
    return by_text.get(check.track_key(None, track.get("name"), artists), [])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("snapshots", nargs="*", help="snapshot json files (default: every one in the logs folder)")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    from spotidal.model.library import MusicLibrary
    from spotidal.model.settings import Settings

    settings = Settings()
    database = Path(settings.get_database_path()).expanduser()
    files = [Path(f) for f in args.snapshots] or sorted(LOGS.glob("spotify-snapshot-*.json"))
    if not files:
        raise SystemExit("no snapshots found")

    with tempfile.TemporaryDirectory() as tmp:
        working = database
        if args.apply:
            backup = database.with_name(f"{database.name}.bak-dates-{time.strftime('%Y%m%d-%H%M%S')}")
            shutil.copy(database, backup)
            print(f"backup: {backup.name}")
        else:
            working = Path(tmp) / "library.db"
            shutil.copy(database, working)
        library = MusicLibrary(Path(settings.get_download_dir()).expanduser(), str(working))
        connection = sqlite3.connect(library.database_path)
        index = build_index(connection.execute(
            "SELECT track_id, spotify_id, isrc, title, artist FROM tracks").fetchall())
        playlist_by_spotify = dict(connection.execute(
            "SELECT spotify_playlist_id, playlist_id FROM playlists WHERE spotify_playlist_id IS NOT NULL").fetchall())
        before = dict(connection.execute("SELECT track_id, first_added_at FROM tracks").fetchall())
        connection.close()

        earliest = {}          # track_id -> earliest date over every snapshot
        in_playlist = {}       # (playlist_id, track_id) -> earliest date
        seen = unmatched = 0
        for path in files:
            data = json.loads(path.read_text(encoding="utf-8"))
            playlist_id = playlist_by_spotify.get((data.get("playlist") or {}).get("id"))
            items = data.get("items", [])
            hits = 0
            for item in items:
                track, when = item.get("track") or {}, item.get("added_at")
                if not track.get("id") or not when:
                    continue
                seen += 1
                ids = match(track, index)
                if not ids:
                    unmatched += 1
                    continue
                hits += 1
                for track_id in ids:
                    if track_id not in earliest or when < earliest[track_id]:
                        earliest[track_id] = when
                    if playlist_id and (playlist_id, track_id) not in in_playlist or (
                            playlist_id and when < in_playlist[(playlist_id, track_id)]):
                        in_playlist[(playlist_id, track_id)] = when
            print(f"{path.name}: {len(items)} entries, {hits} matched a db track")

        # tracks a merge put into another playlist: in THAT playlist their "added on" is the original one
        playlist_by_name = dict(sqlite3.connect(library.database_path).execute(
            "SELECT name, playlist_id FROM playlists").fetchall())
        for record in sorted(LOGS.glob("spotify-merge-*.csv")):
            merged = 0
            for target, spotify_track_id, when, title, artists in read_merge_record(record):
                playlist_id = playlist_by_name.get(target)
                ids = index[0].get(spotify_track_id) or index[2].get(check.track_key(None, title, artists), [])
                for track_id in ids:
                    if playlist_id:
                        key = (playlist_id, track_id)
                        if key not in in_playlist or when < in_playlist[key]:
                            in_playlist[key] = when
                        merged += 1
                    if track_id not in earliest or when < earliest[track_id]:
                        earliest[track_id] = when
            print(f"{record.name}: {merged} inserted track(s) get their original date inside {target!r}")

        changed = {t: d for t, d in earliest.items() if before.get(t) is None or d < before[t]}
        print(f"\nentries read: {seen} | no db match: {unmatched} | db tracks that get an earlier or first date: {len(changed)}")
        if changed:
            dates = sorted(changed.values())
            print(f"dates range {dates[0][:10]} .. {dates[-1][:10]}")

        if not args.apply:
            print("\ndry run: nothing was changed. Add --apply.")
            return
        for track_id, when in changed.items():
            library.note_added_at(track_id, when)
        for (playlist_id, track_id), when in in_playlist.items():
            library.note_added_at(track_id, when, playlist_id=playlist_id)
        print(f"written: {len(changed)} track dates, {len(in_playlist)} playlist-membership dates (only where the track is a member)")


if __name__ == "__main__":
    main()
