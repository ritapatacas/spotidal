#!/usr/bin/env python3
"""
Put the tracks of one of your Spotify playlists into another, keeping their
chronology, and record every original "added on" date.

Spotify cannot set `added_at`: whatever we add gets "now" as its date. What this
does instead:
  * snapshots both playlists first (raw json + csv with the original dates),
  * inserts the source's tracks oldest first, AT THE START of the target when
    they are all older than the target's first entry (so the playlist reads in
    true chronological order), otherwise at the end,
  * skips tracks the target already has,
  * writes a merge record (csv) with each moved track's original added_at,
  * never deletes anything, from either playlist.

Dry run by default: it only reads and prints the plan. --apply needs a Spotify
token that may modify playlists; the first time, Spotify asks for your consent
in the browser.

    poetry run python scripts/merge_spotify_playlists.py "old Shazam" "Shazam"
    poetry run python scripts/merge_spotify_playlists.py "old Shazam" "Shazam" --apply
"""
import argparse
import csv
import importlib.util
import time
from pathlib import Path

_here = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("export_sp", _here / "export_spotify_playlist.py")
export = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(export)
_spec2 = importlib.util.spec_from_file_location("check_sp", _here / "check_spotify_playlists.py")
check = importlib.util.module_from_spec(_spec2)
_spec2.loader.exec_module(check)

CHUNK = 100   # Spotify accepts at most 100 uris per request


def entry_key(row):
    return check.track_key(row["isrc"], row["name"], row["artists"])


def plan_merge(source_rows, target_rows):
    """source_rows / target_rows: flattened snapshot rows. Returns a dict:
    to_add (oldest first), duplicates (already in the target), unusable (local
    files or removed tracks), position ("start" or "end") and late (how many of
    the tracks are NOT older than the target's first entry)."""
    target_keys = {entry_key(r) for r in target_rows if r["track_id"]}
    seen, to_add, duplicates, unusable = set(), [], [], []
    for row in sorted(source_rows, key=lambda r: (r["added_at"], int(r["position"]))):
        if not row["track_id"] or row["is_local"]:
            unusable.append(row)
            continue
        key = entry_key(row)
        if key in target_keys or key in seen:
            duplicates.append(row)
            continue
        seen.add(key)
        to_add.append(row)
    target_first = min((r["added_at"] for r in target_rows if r["added_at"]), default=None)
    late = [r for r in to_add if target_first and r["added_at"] > target_first]
    position = "start" if to_add and not late else "end"
    return {"to_add": to_add, "duplicates": duplicates, "unusable": unusable,
            "position": position, "late": late, "target_first": target_first}


def apply_plan(sp, target_id, plan):
    """Insert the planned tracks. Returns {uri: final 0-based position}."""
    uris = [r["uri"] for r in plan["to_add"]]
    placed = {}
    for index in range(0, len(uris), CHUNK):
        chunk = uris[index:index + CHUNK]
        if plan["position"] == "start":
            sp.playlist_add_items(target_id, chunk, position=index)
            for offset, uri in enumerate(chunk):
                placed[uri] = index + offset
        else:
            sp.playlist_add_items(target_id, chunk)
    return placed


def write_record(path, source_name, target_name, plan, placed):
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["source", "target", "uri", "name", "artists", "original_added_at",
                         "original_added_by", "inserted_at_position"])
        for row in plan["to_add"]:
            writer.writerow([source_name, target_name, row["uri"], row["name"], row["artists"],
                             row["added_at"], row["added_by"], placed.get(row["uri"], "end")])
        for row in plan["duplicates"]:
            writer.writerow([source_name, target_name, row["uri"], row["name"], row["artists"],
                             row["added_at"], row["added_by"], "skipped: already in the target"])


def find(playlists, name):
    matches = [p for p in playlists if p["name"] == name]
    if not matches:
        raise SystemExit(f"no playlist named {name!r} in your Spotify library")
    if len(matches) > 1:
        print(f"note: {len(matches)} playlists are named {name!r}; using the first")
    return matches[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source")
    parser.add_argument("target")
    parser.add_argument("--apply", action="store_true", help="really insert the tracks (default: dry run)")
    args = parser.parse_args()

    import spotidal.model.auth as auth

    write_scope = f"{auth.SPOTIFY_SCOPES}, playlist-modify-public, playlist-modify-private"
    sp = auth.open_sp_session(write_scope if args.apply else auth.SPOTIFY_SCOPES)
    playlists = check.fetch_user_playlists(sp)
    source, target = find(playlists, args.source), find(playlists, args.target)
    if source["id"] == target["id"]:
        raise SystemExit("source and target are the same playlist")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    source_rows, source_base = export.snapshot(sp, source, stamp)
    target_rows, target_base = export.snapshot(sp, target, stamp)
    plan = plan_merge(source_rows, target_rows)

    print(f"source {args.source!r}: {len(source_rows)} entries | target {args.target!r}: {len(target_rows)} entries "
          f"(public={target.get('public')})")
    print(f"snapshots: {source_base.name}, {target_base.name}")
    print(f"\nto add: {len(plan['to_add'])} | already in the target: {len(plan['duplicates'])} "
          f"| unusable (local/removed): {len(plan['unusable'])}")
    if plan["to_add"]:
        print(f"original dates: {plan['to_add'][0]['added_at']} .. {plan['to_add'][-1]['added_at']}")
        print(f"target's first entry: {plan['target_first']}")
    if plan["position"] == "start":
        print("position: START of the target (all of them are older than its first entry), oldest first")
    else:
        print(f"position: END of the target; {len(plan['late'])} track(s) are newer than the target's first entry,"
              " so the playlist will not read in chronological order")
    if target.get("public") and not source.get("public"):
        print("\nwarning: the source is private and the target is PUBLIC; these tracks will become visible.")
    for label, rows in (("first", plan["to_add"][:5]), ("last", plan["to_add"][-5:])):
        for row in rows:
            print(f"  {label}: {row['added_at'][:10]}  {row['name']} — {row['artists']}")

    if not args.apply:
        print("\ndry run: nothing was changed. Add --apply to insert the tracks.")
        return
    placed = apply_plan(sp, target["id"], plan)
    record = export.OUT_DIR / f"spotify-merge-{export.slug(args.source)}-into-{export.slug(args.target)}-{stamp}.csv"
    write_record(record, args.source, args.target, plan, placed)
    after, _ = export.snapshot(sp, target, stamp + "-after")
    print(f"\ninserted {len(plan['to_add'])} track(s); {args.target!r} now has {len(after)} entries")
    print(f"merge record with the original dates: {record}")
    print("nothing was removed from either playlist.")


if __name__ == "__main__":
    main()
