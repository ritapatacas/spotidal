#!/usr/bin/env python3
"""
For the tracks that lost their file (e.g. after removing previews), find out
which TIDAL playlists (and favorites) they belong to, and whether the library
database knows those playlists.

Read-only: reads the TIDAL account's playlists through the saved session and a
temporary copy of the database. Prints a table and writes a CSV.

    poetry run python scripts/where_are_lost_tracks.py [--since 2026-10-08]
"""
import argparse
import asyncio
import csv
import shutil
import sqlite3
import tempfile
from collections import defaultdict
from pathlib import Path

REPORT = Path("~/.config/spotidal/logs/lost_tracks_by_playlist.csv").expanduser()


def group_by_playlist(lost_ids, playlist_tracks):
    """playlist_tracks: {name: [tidal ids]} -> ({name: [lost ids in it]}, ids in none)."""
    found, seen = {}, set()
    for name, ids in playlist_tracks.items():
        inside = [i for i in dict.fromkeys(ids) if i in lost_ids]
        if inside:
            found[name] = inside
            seen.update(inside)
    return found, set(lost_ids) - seen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", default="2026-10-08")
    args = parser.parse_args()

    import spotidal.model.auth as auth
    from spotidal.model.helpers.sync.playlists_handler import get_td_playlists_wrapper
    from spotidal.model.helpers.tidalapi import get_all_playlist_tracks
    from spotidal.model.settings import Settings

    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "library.db"
        shutil.copy(Path(Settings().get_database_path()).expanduser(), copy)
        db = sqlite3.connect(copy)
        lost = {
            str(row[0]): (row[1], row[2])
            for row in db.execute(
                "SELECT DISTINCT t.tidal_id, t.title, t.artist FROM files f "
                "JOIN tracks t ON t.track_id = f.track_id "
                "WHERE f.missing_at IS NOT NULL AND date(f.missing_at) >= date(?) "
                "AND t.tidal_id IS NOT NULL AND NOT EXISTS ("
                "  SELECT 1 FROM files g JOIN tracks t2 ON t2.track_id = g.track_id "
                "  WHERE g.missing_at IS NULL AND t2.tidal_id = t.tidal_id)",
                (args.since,),
            )
        }
        in_db = {row[0] for row in db.execute("SELECT name FROM playlists")}
        db.close()
    print(f"{len(lost)} track(s) lost their file since {args.since}")

    td = auth.get_td_session()
    playlists = get_td_playlists_wrapper(td)
    contents = {}
    for index, (name, playlist) in enumerate(sorted(playlists.items(), key=lambda kv: kv[0].casefold()), 1):
        try:
            tracks = asyncio.run(get_all_playlist_tracks(playlist, show_log=False, show_progress=False))
            contents[name] = [str(t.id) for t in tracks]
        except Exception as error:
            print(f"  could not read '{name}': {type(error).__name__}")
        if index % 20 == 0:
            print(f"  read {index}/{len(playlists)} playlists")
    try:
        favorites = [str(t.id) for t in td.user.favorites.tracks(limit=None)]
    except Exception:
        favorites = []
    if favorites:
        contents["(favorites)"] = favorites

    found, nowhere = group_by_playlist(set(lost), contents)
    print(f"\n{'playlist':40s} {'in the db?':10s} {'lost tracks':>11s} {'of':>5s}")
    rows = []
    for name, ids in sorted(found.items(), key=lambda kv: -len(kv[1])):
        known = "yes" if name in in_db else "NO"
        print(f"{name[:40]:40s} {known:10s} {len(ids):11d} {len(contents[name]):5d}")
        for tidal_id in ids:
            rows.append([name, known, tidal_id, lost[tidal_id][1], lost[tidal_id][0]])
    covered = len(lost) - len(nowhere)
    not_in_db = sum(len(ids) for n, ids in found.items() if n not in in_db)
    print(f"\n{covered} of {len(lost)} are in some playlist/favorites on this TIDAL account; "
          f"{len(nowhere)} are in none")
    print(f"in playlists the db does not have: {not_in_db} (counting a track once per playlist)")
    for tidal_id in sorted(nowhere):
        rows.append(["(none)", "", tidal_id, lost[tidal_id][1], lost[tidal_id][0]])
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    with open(REPORT, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["playlist", "in_db", "tidal_id", "artist", "title"])
        writer.writerows(rows)
    print(f"csv: {REPORT}")


if __name__ == "__main__":
    main()
