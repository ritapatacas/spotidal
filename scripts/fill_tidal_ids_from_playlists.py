#!/usr/bin/env python3
"""
Fill in missing tracks.tidal_id from the playlists you already have on TIDAL, with
no searching at all: every TIDAL track carries its ISRC, and the library knows the
ISRC of its tracks. A db track that has an ISRC and no tidal_id gets the id of the
TIDAL track with that ISRC.

An ISRC found under more than one TIDAL id (album and compilation versions) is
skipped, as is any track that is not available. Existing tidal_ids are never
overwritten, and a track earlier marked "not on tidal" is cleared when it is found.

Reads the TIDAL account (slow part: every playlist is read) and a copy of the db.
Dry run by default; --apply backs the db up first. Close spotidal before --apply.

    poetry run python scripts/fill_tidal_ids_from_playlists.py
    poetry run python scripts/fill_tidal_ids_from_playlists.py --apply
    poetry run python scripts/fill_tidal_ids_from_playlists.py "old Shazam" "Shazam"
"""
import argparse
import asyncio
import shutil
import sqlite3
import tempfile
import time
from collections import defaultdict
from pathlib import Path


def isrc_to_tidal(tracks):
    """tracks: iterable of (isrc, tidal_id, available). -> ({isrc: tidal_id}, conflicts)
    where conflicts are the ISRCs seen under more than one id."""
    seen = defaultdict(set)
    for isrc, tidal_id, available in tracks:
        if isrc and available:
            seen[isrc].add(str(tidal_id))
    resolved = {i: next(iter(ids)) for i, ids in seen.items() if len(ids) == 1}
    conflicts = sorted(i for i, ids in seen.items() if len(ids) > 1)
    return resolved, conflicts


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("playlists", nargs="*", help="TIDAL playlist names (default: all of them)")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    import spotidal.model.auth as auth
    from spotidal.model.helpers.sync.playlists_handler import get_td_playlists_wrapper
    from spotidal.model.helpers.tidalapi import get_all_playlist_tracks
    from spotidal.model.library import MusicLibrary
    from spotidal.model.settings import Settings

    settings = Settings()
    database = Path(settings.get_database_path()).expanduser()
    td = auth.get_td_session()
    playlists = get_td_playlists_wrapper(td)
    names = args.playlists or sorted(playlists, key=str.casefold)
    seen = []
    for index, name in enumerate(names, 1):
        if name not in playlists:
            print(f"not on TIDAL, skipped: {name!r}")
            continue
        try:
            tracks = asyncio.run(get_all_playlist_tracks(playlists[name], show_log=False, show_progress=False))
        except Exception as error:
            print(f"could not read {name!r}: {type(error).__name__}")
            continue
        seen.extend((getattr(t, "isrc", None), t.id, bool(getattr(t, "available", True))) for t in tracks)
        if index % 20 == 0:
            print(f"  read {index}/{len(names)} playlists ({len(seen)} tracks)")
    resolved, conflicts = isrc_to_tidal(seen)
    print(f"\nTIDAL tracks read: {len(seen)} | distinct ISRCs: {len(resolved) + len(conflicts)} "
          f"| unambiguous: {len(resolved)} | skipped (several versions): {len(conflicts)}")

    with tempfile.TemporaryDirectory() as tmp:
        working = database
        if args.apply:
            backup = database.with_name(f"{database.name}.bak-isrc-{time.strftime('%Y%m%d-%H%M%S')}")
            shutil.copy(database, backup)
            print(f"backup: {backup.name}")
        else:
            working = Path(tmp) / "library.db"
            shutil.copy(database, working)
        library = MusicLibrary(Path(settings.get_download_dir()).expanduser(), str(working))
        connection = sqlite3.connect(library.database_path)
        wanted = [(isrc,) for (isrc,) in connection.execute(
            "SELECT DISTINCT isrc FROM tracks WHERE isrc IS NOT NULL AND tidal_id IS NULL")]
        connection.close()
        usable = {isrc: resolved[isrc] for (isrc,) in wanted if isrc in resolved}
        print(f"db tracks without a tidal_id: {len(wanted)} distinct ISRCs | answered by TIDAL playlists: {len(usable)}")
        if not args.apply:
            print("\ndry run: nothing changed. Add --apply.")
            return
        print(f"filled {library.fill_tidal_ids_by_isrc(usable)} track row(s)")


if __name__ == "__main__":
    main()
