import tidalapi
from typing import List, Sequence

from ..cache import failure_cache, track_match_cache
from ..type import spotify as t_spotify
from .match import match
from ....view import Text as txt


def populate_track_match_cache(
    sp_tracks_: Sequence[t_spotify.SpotifyTrack],
    td_tracks_: Sequence[tidalapi.Track],
):
    """Populate the track match cache with all the existing tracks in Tidal playlist corresponding to Spotify playlist"""

    def _populate_one_track_from_sp(spotify_track: t_spotify.SpotifyTrack):
        for idx, td_track in list(enumerate(td_tracks)):
            if td_track.available and match(td_track, spotify_track):
                track_match_cache.insert((spotify_track["id"], td_track.id))
                td_tracks.pop(idx)
                return

    def _populate_one_track_from_td(td_track: tidalapi.Track):
        for idx, spotify_track in list(enumerate(sp_tracks)):
            if td_track.available and match(td_track, spotify_track):
                track_match_cache.insert((spotify_track["id"], td_track.id))
                sp_tracks.pop(idx)
                return

    # make a copy of the tracks to avoid modifying original arrays
    sp_tracks = [t for t in sp_tracks_]
    td_tracks = [t for t in td_tracks_]

    # first populate from the tidal tracks
    for track in td_tracks:
        _populate_one_track_from_td(track)
    # then populate from the subset of Spotify tracks that didn't match (to account for many-to-one style mappings)
    for track in sp_tracks:
        _populate_one_track_from_sp(track)


def populate_track_match_cache_with_known_ids(
    sp_tracks: Sequence[t_spotify.SpotifyTrack],
    td_tracks: Sequence[tidalapi.Track],
    known_ids: dict,
):
    """Like `populate_track_match_cache`, but takes {spotify_id: tidal_id} pairs
    the library already knows (tracks.tidal_id).

    Pairs whose tidal track is already in the tidal playlist are accepted without
    comparing anything. Only the leftovers are matched against each other, so what
    is already on tidal still wins over the library when they disagree (the library
    may hold a different version of the song); the library only fills the gaps.
    """
    known = {}
    for spotify_id, tidal_id in known_ids.items():
        try:
            known[spotify_id] = int(tidal_id)
        except (TypeError, ValueError):
            continue

    on_tidal = {td_track.id for td_track in td_tracks}
    explained = {sid for sid, tid in known.items() if tid in on_tidal}
    for spotify_id in explained:
        track_match_cache.insert((spotify_id, known[spotify_id]))

    explained_tidal = {known[sid] for sid in explained}
    populate_track_match_cache(
        [sp for sp in sp_tracks if sp["id"] not in explained],
        [td for td in td_tracks if td.id not in explained_tidal],
    )

    for spotify_id, tidal_id in known.items():
        if track_match_cache.get(spotify_id) is None:
            track_match_cache.insert((spotify_id, tidal_id))


def extend_known_with_isrc(sp_tracks, known_ids, ids_by_isrc):
    """known_ids: {spotify_id: tidal_id} already known. For the Spotify tracks still
    without one, add what `ids_by_isrc` ({isrc: tidal_id}) says. Returns (known, count)."""
    known = dict(known_ids)
    added = 0
    for sp_track in sp_tracks:
        spotify_id = sp_track.get("id")
        if not spotify_id or spotify_id in known:
            continue
        isrc = (sp_track.get("external_ids") or {}).get("isrc")
        if isrc and isrc in ids_by_isrc:
            known[spotify_id] = ids_by_isrc[isrc]
            added += 1
    return known, added


def get_new_sp_tracks(
    sp_tracks: Sequence[t_spotify.SpotifyTrack],
) -> List[t_spotify.SpotifyTrack]:
    """Extracts only the tracks that have not already been seen in our Tidal caches"""
    results = []
    for spotify_track in sp_tracks:
        if not spotify_track["id"]:
            continue
        if not track_match_cache.get(
            spotify_track["id"]
        ) and not failure_cache.has_match_failure(spotify_track["id"]):
            results.append(spotify_track)
    return results


def get_tracks_for_new_td_playlist(
    sp_tracks: Sequence[t_spotify.SpotifyTrack],
) -> Sequence[int]:
    """gets list of corresponding tidal track ids for each spotify track, ignoring duplicates"""
    output = []
    seen_tracks = set()

    for t in sp_tracks:
        if not t["id"]:
            continue
        td_id = track_match_cache.get(t["id"])
        if td_id:
            if td_id in seen_tracks:
                track_name = t["name"]
                artist_names = ", ".join([artist["name"] for artist in t["artists"]])
                print(
                    txt.error(
                        f"'{track_name}', '{artist_names}' is duplicate and will be ignored"
                    )
                )
            else:
                output.append(td_id)
                seen_tracks.add(td_id)
    return output
