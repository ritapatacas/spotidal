import re
from difflib import SequenceMatcher
from typing import Sequence, Set
import tidalapi
import unicodedata


def normalize(s) -> str:
    return unicodedata.normalize("NFD", s).encode("ascii", "ignore").decode("ascii")

def simple(str: str) -> str:
    # only take the first part of a string before any hyphens or brackets to account for different versions
    return (
        str.split("-")[0].strip().split("(")[0].strip().split("[")[0].strip()
    )

def isrc_match(td_track: tidalapi.Track, sp_track) -> bool:
    isrc = (sp_track.get("external_ids") or {}).get("isrc")
    return bool(isrc) and td_track.isrc == isrc

def duration_match(td_track: tidalapi.Track, sp_track, tolerance=2) -> bool:
    # the duration of the two tracks must be the same to within 2 seconds
    return abs(td_track.duration - sp_track["duration_ms"] / 1000) < tolerance

def name_match(td_track, sp_track) -> bool:
    def exclusion_rule(
        pattern: str, td_track: tidalapi.Track, sp_track
    ):
        spotify_has_pattern = pattern in sp_track["name"].lower()
        tidal_has_pattern = pattern in td_track.name.lower() or (
            not td_track.version is None and (pattern in td_track.version.lower())
        )
        return spotify_has_pattern != tidal_has_pattern

    # handle some edge cases
    if exclusion_rule("instrumental", td_track, sp_track):
        return False
    if exclusion_rule("acapella", td_track, sp_track):
        return False
    if exclusion_rule("remix", td_track, sp_track):
        return False

    # the simplified version of the Spotify track name must be a substring of the Tidal track name
    # Try with both un-normalized and then normalized
    simple_spotify_track = (
        simple(sp_track["name"].lower()).split("feat.")[0].strip()
    )
    return simple_spotify_track in td_track.name.lower() or normalize(
        simple_spotify_track
    ) in normalize(td_track.name.lower())

def artist_match(td: tidalapi.Track | tidalapi.Album, sp) -> bool:
    def split_artist_name(artist: str) -> Sequence[str]:
        if "&" in artist:
            return artist.split("&")
        elif "," in artist:
            return artist.split(",")
        else:
            return [artist]

    def get_td_artists(
        td: tidalapi.Track | tidalapi.Album, do_normalize=False
    ) -> Set[str]:
        result: list[str] = []
        for artist in td.artists:
            if do_normalize:
                artist_name = normalize(artist.name)
            else:
                artist_name = artist.name
            result.extend(split_artist_name(artist_name))
        return set([simple(x.strip().lower()) for x in result])

    def get_sp_artists(sp, do_normalize=False) -> Set[str]:
        result: list[str] = []
        for artist in sp["artists"]:
            if do_normalize:
                artist_name = normalize(artist["name"])
            else:
                artist_name = artist["name"]
            result.extend(split_artist_name(artist_name))
        return set([simple(x.strip().lower()) for x in result])

    # There must be at least one overlapping artist between the Tidal and Spotify track
    # Try with both un-normalized and then normalized
    if get_td_artists(td).intersection(get_sp_artists(sp)) != set():
        return True
    return (
        get_td_artists(td, True).intersection(get_sp_artists(sp, True))
        != set()
    )

def match(td_track, sp_track) -> bool:
    if not sp_track["id"]:
        return False
    return isrc_match(td_track, sp_track) or (
        duration_match(td_track, sp_track)
        and name_match(td_track, sp_track)
        and artist_match(td_track, sp_track)
    )

def test_album_similarity(sp_album, td_album, threshold=0.6):
    return SequenceMatcher(
        None, simple(sp_album["name"]), simple(td_album.name)
    ).ratio() >= threshold and artist_match(td_album, sp_album)

# --- looser fallback matching, tried only after the strict passes above
# have both failed (see search.py's td_search) ---
#
# artist_match()'s splitter only recognizes "&"/"," as joining multiple
# artists, so a single TIDAL artist credit like "Disclosure feat. Sam
# Smith" or "AC/DC" (a band name that happens to contain "/") never lines
# up against the Spotify side's separately-listed artists. This wider
# splitter also recognizes "feat."/"ft."/"x"/"×"/"and" as separators.
_LOOSE_ARTIST_SPLIT_RE = re.compile(r",|&|/|\bfeat\.?|\bft\.?|\bx\b|×|\band\b", re.IGNORECASE)

def split_artists_loose(artist: str) -> Sequence[str]:
    return [part.strip() for part in _LOOSE_ARTIST_SPLIT_RE.split(artist) if part.strip()]

def loose_name_match(td_track, sp_track) -> bool:
    return normalize(simple(sp_track["name"]).lower()) == normalize(simple(td_track.name).lower())

def loose_artist_match(td_track, sp_track) -> bool:
    td_names = [a.name for a in (td_track.artists or [])] or [td_track.artist.name]
    td_set = {normalize(simple(part)).lower() for name in td_names for part in split_artists_loose(name)}
    sp_set = {
        normalize(simple(part)).lower()
        for artist in sp_track["artists"]
        for part in split_artists_loose(artist["name"])
    }
    return bool(td_set & sp_set)

def loose_match(td_track, sp_track, duration_tolerance=10) -> bool:
    if not sp_track["id"]:
        return False
    return isrc_match(td_track, sp_track) or (
        duration_match(td_track, sp_track, tolerance=duration_tolerance)
        and loose_name_match(td_track, sp_track)
        and loose_artist_match(td_track, sp_track)
    )


def match_existing(sp_tracks, td_tracks, known) -> dict:
    """{source id: tidal id}, from what is already in the TIDAL playlist plus
    `known`, the pairs found by earlier runs.

    Known pairs that are in the playlist are taken without comparing anything;
    the rest is compared. What is on TIDAL wins over `known` when they disagree
    (it may be another version of the song); `known` only fills the gaps.
    """
    on_tidal = {track.id for track in td_tracks}
    matches = {sid: tid for sid, tid in known.items() if tid in on_tidal}
    explained = set(matches.values())
    available = [track for track in td_tracks if track.available]
    unclaimed = [track for track in available if track.id not in explained]
    for sp_track in sp_tracks:
        if sp_track["id"] in matches:
            continue
        # unclaimed first; then any, since two source tracks (single and album
        # version, say) can be the same track on TIDAL
        for td_track in (*unclaimed, *available):
            if match(td_track, sp_track):
                matches[sp_track["id"]] = td_track.id
                if td_track in unclaimed:
                    unclaimed.remove(td_track)
                break
    return {**known, **matches}
