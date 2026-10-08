from contextlib import contextmanager

from .helpers.utils import list_handler
from .helpers.synchronizer import sync_playlists_wrapper
from .helpers.sync.playlists_handler import get_td_playlists_wrapper
from .helpers.type.file import Files
from .helpers.sync.search import pick_td_playlist_for_sp_playlist

class Sync:
    def __init__(self, sessions, library_getter=None):
        self.sessions = sessions
        self.sp_credentials = Files.CREDENTIALS.load()["spotify"]
        # lazy: the library may be (re)opened after this object is built
        self._library_getter = library_getter
        self._td_playlists_batch = None
        self._td_playlists_loaded = False

    @contextmanager
    def batch(self):
        """List the user's TIDAL playlists once for every sync inside the
        block, instead of once per playlist. Re-entrant: an inner batch joins
        the outer one."""
        if self._td_playlists_batch is not None:
            yield
            return
        self._td_playlists_batch = {}
        self._td_playlists_loaded = False
        try:
            yield
        finally:
            self._td_playlists_batch = None

    def invalidate_playlists(self):
        """Drop the cached listing (playlist objects go stale after a failed sync)."""
        self._td_playlists_loaded = False

    def _td_playlists(self):
        if self._td_playlists_batch is None:
            return get_td_playlists_wrapper(self.sessions["td"])
        if not self._td_playlists_loaded:
            self._td_playlists_batch = dict(get_td_playlists_wrapper(self.sessions["td"]))
            self._td_playlists_loaded = True
        return self._td_playlists_batch

    def _sync_playlist(self, sp_id):
        sp_playlist = self.sessions["sp"].playlist(sp_id)
        td_playlists = self._td_playlists()
        td_playlist = pick_td_playlist_for_sp_playlist(
            sp_playlist, td_playlists
        )
        library = self._library_getter() if self._library_getter else None
        sync_playlists_wrapper(
            self.sessions["sp"], self.sessions["td"], [td_playlist], self.sp_credentials,
            library=library,
        )
        if td_playlist[1] is None and self._td_playlists_batch is not None:
            # the sync just created this playlist on tidal; relist next time
            self._td_playlists_loaded = False
        return td_playlist

    def by_sp_id(self, sp_id):
        if isinstance(sp_id, str):
            return self._sync_playlist(sp_id)
        return list_handler(sp_id, self._sync_playlist)

    def saved_selection(self):
        selection = Files.SELECTION.load()

        for playlist in selection:
            self._sync_playlist(playlist["sp_id"])
