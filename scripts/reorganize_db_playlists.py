#!/usr/bin/env python3
"""
Bring the library db in line with how your Spotify playlists are now organised:

  1. rename db playlists to the name Spotify gives them today (matched by
     Spotify playlist id, so swaps like Shazam / old Shazam are safe),
  2. link db playlists that have no Spotify id yet (LINKS),
  3. remove playlists you merged into others (FUSED): their tracks are added to
     the destination playlist in the db when Spotify's destination has them
     too, then the playlist and its membership rows are deleted. Tracks and
     files are never deleted,
  4. update ~/.config/spotidal/selection.json the same way.

Dry run by default. --apply first copies the db and selection.json next to
themselves (*.bak-reorg-<time>). Close spotidal before --apply.

    poetry run python scripts/reorganize_db_playlists.py
    poetry run python scripts/reorganize_db_playlists.py --apply
"""
import argparse
import importlib.util
import json
import shutil
import tempfile
import time
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "check_sp", Path(__file__).resolve().parent / "check_spotify_playlists.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

# db name -> name of the Spotify playlist it should be linked to
LINKS = {"Smalltown Boy": "Smalltown Boy"}
# playlists that stay in the db but leave the selection (their content now lives elsewhere)
UNSELECT = {"old Shazam"}
# merged playlist (db name, exactly) -> db name of the playlist it went into (None: nothing to keep)
FUSED = {
    "08 chills ": "chilled chill",
    "2605": "2026",
    "2607": "2026",
    "rising techs": "melodic switch ",
    "smiling melancholy": "black as midnight on a moonless night",
    "trashy": "gen y party",
    "wip pop classics": "gen y party",
    "level up": None,
}


def plan_renames(db_playlists, live_by_id):
    """db_playlists: [(name, spotify_playlist_id)]; live_by_id: {id: spotify name}.
    -> {db name: spotify name} for the linked playlists whose name changed."""
    renames = {}
    for name, spotify_id in db_playlists:
        live_name = live_by_id.get(spotify_id) if spotify_id else None
        if live_name is not None and live_name.strip() != name.strip():
            renames[name] = live_name
    return renames


def after_renames(names, renames):
    return [renames.get(n, n) for n in names]


def plan_fused(fused, members, destination_keys):
    """fused: {name: destination or None}; members: {name: [(track_id, isrc, title, artist, added_at)]};
    destination_keys: {destination: set of Spotify track keys}.
    -> {name: {"destination", "move": [(track_id, added_at)], "left": n}}"""
    plan = {}
    for name, destination in fused.items():
        rows = members.get(name, [])
        keys = destination_keys.get(destination, set()) if destination else set()
        move = [(r[0], r[4]) for r in rows if destination and check.track_key(r[1], r[2], r[3]) in keys]
        plan[name] = {"destination": destination, "move": move, "left": len(rows) - len(move)}
    return plan


def update_selection(selection, renames, deleted, unselect=()):
    """selection: list of names. Renames are applied, then deleted/unselected names
    dropped, order kept, no duplicates."""
    result = []
    for name in selection:
        if name in deleted:
            continue
        name = renames.get(name, name)
        if name in unselect or name in result:
            continue
        result.append(name)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    import spotidal.model.auth as auth
    from spotidal.model.helpers.type.file import Files
    from spotidal.model.library import MusicLibrary
    from spotidal.model.settings import Settings

    settings = Settings()
    database = Path(settings.get_database_path()).expanduser()
    download_dir = Path(settings.get_download_dir()).expanduser()
    selection_path = Path("~/.config/spotidal/selection.json").expanduser()
    stamp = time.strftime("%Y%m%d-%H%M%S")

    with tempfile.TemporaryDirectory() as tmp:
        working = database
        if not args.apply:
            working = Path(tmp) / "library.db"
            shutil.copy(database, working)
        else:
            for source in (database, selection_path):
                shutil.copy(source, source.with_name(f"{source.name}.bak-reorg-{stamp}"))
            print(f"backups: {database.name}.bak-reorg-{stamp}, {selection_path.name}.bak-reorg-{stamp}")
        library = MusicLibrary(download_dir, str(working))

        sp = auth.open_sp_session()
        live = check.fetch_user_playlists(sp)
        live_by_id = {p["id"]: p["name"] for p in live}
        db_playlists = [(r[1], r[2]) for r in library_rows(library)]

        renames = plan_renames(db_playlists, live_by_id)
        print(f"\n1. renames ({len(renames)}):")
        for old, new in renames.items():
            print(f"   {old!r} -> {new!r}")

        links = {}
        taken = {sid for _, sid in db_playlists if sid}
        for db_name, spotify_name in LINKS.items():
            have = dict(db_playlists).get(db_name)
            candidates = [p for p in live if p["name"] == spotify_name and p["id"] not in taken]
            if db_name not in dict(db_playlists):
                print(f"   (skip link: no db playlist {db_name!r})")
            elif have:
                print(f"   (skip link: {db_name!r} already has a Spotify id)")
            elif len(candidates) != 1:
                print(f"   (skip link: {len(candidates)} Spotify playlists are named {spotify_name!r})")
            else:
                links[db_name] = candidates[0]["id"]
        print(f"\n2. links ({len(links)}):")
        for name, spotify_id in links.items():
            print(f"   {name!r} -> Spotify id {spotify_id}")

        names_after = after_renames([n for n, _ in db_playlists], renames)
        present = {n: [r for r in library.playlist_member_rows(n)] for n in FUSED if n in dict(db_playlists)}
        destinations = {d for d in FUSED.values() if d}
        dest_keys = {}
        for destination in destinations:
            if destination not in names_after:
                print(f"   (destination {destination!r} is not a db playlist)")
                continue
            live_match = [p for p in live if p["name"] == destination]
            if len(live_match) == 1:
                dest_keys[destination] = check.fetch_keys(sp, live_match[0]["id"])
        fused = {n: d for n, d in FUSED.items() if n in dict(db_playlists)}
        plan = plan_fused(fused, present, dest_keys)
        print(f"\n3. merged playlists to remove ({len(plan)}):")
        for name, info in plan.items():
            where = info["destination"] or "(nowhere)"
            print(f"   {name!r}: {len(info['move'])} track(s) go to {where!r}, "
                  f"{info['left']} are left without a playlist (still in the library); then the playlist is deleted")
        for name in set(FUSED) - set(fused):
            print(f"   (not in the db, skipped: {name!r})")

        selection = json.loads(selection_path.read_text(encoding="utf-8"))
        new_selection = update_selection(selection, renames, set(plan), UNSELECT)
        print(f"\n4. selection.json: {len(selection)} -> {len(new_selection)} names")
        for old in selection:
            if old in plan:
                print(f"   removes {old!r}")
            elif renames.get(old, old) in UNSELECT:
                print(f"   drops {renames.get(old, old)!r} (stays in the db, leaves the selection)")
            elif old in renames:
                print(f"   {old!r} -> {renames[old]!r}")

        if not args.apply:
            print("\ndry run: nothing was changed (the db was only read from a copy). Add --apply.")
            return

        library.rename_playlists(renames)
        for name, spotify_id in links.items():
            library.set_spotify_playlist_id(renames.get(name, name), spotify_id)
        for name, info in plan.items():
            if info["destination"] and info["move"]:
                library.add_members_by_name(info["destination"], info["move"])
            library.delete_playlist(name)
        selection_path.write_text(json.dumps(new_selection, ensure_ascii=False), encoding="utf-8")
        print("\ndone. Review with scripts/playlist_status.py and scripts/check_spotify_playlists.py.")


def library_rows(library):
    import sqlite3
    connection = sqlite3.connect(library.database_path)
    try:
        return connection.execute(
            "SELECT playlist_id, name, spotify_playlist_id FROM playlists ORDER BY lower(name)").fetchall()
    finally:
        connection.close()


if __name__ == "__main__":
    main()
