#!/usr/bin/env python3
"""
Compare playlists on TIDAL with what the library database says they contain.

Read-only on both sides: it reads the TIDAL playlists through the saved
session and reads a temporary *copy* of the database (the copy avoids the
journal files SQLite wants to create next to the original).

For each playlist it prints how many tracks TIDAL has, how many playlist
members the database has, how many of those carry a tidal_id, and the
differences. A playlist that was fully synced shows 0 / 0 differences.

Usage:
    poetry run python scripts/check_tidal_playlists.py "persistence of memory" "electro heritage"
    poetry run python scripts/check_tidal_playlists.py          # those two
    poetry run python scripts/check_tidal_playlists.py --details # also list the differing tracks
"""
import asyncio
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

import spotidal.model.auth as auth
from spotidal.model.helpers.sync.playlists_handler import get_td_playlists_wrapper
from spotidal.model.helpers.tidalapi import get_all_playlist_tracks
from spotidal.model.settings import Settings

DEFAULT_PLAYLISTS = ["persistence of memory", "electro heritage"]


def db_members(database_copy, name):
    connection = sqlite3.connect(database_copy)
    try:
        rows = connection.execute(
            "SELECT DISTINCT t.track_id, t.tidal_id, t.title, t.artist, t.album FROM playlists p "
            "JOIN playlist_tracks pt ON pt.playlist_id = p.playlist_id "
            "JOIN tracks t ON t.track_id = pt.track_id WHERE p.name = ?",
            (name,),
        ).fetchall()
    finally:
        connection.close()
    return rows


def main():
    args = sys.argv[1:]
    details = "--details" in args
    names = [a for a in args if a != "--details"] or DEFAULT_PLAYLISTS
    database = Path(Settings().get_database_path()).expanduser()
    with tempfile.TemporaryDirectory() as tmp:
        database_copy = Path(tmp) / "library.db"
        shutil.copy(database, database_copy)

        td_session = auth.get_td_session()
        td_playlists = get_td_playlists_wrapper(td_session)

        for name in names:
            playlist = td_playlists.get(name)
            if not playlist:
                print(f"{name}: no such playlist on TIDAL")
                continue
            td_tracks = asyncio.run(
                get_all_playlist_tracks(playlist, show_log=False, show_progress=False)
            )
            td_ids = [str(track.id) for track in td_tracks]
            rows = db_members(database_copy, name)
            db_ids = {str(row[1]) for row in rows if row[1]}
            duplicates = len(td_ids) - len(set(td_ids))
            print(f"\n{name}")
            print(f"  on TIDAL            : {len(td_ids)} tracks ({duplicates} duplicated)")
            print(f"  database members    : {len(rows)} ({len(db_ids)} with a tidal_id)")
            print(f"  on TIDAL, not in db : {len(set(td_ids) - db_ids)}")
            print(f"  in db, not on TIDAL : {len(db_ids - set(td_ids))}")
            same_song = {}
            for position, track in enumerate(td_tracks, 1):
                artist = track.artist.name if track.artist else ""
                same_song.setdefault((track.name.lower(), artist.lower()), []).append(
                    (position, track)
                )
            twice = {k: v for k, v in same_song.items() if len(v) > 1}
            print(f"  same song twice     : {len(twice)} (different versions, e.g. after a failed album swap)")
            for versions in twice.values():
                for position, track in versions:
                    album = track.album.name if track.album else ""
                    print(f"     #{position} {track.name} | {track.artist.name if track.artist else ''} | {album} | {track.id}")
            if details:
                only_td = set(td_ids) - db_ids
                print("  -- on TIDAL, not in db (title | artist | album | tidal_id)")
                for track in td_tracks:
                    if str(track.id) in only_td:
                        artist = track.artist.name if track.artist else ""
                        album = track.album.name if track.album else ""
                        print(f"     {track.name} | {artist} | {album} | {track.id}")
                print("  -- in db, not on TIDAL (title | artist | album | tidal_id)")
                for _, tidal_id, title, artist, album in rows:
                    if tidal_id and str(tidal_id) not in set(td_ids):
                        print(f"     {title} | {artist} | {album} | {tidal_id}")


if __name__ == "__main__":
    main()
