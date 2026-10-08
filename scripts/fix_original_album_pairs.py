#!/usr/bin/env python3
"""
Remove the compilation version of a song from a TIDAL playlist when the same
song is also there in its original-album version, and record the original in
the library so the next sync does not put the compilation back.

Only the songs listed in PAIRS are touched. For each one, the playlist's
versions whose album matches a "drop" pattern are removed, but only if another
version of the same song stays AND its duration is within DURATION_TOLERANCE_S
of the one being removed (a radio edit is not swapped for the album cut).
An unknown duration never counts as a match. Nothing is deleted from the library
database; only tracks.tidal_id is repointed to the version that stays.

Dry run by default: it prints what it would do and changes nothing.

    poetry run python scripts/fix_original_album_pairs.py                # dry run
    poetry run python scripts/fix_original_album_pairs.py --apply
    poetry run python scripts/fix_original_album_pairs.py "other playlist"

If the Spotify playlist itself contains both versions as separate entries, the
sync can bring the compilation back; the permanent fix is to delete that entry
in Spotify.
"""
import argparse
import asyncio
import shutil
import sqlite3
import sys
import time
from pathlib import Path

# (title, artist, album patterns to drop). A pattern is matched as a substring
# of the album name, or exactly when it starts with "=". All lowercase.
PAIRS = [
    ("my name is", "eminem", ["curtain call"]),
    ("the way i am", "eminem", ["curtain call"]),
    ("the real slim shady", "eminem", ["curtain call"]),
    ("you give love a bad name", "bon jovi", ["greatest hits"]),
    ("love.", "kendrick lamar", ["collectors edition"]),
    ("little talks", "of monsters and men", ["into the woods"]),
    ("johnny b. goode", "chuck berry", ["chess box"]),
    ("three little birds", "bob marley", ["legend"]),
    ("superstition", "stevie wonder", ["definitive collection"]),
    ("stayin' alive", "bee gees", ["=greatest"]),
    ("sweet disposition", "the temper trap", ["conditions remixed", "500) days of summer"]),
]

DEFAULT_PLAYLIST = "persistence of memory"
DURATION_TOLERANCE_S = 3


def _length(track):
    seconds = getattr(track, "duration", None)
    return f"{seconds // 60}:{seconds % 60:02d}" if seconds else "?"


def _same_length(a, b, tolerance=DURATION_TOLERANCE_S):
    first, second = getattr(a, "duration", None), getattr(b, "duration", None)
    return bool(first and second) and abs(first - second) <= tolerance


def _album(track):
    return (track.album.name if getattr(track, "album", None) else "").lower()


def _artist(track):
    return (track.artist.name if getattr(track, "artist", None) else "").lower()


def _is_dropped(album, patterns):
    return any(
        album == pattern[1:] if pattern.startswith("=") else pattern in album
        for pattern in patterns
    )


def plan_removals(tracks, pairs=PAIRS, tolerance=DURATION_TOLERANCE_S):
    """tracks: the playlist's tracks in order. Returns (plan, warnings); plan is
    a list of {"song", "drop": [(position, track)], "keep": [(position, track)]}
    where every dropped version has a kept one of (about) the same length."""
    plan, warnings = [], []
    for title, artist, patterns in pairs:
        versions = [
            (position, track) for position, track in enumerate(tracks, 1)
            if track.name.lower() == title and artist in _artist(track)
        ]
        candidates = [(p, t) for p, t in versions if _is_dropped(_album(t), patterns)]
        keep = [(p, t) for p, t in versions if (p, t) not in candidates]
        if not candidates:
            continue
        if not keep:
            warnings.append(
                f"{title} / {artist}: only the compilation version is on the playlist; left alone"
            )
            continue
        drop, used_keep = [], []
        for position, track in candidates:
            matching = [(p, t) for p, t in keep if _same_length(t, track, tolerance)]
            if matching:
                drop.append((position, track))
                used_keep.extend(m for m in matching if m not in used_keep)
            else:
                warnings.append(
                    f"{title} / {artist}: '{_album(track)}' ({_length(track)}) kept, no other "
                    f"version has the same length ({', '.join(_length(t) for _, t in keep)})"
                )
        if drop:
            plan.append({"song": f"{title} / {artist}", "drop": drop, "keep": used_keep})
    return plan, warnings


def remove_track_ids(playlist, drop_ids, fetch_tracks, remove_indices, max_rounds=10):
    """Delete the given track ids from the playlist, highest index first, and
    check after every round that nothing but those ids disappeared."""
    drop_ids = set(drop_ids)
    for _ in range(max_rounds):
        tracks = fetch_tracks(playlist)
        indices = [i for i, track in enumerate(tracks) if track.id in drop_ids]
        if not indices:
            return
        before = [track.id for track in tracks]
        playlist._reparse()  # fresh etag
        chunk = sorted(indices, reverse=True)[:20]
        try:
            remove_indices(playlist, chunk)
        except Exception as error:
            status = getattr(getattr(error, "response", None), "status_code", None)
            if status == 412:
                continue  # stale etag: look again from scratch
            raise
        after = [track.id for track in fetch_tracks(playlist)]
        expected = [track_id for i, track_id in enumerate(before) if i not in chunk]
        if after != expected:
            raise RuntimeError(
                "the playlist changed in an unexpected way after a delete; stopping. "
                "Run the sync to repair it."
            )
    raise RuntimeError("could not finish removing the tracks; run the script again")


def repoint_library(database, plan):
    """tracks.tidal_id: compilation -> the version that stays (only for tracks
    with no local file)."""
    connection = sqlite3.connect(database, timeout=30)
    changed = 0
    try:
        with connection:
            for item in plan:
                keep_id = str(item["keep"][0][1].id)
                title, _, artist = item["song"].partition(" / ")
                for _, track in item["drop"]:
                    cursor = connection.execute(
                        # never touch a track that has a file on disk: its tidal_id
                        # is what links the file to the library
                        "UPDATE tracks SET tidal_id=?, updated_at=datetime('now') "
                        "WHERE (tidal_id=? OR (spotify_id IS NOT NULL "
                        "AND lower(title)=? AND lower(artist) LIKE ? AND tidal_id IS NOT ?)) "
                        "AND NOT EXISTS (SELECT 1 FROM files f WHERE f.track_id = tracks.track_id "
                        "AND f.missing_at IS NULL)",
                        (keep_id, str(track.id), title, f"%{artist}%", keep_id),
                    )
                    changed += cursor.rowcount
    finally:
        connection.close()
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("playlist", nargs="?", default=DEFAULT_PLAYLIST)
    parser.add_argument("--apply", action="store_true", help="really delete (default: dry run)")
    args = parser.parse_args()

    import spotidal.model.auth as auth
    from spotidal.model.helpers.sync.playlists_handler import get_td_playlists_wrapper
    from spotidal.model.helpers.tidalapi import _remove_indices_from_playlist, get_all_playlist_tracks
    from spotidal.model.settings import Settings

    def fetch(playlist):
        return asyncio.run(get_all_playlist_tracks(playlist, show_log=False, show_progress=False))

    td_session = auth.get_td_session()
    playlist = get_td_playlists_wrapper(td_session).get(args.playlist)
    if not playlist:
        sys.exit(f"no playlist '{args.playlist}' on TIDAL")

    plan, warnings = plan_removals(fetch(playlist))
    for warning in warnings:
        print(f"! {warning}")
    if not plan:
        print("nothing to do")
        return
    drop_ids = []
    for item in plan:
        print(f"\n{item['song']}")
        for position, track in item["keep"]:
            print(f"   keep  #{position} {_album(track)} [{_length(track)}] ({track.id})")
        for position, track in item["drop"]:
            print(f"   drop  #{position} {_album(track)} [{_length(track)}] ({track.id})")
            drop_ids.append(track.id)
    print(f"\n{len(drop_ids)} track(s) to remove from '{args.playlist}'")

    if not args.apply:
        print("dry run: nothing changed. Run again with --apply to do it.")
        return

    remove_track_ids(playlist, drop_ids, fetch, _remove_indices_from_playlist)
    print("removed from TIDAL")
    database = Path(Settings().get_database_path()).expanduser()
    backup = database.with_name(f"{database.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy(database, backup)
    changed = repoint_library(database, plan)
    print(f"library: {changed} row(s) repointed (backup: {backup.name})")


if __name__ == "__main__":
    main()
