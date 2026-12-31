import asyncio
import re

import spotipy

from .request_utils import repeat_on_request_error
from .text import Text as t

_ID = r"[A-Za-z0-9]{22}"
_PLAYLIST_RE = re.compile(
    rf"^(?:(?:https?://)?open\.spotify\.com/(?:intl-[a-z-]+/)?(?:user/[^/]+/)?playlist/|spotify:(?:user:[^:]+:)?playlist:)?({_ID})(?:[?/#].*)?$"
)
_TRACK_FIELDS = (
    "next,items(track(type,name,album(name,artists),artists,"
    "track_number,duration_ms,id,external_ids(isrc)))"
)
PAGE_SIZE = 100


def playlist_id(reference: str) -> str | None:
    """The playlist id in a Spotify URL, URI or bare id; None if it is not one."""
    found = _PLAYLIST_RE.match(reference.strip())
    return found.group(1) if found else None


def get_playlist(session: spotipy.Spotify, reference: str, store) -> tuple[dict, list[dict]]:
    """(playlist, tracks), in playlist order. Podcast episodes are left out.

    The tracks are only loaded when the playlist changed since the last time:
    Spotify gives every version of a playlist its own snapshot id."""
    return asyncio.run(_get_playlist(session, playlist_id(reference), store))


async def _get_playlist(session, id_, store):
    async def call(function, *args, **kwargs):
        return await asyncio.to_thread(function, *args, **kwargs)

    playlist = await repeat_on_request_error(
        call, session.playlist, id_, fields="id,name,description,snapshot_id"
    )
    key = f"spotify:tracks:{id_}"
    saved = store.cached(key)
    if saved and playlist.get("snapshot_id") and saved["snapshot_id"] == playlist["snapshot_id"]:
        return playlist, saved["tracks"]
    print(t.busy(f"loading spotify playlist '{playlist['name']}'"))
    tracks, offset = [], 0
    while True:
        page = await repeat_on_request_error(
            call, session.playlist_items, id_,
            fields=_TRACK_FIELDS, limit=PAGE_SIZE, offset=offset, additional_types=("track",),
        )
        for item in page["items"]:
            track = item.get("track")
            if track and track.get("type", "track") == "track":
                tracks.append(track)
        if not page["next"]:
            store.cache(key, {"snapshot_id": playlist.get("snapshot_id"), "tracks": tracks})
            return playlist, tracks
        offset += PAGE_SIZE


MY_PLAYLISTS = "spotify:playlists:with-totals"


def _name_and_total(playlist) -> list:
    # the API is renaming "tracks" to "items"
    return [playlist["name"], (playlist.get("tracks") or playlist.get("items") or {}).get("total")]


def look_up(session: spotipy.Spotify, id_: str) -> list:
    """[name, number of tracks] of one playlist."""
    return _name_and_total(session.playlist(id_, fields="name,tracks(total),items(total)"))


def cached_my_playlists(store) -> dict | None:
    """What the last `load_my_playlists` returned, or None."""
    return store.cached(MY_PLAYLISTS)


def load_my_playlists(session: spotipy.Spotify, store) -> dict:
    """{id: [name, number of tracks]} of the user's Spotify library, own and followed
    playlists. The number is None if Spotify did not say."""
    playlists, offset = {}, 0
    while True:
        page = session.current_user_playlists(limit=50, offset=offset)
        playlists.update((p["id"], _name_and_total(p)) for p in page["items"] if p)
        if not page["next"]:
            store.cache(MY_PLAYLISTS, playlists)
            return playlists
        offset += 50
