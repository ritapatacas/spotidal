import unittest
from types import SimpleNamespace
from unittest.mock import patch

from spotidal.model.helpers import tidalapi as td_helpers


class FakePlaylist:
    def __init__(self):
        self.reparsed = 0

    def _reparse(self):
        self.reparsed += 1

    def tracks(self, limit=None, offset=0):
        # what tidal really does: one page only
        return [SimpleNamespace(id=i) for i in range(100)]


class TestSwapTrack(unittest.TestCase):

    def swap(self, old_position, total=1264):
        playlist = FakePlaylist()
        removed, added = [], []

        async def all_tracks(pl, show_log=True, show_progress=True):
            return [SimpleNamespace(id=1000 + i) for i in range(total)]

        with patch.object(td_helpers, "get_all_playlist_tracks", all_tracks), \
             patch.object(td_helpers, "_remove_indices_from_playlist",
                          lambda pl, indices: removed.extend(indices)), \
             patch.object(td_helpers, "add_multiple_tracks_to_playlist",
                          lambda pl, ids: added.extend(ids)):
            td_helpers.swap_track_in_playlist(playlist, 1000 + old_position, 7)
        return playlist, removed, added

    def test_old_version_deep_in_a_long_playlist_is_removed(self):
        _, removed, added = self.swap(old_position=1100)
        self.assertEqual(removed, [1100])
        self.assertEqual(added, [7])

    def test_old_version_near_the_start_is_removed(self):
        _, removed, added = self.swap(old_position=3)
        self.assertEqual(removed, [3])
        self.assertEqual(added, [7])

    def test_etag_is_refreshed_before_deleting(self):
        playlist, _, _ = self.swap(old_position=10)
        self.assertGreaterEqual(playlist.reparsed, 1)

    def test_track_not_in_the_playlist_only_adds(self):
        _, removed, added = self.swap(old_position=0, total=0)
        self.assertEqual(removed, [])
        self.assertEqual(added, [7])


if __name__ == "__main__":
    unittest.main()
