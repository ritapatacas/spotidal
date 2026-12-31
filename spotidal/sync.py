"""Make a TIDAL playlist hold the same tracks, in the same order, as a source
playlist. Source tracks are dicts shaped like Spotify's track objects."""
import asyncio
from dataclasses import dataclass, field

import tidalapi

from .match import match_existing
from .search import search_tracks
from .text import Text as t
from .tidal import (
    add_multiple_tracks_to_playlist,
    common_prefix_length,
    get_all_playlist_tracks,
    get_all_playlists,
    trim_td_playlist,
)


@dataclass
class Result:
    name: str
    total: int = 0
    matched: int = 0
    added: int = 0
    removed: int = 0
    not_found: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    unsupported: int = 0  # local files: they have no id to look up
    written: bool = False


def _wanted_ids(tracks, matches):
    """TIDAL ids in source order, each one once."""
    return list(dict.fromkeys(matches[s["id"]] for s in tracks if s["id"] in matches))


def _cache_key(session):
    return f"tidal:playlists:with-totals:{session.user.id}"


def cached_playlists(session, store):
    """[[id, name, number of tracks]] of the user's TIDAL playlists as last listed, or None."""
    return store.cached(_cache_key(session))


def list_playlists(session, store):
    """The same, asking TIDAL."""
    listed = [
        [p.id, p.name, getattr(p, "num_tracks", None)]
        for p in asyncio.run(get_all_playlists(session.user))
    ]
    store.cache(_cache_key(session), listed)
    return listed


def _remember(session, store, playlist, total):
    listed = cached_playlists(session, store) or []
    entry = [playlist.id, playlist.name, total]
    if any(id_ == playlist.id for id_, *_ in listed):
        listed = [entry if id_ == playlist.id else [id_, *rest] for id_, *rest in listed]
    else:
        listed.append(entry)
    store.cache(_cache_key(session), listed)


def _open_named(session, listed, name):
    ids = [id_ for id_, listed_name, _ in listed if listed_name == name]
    if len(ids) > 1:
        raise RuntimeError(
            f"there are {len(ids)} TIDAL playlists called '{name}'; "
            "rename one, or choose another name with --name"
        )
    if not ids:
        return None
    try:
        playlist = session.playlist(ids[0])
    except tidalapi.exceptions.ObjectNotFound:
        return None
    return playlist if playlist.name == name else None


def find_playlist(session, store, name, *, sure=False):
    """The user's TIDAL playlist called `name`, or None. The list of playlists comes
    from the cache; `sure` lists them again before answering None, because the
    caller is about to create one."""
    listed = cached_playlists(session, store)
    if listed is None:
        return _open_named(session, list_playlists(session, store), name)
    playlist = _open_named(session, listed, name)
    # listed but gone or renamed: the cache is wrong, whatever the caller needs
    outdated = playlist is None and any(listed_name == name for _, listed_name, _ in listed)
    if playlist is None and (sure or outdated):
        playlist = _open_named(session, list_playlists(session, store), name)
    return playlist


def sync_playlist(
    session, store, name, description, tracks, *,
    dry_run=False, retry=False, confirm_removal=lambda removed: False,
) -> Result:
    """`confirm_removal` gets the TIDAL tracks that would disappear from the
    playlist, and decides whether it is rewritten."""
    usable = [track for track in tracks if track.get("id")]
    result = Result(name, total=len(tracks), unsupported=len(tracks) - len(usable))
    if not usable:
        print(t.warning(f"'{name}' has no tracks to sync"))
        return result

    playlist = find_playlist(session, store, name, sure=not dry_run)
    current = asyncio.run(get_all_playlist_tracks(playlist)) if playlist else []

    matches = match_existing(usable, current, store.known([s["id"] for s in usable]))
    unmatched = {s["id"]: s for s in usable if s["id"] not in matches}
    to_search = [
        s for s in unmatched.values() if retry or not store.recently_not_found(s["id"])
    ]
    found = asyncio.run(search_tracks(session, to_search, name))
    matches.update(found.matches)
    store.save_matches(matches)
    store.save_not_found(found.not_found)

    result.errors = [unmatched[id_] for id_ in found.errors]
    result.not_found = [
        s for id_, s in unmatched.items() if id_ not in matches and id_ not in found.errors
    ]
    result.matched = sum(s["id"] in matches for s in usable)
    if found.failed_as_a_whole:
        raise RuntimeError(
            f"{len(found.errors)} of {len(to_search)} TIDAL searches failed; "
            "the playlist was not changed, run it again later"
        )

    current_ids = [track.id for track in current]
    wanted = _wanted_ids(usable, matches)
    if not wanted:
        print(t.warning("none of the tracks were found; the TIDAL playlist was not changed"))
        return result
    removed = [track for track in current if track.id not in set(wanted)]
    result.added = len(set(wanted) - set(current_ids))
    result.removed = len(removed)

    if wanted == current_ids:
        print(t.log("the TIDAL playlist is already up to date"))
        return result
    if dry_run:
        print(t.log(
            f"dry run: would {'update' if playlist else 'create'} '{name}' "
            f"(+{result.added} / -{result.removed})"
        ))
        return result
    if removed and not confirm_removal(removed):
        print(t.warning("cancelled; the TIDAL playlist was not changed"))
        return result

    if playlist is None:
        playlist = session.user.create_playlist(name, description or "")
        _remember(session, store, playlist, 0)
    # Keep the part that is already right and rewrite only from the first
    # difference, so an interrupted run never leaves the playlist empty.
    keep = common_prefix_length(current_ids, wanted)
    if keep < len(current_ids):
        trim_td_playlist(playlist, keep)
    if wanted[keep:]:
        add_multiple_tracks_to_playlist(playlist, wanted[keep:])
    _remember(session, store, playlist, len(wanted))
    result.written = True
    return result
