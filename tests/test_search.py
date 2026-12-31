import asyncio
import unittest
from unittest.mock import patch

from spotidal import search


class Found:
    def __init__(self, track_id):
        self.id = track_id


def track(n):
    return {"id": f"sp{n}", "name": f"song {n}", "artists": [{"name": "A"}]}


class TestOneTrackFailingDoesNotLoseTheBatch(unittest.TestCase):

    def run_search(self, count, failing=(), missing=()):
        async def fake_td_search(item, *args):
            if item["id"] in failing:
                raise RuntimeError("500 Server Error")
            return None if item["id"] in missing else Found(int(item["id"][2:]) + 1000)

        with patch.object(search, "td_search", fake_td_search):
            return asyncio.run(search.search_tracks(
                None, [track(i) for i in range(1, count + 1)], "playlist"))

    def test_an_error_is_not_a_not_found(self):
        result = self.run_search(20, failing={"sp7"}, missing={"sp8"})
        self.assertEqual(result.matches["sp1"], 1001)
        self.assertEqual(result.matches["sp20"], 1020)
        self.assertEqual(result.errors, ["sp7"])
        self.assertEqual(result.not_found, ["sp8"])
        self.assertFalse(result.failed_as_a_whole)

    def test_many_errors_are_a_systemic_failure_but_keep_what_worked(self):
        result = self.run_search(20, failing={f"sp{i}" for i in range(1, 11)})
        self.assertTrue(result.failed_as_a_whole)
        self.assertEqual(result.matches["sp15"], 1015)


class TestRateLimiter(unittest.TestCase):
    def test_calls_are_spaced(self):
        waits = []

        async def fake_sleep(seconds):
            waits.append(seconds)

        async def run():
            limiter = search.RateLimiter(10)
            for _ in range(3):
                await limiter.acquire()

        with patch.object(search.asyncio, "sleep", fake_sleep), \
             patch.object(search.time, "monotonic", lambda: 100.0):
            asyncio.run(run())
        self.assertEqual([round(w, 3) for w in waits], [0, 0.1, 0.2])


if __name__ == "__main__":
    unittest.main()
