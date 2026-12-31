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


def get_playlist(session: spotipy.Spotify, reference: str) -> tuple[dict, list[dict]]:
    """(playlist, tracks), in playlist order. Podcast episodes are left out."""
    return asyncio.run(_get_playlist(session, playlist_id(reference)))


async def _get_playlist(session, id_):
    async def call(function, *args, **kwargs):
        return await asyncio.to_thread(function, *args, **kwargs)

    playlist = await repeat_on_request_error(
        call, session.playlist, id_, fields="id,name,description"
    )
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
            return playlist, tracks
        offset += PAGE_SIZE


def get_my_playlists(session: spotipy.Spotify) -> list[dict]:
    """The playlists in the user's Spotify library, their own and followed ones."""
    playlists, offset = [], 0
    while True:
        page = session.current_user_playlists(limit=50, offset=offset)
        playlists += [playlist for playlist in page["items"] if playlist]
        if not page["next"]:
            return playlists
        offset += 50
