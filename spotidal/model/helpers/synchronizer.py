import asyncio
from typing import List
import spotipy
import tidalapi
from tqdm import tqdm

from .cache import track_match_cache
from .tidalapi import (
    add_multiple_tracks_to_playlist,
    common_prefix_length,
    get_all_favorites,
    get_all_playlist_tracks,
    trim_td_playlist,
)

from ...view.text import Text as t

from .sync.match import match as _match
from .sync.search import SEARCH_ERROR_IDS, search_new_tracks_on_td
from .sync.cache import (
    populate_track_match_cache,
    populate_track_match_cache_with_known_ids,
    extend_known_with_isrc,
    get_tracks_for_new_td_playlist
)
from .sync.request_utils import repeat_on_request_error
from .sync.playlists_handler import get_tracks_from_sp_playlist


async def sync_playlist(
    sp_session: spotipy.Spotify,
    td_session: tidalapi.Session,
    sp_playlist,
    td_playlist: tidalapi.Playlist | None,
    config: dict,
    library=None,
):
    sp_tracks = await get_tracks_from_sp_playlist(
        sp_session, sp_playlist
    )
    if len(sp_tracks) == 0:
        return
    if td_playlist:
        old_td_tracks = await get_all_playlist_tracks(td_playlist)
    else:
        print(t.error(f"no playlist '{sp_playlist['name']}' found on tidal"))
        print(t.busy('creating new tidal playlist'))
        td_playlist = td_session.user.create_playlist(
            sp_playlist["name"], sp_playlist["description"]
        )
        old_td_tracks = []

    # extract the new tracks we haven't already seen; the library's known
    # tidal ids skip the (quadratic) match, but never override what is on tidal
    known = (
        library.tidal_ids_by_spotify_id([sp_track["id"] for sp_track in sp_tracks])
        if library is not None else {}
    )
    if library is not None:
        # the same recording, resolved on TIDAL for another row of the db: no search needed
        unresolved_isrcs = [
            (sp_track.get("external_ids") or {}).get("isrc")
            for sp_track in sp_tracks if sp_track["id"] and sp_track["id"] not in known
        ]
        known, by_isrc = extend_known_with_isrc(
            sp_tracks, known, library.tidal_ids_by_isrc(unresolved_isrcs)
        )
        if by_isrc:
            print(t.log(f"{by_isrc} track(s) resolved by ISRC from the library, not searched"))
    populate_track_match_cache_with_known_ids(sp_tracks, old_td_tracks, known)
    await search_new_tracks_on_td(
        td_session, sp_tracks, sp_playlist["name"], config
    )
    new_td_track_ids = get_tracks_for_new_td_playlist(sp_tracks)

    if library is not None:
        library.fill_tidal_ids_by_spotify_id({
            sp_track["id"]: track_match_cache.get(sp_track["id"])
            for sp_track in sp_tracks
            if sp_track["id"] and track_match_cache.get(sp_track["id"]) is not None
        })
        # searched (now or within the retry window) and still unresolved
        library.mark_tidal_not_found([
            sp_track["id"] for sp_track in sp_tracks
            if sp_track["id"] and track_match_cache.get(sp_track["id"]) is None
            and sp_track["id"] not in SEARCH_ERROR_IDS   # an error is not a "not on tidal"
        ])

    # update the tidal playlist if there are changes
    old_td_track_ids = [t.id for t in old_td_tracks]
    if new_td_track_ids == old_td_track_ids:
        print(t.log("no changes to write to tidal playlist"))
    elif new_td_track_ids[: len(old_td_track_ids)] == old_td_track_ids:
        add_multiple_tracks_to_playlist(
            td_playlist, new_td_track_ids[len(old_td_track_ids) :]
        )
    else:
        # something changed before the end (a track inserted, moved or removed):
        # keep the part of the playlist that is already right and only rewrite
        # from the first difference, so the playlist is never emptied
        keep = common_prefix_length(old_td_track_ids, new_td_track_ids)
        print(t.log(
            f"rewriting tidal playlist from position {keep + 1}: "
            f"removing {len(old_td_track_ids) - keep}, adding {len(new_td_track_ids) - keep} "
            f"(keeping the first {keep})"
        ))
        trim_td_playlist(td_playlist, keep)
        add_multiple_tracks_to_playlist(td_playlist, new_td_track_ids[keep:])

async def sync_favorites(
    sp_session: spotipy.Spotify, td_session: tidalapi.Session, config: dict
):
    async def get_tracks_from_spotify_favorites() -> List[dict]:
        _get_fav_tracks = lambda offset: sp_session.current_user_saved_tracks(
            offset=offset
        )
        tracks = await repeat_on_request_error(
            _playlists._fetch_all_from_sp_in_chunks, _get_fav_tracks
        )
        tracks.reverse()
        return tracks

    def get_new_td_favorites() -> List[int]:
        existing_fav_ids = set([track.id for track in old_td_tracks])
        new_ids = []
        for t in sp_tracks:
            match_id = track_match_cache.get(t["id"])
            if match_id and not match_id in existing_fav_ids:
                new_ids.append(match_id)
        return new_ids

    print(t.busy("loading favorite tracks from spotify"))
    sp_tracks = await get_tracks_from_spotify_favorites()
    print(t.busy("loading existing favorite tracks from tidal"))
    old_td_tracks = await get_all_favorites(
        td_session.user.favorites, order="DATE"
    )
    _match.populate_track_match_cache(sp_tracks, old_td_tracks)
    await search_new_tracks_on_td(
        td_session, sp_tracks, "Favorites", config
    )
    new_tidal_favorite_ids = get_new_td_favorites()
    if new_tidal_favorite_ids:
        for tidal_id in tqdm(
            new_tidal_favorite_ids, desc="> adding new tracks to tidal favorites"
        ):
            td_session.user.favorites.add_track(tidal_id)
    else:
        print(t.error("> no new tracks to add to tidal favorites"))

def sync_playlists_wrapper(
    sp_session: spotipy.Spotify,
    td_session: tidalapi.Session,
    playlists,
    config: dict,
    library=None,
):
    for sp_playlist, td_playlist in playlists:
        # sync the spotify playlist to tidal
        asyncio.run(
            sync_playlist(
                sp_session, td_session, sp_playlist, td_playlist, config,
                library=library,
            )
        )

def sync_favorites_wrapper(
    sp_session: spotipy.Spotify, td_session: tidalapi.Session, config
):
    asyncio.run(
        main=sync_favorites(
            sp_session=sp_session, td_session=td_session, config=config
        )
    )
