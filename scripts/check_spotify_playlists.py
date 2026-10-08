#!/usr/bin/env python3
"""
Compare the playlists in the library db with the ones in your Spotify library
right now: which still exist, and for those that do not (deleted, unfollowed or
merged into another) which other playlist now holds their tracks.

Read-only: Spotify is only read, the db is read from a temporary copy.

    poetry run python scripts/check_spotify_playlists.py [name ...]   # default: every db playlist
"""
import csv
import re
import shutil
import sqlite3
import sys
import tempfile
import unicodedata
from pathlib import Path

REPORT = Path("~/.config/spotidal/logs/spotify_playlists_check.csv").expanduser()
MERGED_AT = 0.5   # this share of a playlist's tracks inside another one = "merged into it"


def _norm(text):
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def track_key(isrc, title, artist):
    """The same song reached through different Spotify ids still matches."""
    return f"isrc:{isrc}" if isrc else f"ta:{_norm(title)}|{_norm(str(artist).split(',')[0])}"


def overlaps(wanted, contents, minimum=MERGED_AT):
    """wanted: set of track keys; contents: {playlist name: set of keys}.
    -> [(share, shared, name)] best first, only those with at least `minimum`."""
    if not wanted:
        return []
    found = []
    for name, keys in contents.items():
        shared = len(wanted & keys)
        if shared and shared / len(wanted) >= minimum:
            found.append((shared / len(wanted), shared, name))
    return sorted(found, reverse=True)


def fetch_user_playlists(sp):
    playlists, offset = [], 0
    while True:
        page = sp.current_user_playlists(limit=50, offset=offset)
        playlists.extend(page["items"])
        if not page.get("next"):
            return playlists
        offset += 50


def fetch_keys(sp, playlist_id):
    keys, offset = set(), 0
    while True:
        page = sp.playlist_items(
            playlist_id, limit=100, offset=offset, additional_types=("track",),
            fields="next,items(track(id,name,artists(name),external_ids(isrc)))")
        for item in page["items"]:
            track = item.get("track") or {}
            if track.get("id"):
                keys.add(track_key((track.get("external_ids") or {}).get("isrc"), track.get("name"),
                                   ", ".join(a["name"] for a in track.get("artists", []))))
        if not page.get("next"):
            return keys
        offset += 100


def main():
    wanted_names = sys.argv[1:]
    import spotidal.model.auth as auth
    from spotidal.model.settings import Settings

    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "library.db"
        shutil.copy(Path(Settings().get_database_path()).expanduser(), copy)
        db = sqlite3.connect(copy)
        db_playlists = db.execute(
            "SELECT playlist_id, name, spotify_playlist_id FROM playlists ORDER BY lower(name)").fetchall()
        members = {}
        for playlist_id, name, _ in db_playlists:
            rows = db.execute(
                "SELECT t.isrc, t.title, t.artist FROM playlist_tracks pt JOIN tracks t ON t.track_id = pt.track_id "
                "WHERE pt.playlist_id = ?", (playlist_id,)).fetchall()
            members[name] = {track_key(*r) for r in rows}
        db.close()

    sp = auth.open_sp_session()
    me = sp.current_user()["id"]
    live = fetch_user_playlists(sp)
    print(f"spotify user {me}: {len(live)} playlists in the library "
          f"({sum(1 for p in live if p['owner']['id'] == me)} yours)\n")
    by_id = {p["id"]: p for p in live}

    contents = {}
    for index, playlist in enumerate(live, 1):
        try:
            contents[playlist["name"]] = fetch_keys(sp, playlist["id"])
        except Exception as error:
            print(f"  could not read '{playlist['name']}': {type(error).__name__}")
        if index % 25 == 0:
            print(f"  read {index}/{len(live)}")

    targets = [r for r in db_playlists if not wanted_names or r[1] in wanted_names]
    rows = []
    print(f"\n{'playlist (db)':38s} {'db':>4s}  state on Spotify")
    for _, name, sp_id in targets:
        keys = members.get(name, set())
        live_one = by_id.get(sp_id) if sp_id else None
        if live_one:
            mine = "yours" if live_one["owner"]["id"] == me else f"followed, owner {live_one['owner']['id']}"
            state = f"exists ({mine}), {live_one['tracks']['total']} tracks"
            merged = ""
        else:
            others = [o for o in overlaps(keys, {n: k for n, k in contents.items() if n != name})]
            if others:
                merged = "; ".join(f"{share:.0%} in '{other}'" for share, _, other in others[:3])
                state = f"NOT in your library; {merged}"
            else:
                merged = ""
                state = "NOT in your library; its tracks are in no other playlist" if keys else "NOT in your library"
        print(f"{name.strip()[:38]:38s} {len(keys):4d}  {state}")
        rows.append([name, len(keys), bool(live_one), state])

    in_db = {r[2] for r in db_playlists if r[2]}
    new = [p for p in live if p["id"] not in in_db]
    print(f"\n{len(new)} playlist(s) in your Spotify library that the db does not have:")
    for p in new:
        print(f"  {p['name']}  ({p['tracks']['total']} tracks, "
              f"{'yours' if p['owner']['id'] == me else 'owner ' + p['owner']['id']})")

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    with open(REPORT, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["playlist", "tracks_in_db", "exists_on_spotify", "state"])
        writer.writerows(rows)
    print(f"\ncsv: {REPORT}")


if __name__ == "__main__":
    main()
