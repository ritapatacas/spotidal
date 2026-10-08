#!/usr/bin/env python3
"""
The TIDAL side of the playlist reorganisation (see reorganize_db_playlists.py).

Default is an INSPECTION: it only reads your TIDAL account and prints what each
involved playlist holds and what it proposes. Nothing is changed unless asked:

  --rename-swap        Shazam -> old Shazam, then My Shazam Tracks -> Shazam
                       (a rename keeps every track; nothing is deleted)
  --rename "OLD=>NEW"  rename one playlist (refused if NEW already exists on TIDAL)
  --delete "NAME" ...  delete these TIDAL playlists. Irreversible on TIDAL, so each
                       one is first saved to ~/.config/spotidal/logs/ as a csv of
                       its track ids and you are asked to confirm by typing its name
                       (or pass --yes to skip the question).

Downloaded files are never touched by any of this.

    poetry run python scripts/reorganize_tidal_playlists.py
    poetry run python scripts/reorganize_tidal_playlists.py --rename-swap
    poetry run python scripts/reorganize_tidal_playlists.py --delete "2605" --delete "trashy"
"""
import argparse
import asyncio
import csv
import time
from pathlib import Path

LOGS = Path("~/.config/spotidal/logs").expanduser()
SWAP = [("Shazam", "old Shazam"), ("My Shazam Tracks", "Shazam")]   # in this order
# an old-named TIDAL playlist next to the one Spotify's current name points to
OLD_VS_CURRENT = [("2603", "2026"), ("2510", "2025")]
MERGED = ["08 chills ", "2605", "2607", "rising techs", "smiling melancholy", "trashy", "wip pop classics", "level up"]


def overlap(first_ids, second_ids):
    """(shared, only in first, only in second) over distinct track ids."""
    a, b = set(first_ids), set(second_ids)
    return len(a & b), len(a - b), len(b - a)


def plan_swap(names_on_tidal, swap=SWAP):
    """Steps for the Shazam swap, or the reasons it cannot be done safely."""
    present = set(names_on_tidal)
    steps, problems = [], []
    for old, new in swap:
        if old not in present:
            problems.append(f"{old!r} is not on this TIDAL account")
    if swap[0][1] in present:
        problems.append(f"{swap[0][1]!r} already exists on TIDAL; the swap would clash")
    if not problems:
        steps = [f"rename {old!r} -> {new!r}" for old, new in swap]
    return steps, problems


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rename-swap", action="store_true")
    parser.add_argument("--delete", action="append", default=[], metavar="NAME")
    parser.add_argument("--rename", action="append", default=[], metavar="OLD=>NEW")
    parser.add_argument("--yes", action="store_true", help="do not ask before --delete")
    args = parser.parse_args()

    import spotidal.model.auth as auth
    from spotidal.model.helpers.sync.playlists_handler import get_td_playlists_wrapper
    from spotidal.model.helpers.tidalapi import get_all_playlist_tracks

    td = auth.get_td_session()
    playlists = get_td_playlists_wrapper(td)

    def tracks_of(name):
        return [str(t.id) for t in asyncio.run(get_all_playlist_tracks(playlists[name], show_log=False, show_progress=False))]

    print(f"TIDAL account {td.user.id}: {len(playlists)} playlists\n")
    print("involved playlists on TIDAL:")
    for name in [n for pair in SWAP for n in pair] + [n for pair in OLD_VS_CURRENT for n in pair] + MERGED:
        playlist = playlists.get(name)
        print(f"  {name!r:42s} " + (f"{getattr(playlist, 'num_tracks', '?')} tracks" if playlist else "-- not on TIDAL"))

    print("\n1. Shazam swap")
    steps, problems = plan_swap(playlists)
    for line in steps or [f"cannot: {p}" for p in problems]:
        print("   " + line)
    if steps:
        a, b = SWAP[0][0], SWAP[1][0]
        print(f"   content check: {a!r} has {len(tracks_of(a))} tracks, {b!r} has {len(tracks_of(b))}")

    print("\n2. old name vs the name Spotify uses now")
    for old, current in OLD_VS_CURRENT:
        if old in playlists and current in playlists:
            shared, only_old, only_current = overlap(tracks_of(old), tracks_of(current))
            print(f"   {old!r} and {current!r} both exist: {shared} shared, {only_old} only in {old!r}, "
                  f"{only_current} only in {current!r}")
            print(f"      -> the sync maintains {current!r}; {old!r} is only a leftover to delete once "
                  f"'only in {old!r}' is 0 or you accept losing those")
        elif old in playlists:
            print(f"   {old!r} exists, {current!r} does not -> a plain rename would do (not automated here)")
        else:
            print(f"   {old!r} is not on TIDAL")

    print("\n3. merged playlists that still exist on TIDAL (candidates for --delete):")
    for name in MERGED:
        if name in playlists:
            print(f"   {name!r} ({getattr(playlists[name], 'num_tracks', '?')} tracks)")

    if args.rename_swap:
        if problems:
            raise SystemExit("not renaming: " + "; ".join(problems))
        for old, new in SWAP:
            playlists[old].edit(title=new)
            print(f"renamed {old!r} -> {new!r}")
    for pair in args.rename:
        old, _, new = pair.partition("=>")
        if old not in playlists:
            print(f"not on TIDAL, skipped: {old!r}")
        elif new in playlists or not new:
            print(f"not renaming {old!r}: {new!r} already exists on TIDAL (or is empty)")
        else:
            playlists[old].edit(title=new)
            print(f"renamed {old!r} -> {new!r}")
    for name in args.delete:
        if name not in playlists:
            print(f"not on TIDAL, skipped: {name!r}")
            continue
        ids = tracks_of(name)
        backup = LOGS / f"tidal-playlist-backup-{time.strftime('%Y%m%d-%H%M%S')}-{name.strip().replace('/', '_')}.csv"
        with open(backup, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["playlist", "tidal_playlist_id", "tidal_track_id"])
            writer.writerows([[name, playlists[name].id, i] for i in ids])
        if not args.yes and input(
                f"delete TIDAL playlist {name!r} ({len(ids)} tracks, saved to {backup.name})? type the name to confirm: ") != name:
            print("  skipped")
            continue
        playlists[name].delete()
        print(f"  deleted {name!r}")


if __name__ == "__main__":
    main()
