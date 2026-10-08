import asyncio
import unittest
from unittest.mock import patch

from spotidal.model.helpers.cache import track_match_cache
from spotidal.model.helpers.sync import search


class Found:
    def __init__(self, track_id):
        self.id = track_id
        self.name = "found"
        self.artist = None


def sp_track(n):
    return {"id": f"sp{n}", "name": f"song {n}", "artists": [{"name": "A"}],
            "album": {"name": "al"}, "track_number": 1}


class FakeFiles:
    class NOT_FOUND:
        @staticmethod
        def save(*args, **kwargs):
            pass


class TestOneTrackFailingDoesNotLoseTheBatch(unittest.TestCase):

    def setUp(self):
        track_match_cache.data.clear()
        search.SEARCH_ERROR_IDS.clear()
        self.addCleanup(track_match_cache.data.clear)
        self.addCleanup(search.SEARCH_ERROR_IDS.clear)
        self.addCleanup(search._NOT_FOUND_TRACKS.clear)

    def run_search(self, tracks, failing):
        async def fake_td_search(track, *args):
            if track["id"] in failing:
                raise RuntimeError("500 Server Error")
            return Found(int(track["id"][2:]) + 1000)

        async def no_retry(function, *args, **kwargs):
            return await function(*args, **kwargs)

        with patch.object(search, "td_search", fake_td_search), \
             patch.object(search._req, "repeat_on_request_error", no_retry), \
             patch.object(search._cache, "get_new_sp_tracks", lambda sp_tracks: list(sp_tracks)), \
             patch.object(search, "Files", FakeFiles):
            asyncio.run(search.search_new_tracks_on_td(
                None, tracks, "playlist", {"max_concurrency": 5, "rate_limit": 10000}))

    def test_the_other_results_survive_and_the_failed_one_is_remembered_as_an_error(self):
        tracks = [sp_track(i) for i in range(1, 21)]
        self.run_search(tracks, failing={"sp7"})
        self.assertEqual(track_match_cache.get("sp1"), 1001)
        self.assertEqual(track_match_cache.get("sp20"), 1020)
        self.assertIsNone(track_match_cache.get("sp7"))
        self.assertEqual(search.SEARCH_ERROR_IDS, {"sp7"})
        self.assertEqual(search._NOT_FOUND_TRACKS, [])       # an error is not a "not found"

    def test_a_systemic_failure_still_fails_the_playlist_but_keeps_what_worked(self):
        tracks = [sp_track(i) for i in range(1, 21)]
        failing = {f"sp{i}" for i in range(1, 11)}            # half of the batch
        with self.assertRaises(RuntimeError):
            self.run_search(tracks, failing)
        self.assertEqual(track_match_cache.get("sp15"), 1015)  # still cached for the retry

    def test_a_few_errors_in_a_big_batch_do_not_fail_the_playlist(self):
        tracks = [sp_track(i) for i in range(1, 41)]
        self.run_search(tracks, failing={"sp3", "sp4"})        # 2 of 40
        self.assertEqual(search.SEARCH_ERROR_IDS, {"sp3", "sp4"})

    def test_each_call_starts_with_a_clean_error_set(self):
        search.SEARCH_ERROR_IDS.add("stale")
        self.run_search([sp_track(1)], failing=set())
        self.assertEqual(search.SEARCH_ERROR_IDS, set())


if __name__ == "__main__":
    unittest.main()
