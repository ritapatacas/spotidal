import unittest
from types import SimpleNamespace
from unittest.mock import patch

from spotidal.model.helpers.cache import track_match_cache
from spotidal.model.helpers.sync import cache as sync_cache


def sp(sid):
    return {"id": sid, "name": sid, "artists": []}


def td(tid):
    return SimpleNamespace(id=tid, available=True)


class TestKnownIds(unittest.TestCase):

    def setUp(self):
        track_match_cache.data.clear()
        self.addCleanup(track_match_cache.data.clear)

    def run_helper(self, sp_tracks, td_tracks, known, populate):
        with patch.object(sync_cache, "populate_track_match_cache", populate):
            sync_cache.populate_track_match_cache_with_known_ids(sp_tracks, td_tracks, known)

    def test_known_id_already_on_tidal_is_not_compared(self):
        seen = {}
        def fake(sp_tracks, td_tracks):
            seen["sp"] = [s["id"] for s in sp_tracks]
            seen["td"] = [t.id for t in td_tracks]
        self.run_helper([sp("a"), sp("b")], [td(1), td(2)], {"a": "1"}, fake)
        self.assertEqual(track_match_cache.get("a"), 1)
        self.assertEqual(seen, {"sp": ["b"], "td": [2]})

    def test_tidal_choice_wins_over_library(self):
        # library says a -> 9, but the playlist holds another version (2) that
        # the regular matching links to a: the playlist must not be rewritten
        def fake(sp_tracks, td_tracks):
            track_match_cache.insert(("a", 2))
        self.run_helper([sp("a")], [td(2)], {"a": "9"}, fake)
        self.assertEqual(track_match_cache.get("a"), 2)

    def test_library_fills_the_gaps(self):
        self.run_helper([sp("a")], [], {"a": "9"}, lambda s, t: None)
        self.assertEqual(track_match_cache.get("a"), 9)

    def test_bad_ids_are_ignored(self):
        self.run_helper([sp("a")], [], {"a": "not-a-number"}, lambda s, t: None)
        self.assertIsNone(track_match_cache.get("a"))


if __name__ == "__main__":
    unittest.main()
