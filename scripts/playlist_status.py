#!/usr/bin/env python3
"""
State of every playlist: what the library db holds, what is on disk, and what
the TIDAL account in use has. Read-only (a copy of the db, the saved TIDAL
session for the sizes). Prints the playlists that need attention and writes
the full table to ~/.config/spotidal/logs/playlist_status.csv.

    poetry run python scripts/playlist_status.py [--all] [--no-tidal]
"""
import argparse
import csv
import shutil
import sqlite3
import tempfile
from pathlib import Path

REPORT = Path("~/.config/spotidal/logs/playlist_status.csv").expanduser()
INCOMPLETE_BELOW = 0.9

QUERY = """
SELECT p.name,
       COUNT(DISTINCT t.track_id)                                                    AS members,
       COUNT(DISTINCT CASE WHEN t.tidal_id IS NOT NULL THEN t.track_id END)           AS with_tidal,
       COUNT(DISTINCT CASE WHEN t.tidal_id IS NULL AND t.tidal_not_found_at IS NOT NULL THEN t.track_id END) AS not_on_tidal,
       COUNT(DISTINCT CASE WHEN t.tidal_id IS NULL AND t.tidal_not_found_at IS NULL THEN t.track_id END)     AS unsearched,
       COUNT(DISTINCT CASE WHEN t.tidal_id IS NOT NULL AND EXISTS (
           SELECT 1 FROM files f JOIN tracks t2 ON t2.track_id = f.track_id
           WHERE f.missing_at IS NULL AND (t2.track_id = t.track_id OR t2.tidal_id = t.tidal_id)
       ) THEN t.track_id END)                                                        AS on_disk,
       COUNT(DISTINCT t.tidal_id)                                                    AS expected_on_tidal,
       p.spotify_playlist_id IS NOT NULL                                             AS has_spotify_id
FROM playlists p
LEFT JOIN playlist_tracks pt ON pt.playlist_id = p.playlist_id
LEFT JOIN tracks t ON t.track_id = pt.track_id
GROUP BY p.playlist_id
"""


def issues(row, tidal_size, selected):
    """Short reasons this playlist needs attention (empty = fine)."""
    found = []
    if row["members"] == 0:
        found.append("no members in the db")
    if row["unsearched"]:
        found.append(f"{row['unsearched']} not searched on TIDAL yet")
    if row["not_on_tidal"]:
        found.append(f"{row['not_on_tidal']} not on TIDAL")
    to_download = row["with_tidal"] - row["on_disk"]
    if to_download > 0:
        found.append(f"{to_download} to download")
    if tidal_size is None and row["expected_on_tidal"]:
        found.append("not on this TIDAL account")
    elif tidal_size is not None and row["expected_on_tidal"] and tidal_size < INCOMPLETE_BELOW * row["expected_on_tidal"]:
        found.append(f"incomplete on TIDAL ({tidal_size}/{row['expected_on_tidal']})")
    if selected and not row["has_spotify_id"]:
        found.append("selected but has no spotify id")
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="also list playlists with nothing to report")
    parser.add_argument("--no-tidal", action="store_true", help="skip the TIDAL account (db only)")
    args = parser.parse_args()

    from spotidal.model.helpers.type.file import Files
    from spotidal.model.library import MusicLibrary
    from spotidal.model.settings import Settings

    settings = Settings()
    selection = set(Files.SELECTION.load() or [])
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "library.db"
        shutil.copy(Path(settings.get_database_path()).expanduser(), copy)
        MusicLibrary(tmp, database_path=str(copy))  # brings the copy's schema up to date
        db = sqlite3.connect(copy)
        db.row_factory = sqlite3.Row
        rows = [dict(r) for r in db.execute(QUERY)]
        db.close()

    sizes, tidal_only = {}, []
    if not args.no_tidal:
        import spotidal.model.auth as auth
        from spotidal.model.helpers.sync.playlists_handler import get_td_playlists_wrapper

        account = get_td_playlists_wrapper(auth.get_td_session())
        sizes = {name: getattr(p, "num_tracks", None) for name, p in account.items()}
        known = {r["name"] for r in rows}
        tidal_only = sorted((n for n in account if n not in known), key=str.casefold)

    table = []
    for row in sorted(rows, key=lambda r: r["name"].casefold()):
        problems = issues(row, sizes.get(row["name"]) if sizes else row["expected_on_tidal"], row["name"] in selection)
        table.append((row, problems))

    needing = [(r, p) for r, p in table if p]
    print(f"{len(rows)} playlists in the db ({len(selection)} selected); {len(needing)} need attention\n")
    for row, problems in sorted(needing, key=lambda rp: -rp[0]["members"]):
        print(f"{row['name'][:38]:38s} {row['members']:5d} tracks | {'; '.join(problems)}")
    if args.all:
        print("\nfine:")
        for row, problems in table:
            if not problems:
                print(f"  {row['name'][:38]:38s} {row['members']:5d} tracks, {row['on_disk']} on disk")
    if tidal_only:
        print(f"\n{len(tidal_only)} playlists on the TIDAL account the db does not follow:")
        for name in tidal_only:
            print(f"  {name}  ({sizes.get(name)} tracks)")

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    with open(REPORT, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["playlist", "selected", "members", "with_tidal_id", "not_on_tidal", "unsearched",
                         "on_disk", "expected_on_tidal", "tidal_tracks", "issues"])
        for row, problems in table:
            writer.writerow([row["name"], row["name"] in selection, row["members"], row["with_tidal"],
                             row["not_on_tidal"], row["unsearched"], row["on_disk"], row["expected_on_tidal"],
                             sizes.get(row["name"], ""), "; ".join(problems)])
        for name in tidal_only:
            writer.writerow([name, False, "", "", "", "", "", "", sizes.get(name, ""), "on TIDAL, not followed by the db"])
    print(f"\ncsv: {REPORT}")


if __name__ == "__main__":
    main()
