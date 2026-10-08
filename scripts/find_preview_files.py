#!/usr/bin/env python3
"""
Find files in the library that are TIDAL previews saved as the full track, and
optionally move them out of the library.

A TIDAL account without a working subscription downloads ~30 s previews. The
file header still claims the full length, so the library lists them as fine and
never downloads them again. This decodes the end of each FLAC the database
lists to see whether the audio is really there, and does the same for the MP3
copy the downloader made next to it.

Dry run by default (nothing is moved):

    poetry run python scripts/find_preview_files.py                  # since 2026-10-01
    poetry run python scripts/find_preview_files.py --since 2026-09-01
    poetry run python scripts/find_preview_files.py --apply

--apply moves the previews (flac and mp3) to <download dir>/../_previews/ with
their folder layout kept, so they can be put back, then lets the library notice
they are gone. Those tracks then show up as "not downloaded" again. Close
spotidal before using --apply.
"""
import argparse
import csv
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter
from pathlib import Path

REPORT = Path("~/.config/spotidal/logs/preview_files.csv").expanduser()


def find_previews(rows, is_truncated):
    """rows: (file_id, absolute flac path, created_at) -> the ones that are previews."""
    return [row for row in rows if Path(row[1]).is_file() and is_truncated(row[1])]


def mp3_counterpart(flac_path, flac_root, mp3_root):
    return Path(mp3_root) / Path(flac_path).relative_to(flac_root).with_suffix(".mp3")


def move_preserving_layout(path, source_root, destination_root):
    target = Path(destination_root) / Path(path).relative_to(source_root)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(path), str(target))
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--since", default="2026-10-01", help="only files added on/after this date (YYYY-MM-DD)")
    parser.add_argument("--apply", action="store_true", help="really move them (default: dry run)")
    parser.add_argument("--to", help="where to move them (default: <download dir>/../_previews)")
    args = parser.parse_args()

    from spotidal.model.helpers import preview_guard
    from spotidal.model.helpers.type.file import Files
    from spotidal.model.library import MusicLibrary
    from spotidal.model.settings import Settings

    settings = Settings()
    database = Path(settings.get_database_path()).expanduser()
    download_dir = Path(settings.get_download_dir()).expanduser()
    app_settings = Files.SETTINGS.load() or {}

    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "library.db"
        shutil.copy(database, copy)
        connection = sqlite3.connect(copy)
        rows = connection.execute(
            "SELECT f.file_id, f.path, l.root_path, f.created_at FROM files f "
            "JOIN locations l ON l.location_id = f.location_id "
            "WHERE f.missing_at IS NULL AND f.format = 'flac' AND date(f.created_at) >= date(?)",
            (args.since,),
        ).fetchall()
        connection.close()

    candidates = [
        (file_id, str(Path(root).expanduser() / path), created, Path(root).expanduser())
        for file_id, path, root, created in rows
    ]
    print(f"checking {len(candidates)} flac file(s) added since {args.since} ...")
    previews = []
    for index, candidate in enumerate(candidates, 1):
        if index % 500 == 0:
            print(f"  {index}/{len(candidates)}")
        if find_previews([candidate], preview_guard.is_truncated):
            previews.append(candidate)

    per_day = Counter(str(created)[:10] for _, _, created, _ in previews)
    print(f"\n{len(previews)} of {len(candidates)} are previews")
    for day in sorted(per_day):
        print(f"  {day}: {per_day[day]}")

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    with open(REPORT, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["file_id", "path", "added"])
        for file_id, path, created, _ in previews:
            writer.writerow([file_id, path, created])
    print(f"list: {REPORT}")

    if not previews:
        return
    if not args.apply:
        print("\ndry run: nothing moved. Close spotidal and run again with --apply to move them.")
        return

    destination = Path(args.to).expanduser() if args.to else download_dir.parent / "_previews"
    moved = 0
    for _, path, _, root in previews:
        move_preserving_layout(path, root, destination / "flac")
        moved += 1
        mp3_root = Path(app_settings.get("mp3Directory", root.parent / "mp3")).expanduser()
        mp3 = mp3_counterpart(path, root, mp3_root)
        if mp3.is_file():
            move_preserving_layout(mp3, mp3_root, destination / "mp3")
    print(f"moved {moved} flac file(s) (and their mp3 copies) to {destination}")

    print("updating the library (disk vs db) ...")
    changes = MusicLibrary(download_dir, str(database)).reconcile_all()
    print(f"database updated: {changes}")


if __name__ == "__main__":
    sys.exit(main())
