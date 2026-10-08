import unittest
from types import SimpleNamespace

from spotidal.model.helpers import tidalapi as td_helpers


class FakeResponseError(Exception):
    def __init__(self, status):
        self.response = SimpleNamespace(status_code=status)


class FakePlaylist:
    """Mimics tidal lagging behind: after the last delete, num_tracks still
    reports leftover tracks and the next delete answers 400."""

    def __init__(self, real_items, stale_leftover):
        self.id = "p"
        self.name = "fake"
        self._etag = "e"
        self.real_items = real_items
        self.num_tracks = real_items
        self.stale_leftover = stale_leftover
        self.deletes = 0

    def _reparse(self):
        pass

    def tracks(self, limit=None, offset=0):
        return [object()] * min(self.real_items, limit or self.real_items)


class TestClearTdPlaylist(unittest.TestCase):

    def run_clear(self, playlist, remove):
        original = td_helpers._remove_indices_from_playlist
        td_helpers._remove_indices_from_playlist = remove
        self.addCleanup(setattr, td_helpers, "_remove_indices_from_playlist", original)
        td_helpers.clear_td_playlist(playlist, chunk_size=20)

    def test_400_on_already_empty_playlist_is_not_an_error(self):
        playlist = FakePlaylist(real_items=40, stale_leftover=5)

        def remove(pl, indices):
            if pl.real_items == 0:
                raise FakeResponseError(400)
            pl.real_items -= len(indices)
            # metadata lags: keep reporting leftovers once the real list is empty
            pl.num_tracks = pl.real_items or pl.stale_leftover

        self.run_clear(playlist, remove)
        self.assertEqual(playlist.real_items, 0)

    def test_400_on_non_empty_playlist_still_raises(self):
        playlist = FakePlaylist(real_items=40, stale_leftover=0)

        def remove(pl, indices):
            raise FakeResponseError(400)

        with self.assertRaises(FakeResponseError):
            self.run_clear(playlist, remove)


class ListPlaylist:
    """A playlist that really holds ids, so deletes by index have real effect."""

    def __init__(self, ids):
        self.id = "p"
        self.name = "fake"
        self._etag = "e"
        self.ids = list(ids)
        self.deleted_indices = []

    @property
    def num_tracks(self):
        return len(self.ids)

    def _reparse(self):
        pass

    def tracks(self, limit=None, offset=0):
        return self.ids[offset:offset + (limit or len(self.ids))]


class TestTrimTdPlaylist(unittest.TestCase):

    def trim(self, playlist, keep):
        def remove(pl, indices):
            indices = list(indices)
            pl.deleted_indices.extend(indices)
            for index in sorted(indices, reverse=True):
                del pl.ids[index]

        original = td_helpers._remove_indices_from_playlist
        td_helpers._remove_indices_from_playlist = remove
        self.addCleanup(setattr, td_helpers, "_remove_indices_from_playlist", original)
        td_helpers.trim_td_playlist(playlist, keep=keep, chunk_size=20)

    def test_keeps_the_prefix_and_never_touches_it(self):
        playlist = ListPlaylist(range(100))
        self.trim(playlist, keep=37)
        self.assertEqual(playlist.ids, list(range(37)))
        self.assertTrue(all(index >= 37 for index in playlist.deleted_indices))

    def test_keep_zero_clears(self):
        playlist = ListPlaylist(range(45))
        self.trim(playlist, keep=0)
        self.assertEqual(playlist.ids, [])

    def test_nothing_to_trim_is_a_noop(self):
        playlist = ListPlaylist(range(10))
        self.trim(playlist, keep=10)
        self.assertEqual(playlist.ids, list(range(10)))
        self.assertEqual(playlist.deleted_indices, [])

    def test_stale_400_beyond_the_kept_prefix_is_not_an_error(self):
        playlist = ListPlaylist(range(30))
        calls = {"n": 0}

        def remove(pl, indices):
            calls["n"] += 1
            if calls["n"] == 1:
                del pl.ids[10:]          # delete lands...
                raise FakeResponseError(400)  # ...but the answer is an error
            raise AssertionError("must not retry once nothing is left beyond keep")

        original = td_helpers._remove_indices_from_playlist
        td_helpers._remove_indices_from_playlist = remove
        self.addCleanup(setattr, td_helpers, "_remove_indices_from_playlist", original)
        td_helpers.trim_td_playlist(playlist, keep=10)
        self.assertEqual(playlist.ids, list(range(10)))


class TestCommonPrefixLength(unittest.TestCase):

    def test_cases(self):
        f = td_helpers.common_prefix_length
        self.assertEqual(f([1, 2, 3], [1, 2, 3, 4]), 3)
        self.assertEqual(f([1, 2, 3], [1, 9, 3]), 1)
        self.assertEqual(f([1, 2, 3], [9, 1, 2, 3]), 0)
        self.assertEqual(f([], [1, 2]), 0)
        self.assertEqual(f([1, 2, 3], []), 0)
        self.assertEqual(f([1, 2, 3], [1, 2]), 2)


if __name__ == "__main__":
    unittest.main()
