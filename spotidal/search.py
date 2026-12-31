import asyncio
import time
from dataclasses import dataclass, field

import tidalapi

from . import match as _match
from . import progress
from .request_utils import repeat_on_request_error
from .text import Text as t

MAX_CONCURRENCY = 10
RATE_LIMIT = 10  # searches per second
# if more than this share of a batch errors, something systemic is wrong (session, outage)
MAX_ERROR_SHARE = 0.25
MIN_ERRORS_TO_FAIL = 5


@dataclass
class SearchResult:
    matches: dict = field(default_factory=dict)  # source id -> tidal id
    not_found: list = field(default_factory=list)
    errors: list = field(default_factory=list)  # not "not found": try again next run

    @property
    def failed_as_a_whole(self):
        total = len(self.matches) + len(self.not_found) + len(self.errors)
        return len(self.errors) >= MIN_ERRORS_TO_FAIL and len(self.errors) > MAX_ERROR_SHARE * total


class RateLimiter:
    """Spaces calls so no more than `rate` start per second."""

    def __init__(self, rate):
        self._interval = 1 / rate
        self._next = 0.0

    async def acquire(self):
        now = time.monotonic()
        start = max(now, self._next)
        self._next = start + self._interval
        await asyncio.sleep(start - now)


def _search_in_album(session, track, match_fn):
    album = track.get("album") or {}
    if not album.get("name") or not album.get("artists"):
        return None
    query = f"{_match.simple(album['name'])} {_match.simple(album['artists'][0]['name'])}"
    position = track.get("track_number") or 0
    for candidate in session.search(query, models=[tidalapi.album.Album])["albums"]:
        if not 0 < position <= candidate.num_tracks:
            continue
        if not _match.test_album_similarity(album, candidate):
            continue
        album_tracks = candidate.tracks()
        if position <= len(album_tracks) and match_fn(album_tracks[position - 1], track):
            return album_tracks[position - 1]
    return None


def _search_standalone(session, track, match_fn):
    query = f"{_match.simple(track['name'])} {_match.simple(track['artists'][0]['name'])}"
    for candidate in session.search(query, models=[tidalapi.media.Track])["tracks"]:
        if match_fn(candidate, track):
            return candidate
    return None


async def td_search(track, limiter, session) -> tidalapi.Track | None:
    """Strict match (ISRC, or duration+name+artist) in the track's own album, then
    on its own; then both again with a looser match, which recovers tracks that
    only differ in how titles and artists are written."""
    if not track.get("artists"):
        return None
    for match_fn in (_match.match, _match.loose_match):
        for search in (_search_in_album, _search_standalone):
            await limiter.acquire()
            found = await asyncio.to_thread(search, session, track, match_fn)
            if found:
                return found
    return None


def describe(track) -> str:
    return f"{track['name']} — {', '.join(a['name'] for a in track.get('artists') or [])}"


async def search_tracks(session, tracks, playlist_name) -> SearchResult:
    result = SearchResult()
    if not tracks:
        return result
    limiter = RateLimiter(RATE_LIMIT)
    concurrency = asyncio.Semaphore(MAX_CONCURRENCY)

    async def search_one(track):
        async with concurrency:
            try:
                found = await repeat_on_request_error(td_search, track, limiter, session)
            except Exception as error:
                # one track giving up (a TIDAL 500 on its album, say) must not
                # throw away the results of every other track in the batch
                progress.write(t.warning(
                    f"search failed, will try again next run: {describe(track)} ({type(error).__name__})"
                ))
                result.errors.append(track["id"])
                return
        if found:
            result.matches[track["id"]] = found.id
        else:
            result.not_found.append(track["id"])

    async def search_and_count(track, bar):
        await search_one(track)
        bar.update(1)

    with progress.bar(f"searching tidal for '{playlist_name}'", len(tracks)) as bar:
        await asyncio.gather(*[search_and_count(track, bar) for track in tracks])
    return result
