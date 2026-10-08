#!/usr/bin/env python3
"""
Compare two or more of your Spotify playlists by name: sizes, how many tracks
they share, and what is only in each. A song counts as the same by ISRC, or by
title + first artist when there is none. Read-only.

    poetry run python scripts/compare_playlists.py "untitled album" ".mp3"
    poetry run python scripts/compare_playlists.py "Shazam" "My Shazam Tracks" --show 60
"""
import argparse
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "check_sp", Path(__file__).resolve().parent / "check_spotify_playlists.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


def fetch_tracks(sp, playlist_id):
    """{key: (title, artists)} in playlist order, keeping the first of duplicates."""
    tracks, offset = {}, 0
    while True:
        page = sp.playlist_items(
            playlist_id, limit=100, offset=offset, additional_types=("track",),
            fields="next,items(track(id,name,artists(name),external_ids(isrc)))")
        for item in page["items"]:
            track = item.get("track") or {}
            if not track.get("id"):
                continue
            artists = ", ".join(a["name"] for a in track.get("artists", []))
            key = check.track_key((track.get("external_ids") or {}).get("isrc"), track.get("name"), artists)
            tracks.setdefault(key, (track.get("name"), artists))
        if not page.get("next"):
            return tracks
        offset += 100


def compare(a, b):
    """a, b: {key: (title, artists)} -> (only_a, shared, only_b) as lists of (title, artists)."""
    shared = [a[k] for k in a if k in b]
    return [a[k] for k in a if k not in b], shared, [b[k] for k in b if k not in a]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("names", nargs="+")
    parser.add_argument("--show", type=int, default=40, help="how many tracks to list per side")
    args = parser.parse_args()

    import spotidal.model.auth as auth

    sp = auth.open_sp_session()
    playlists = check.fetch_user_playlists(sp)
    chosen = {}
    for name in args.names:
        matches = [p for p in playlists if p["name"] == name]
        if not matches:
            raise SystemExit(f"no playlist named {name!r} in your Spotify library")
        if len(matches) > 1:
            print(f"note: {len(matches)} playlists are named {name!r}; using the first")
        chosen[name] = fetch_tracks(sp, matches[0]["id"])
        print(f"{name}: {len(chosen[name])} distinct tracks "
              f"({matches[0]['tracks']['total']} entries, owner {matches[0]['owner']['id']})")

    names = list(chosen)
    for i, first in enumerate(names):
        for second in names[i + 1:]:
            only_a, shared, only_b = compare(chosen[first], chosen[second])
            union = len(only_a) + len(shared) + len(only_b)
            print(f"\n== {first!r} vs {second!r}")
            print(f"shared: {len(shared)} | only in {first!r}: {len(only_a)} | "
                  f"only in {second!r}: {len(only_b)} | merged would have {union} distinct tracks")
            for label, group in ((f"only in {first!r}", only_a), (f"only in {second!r}", only_b)):
                print(f"\n-- {label} ({len(group)})")
                for title, artists in group[: args.show]:
                    print(f"   {title} — {artists}")
                if len(group) > args.show:
                    print(f"   ... and {len(group) - args.show} more")


if __name__ == "__main__":
    main()
