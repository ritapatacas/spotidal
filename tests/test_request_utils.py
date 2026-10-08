import asyncio
import unittest
from unittest.mock import patch

import spotipy

from spotidal.model.helpers.sync import request_utils


def spotify_error(status):
    return spotipy.exceptions.SpotifyException(status, -1, "boom")


class TestRepeatOnRequestError(unittest.TestCase):

    def run_async(self, function):
        with patch.object(request_utils.asyncio, "sleep", self.fake_sleep):
            return asyncio.run(request_utils.repeat_on_request_error(function))

    async def fake_sleep(self, seconds):
        self.slept.append(seconds)

    def setUp(self):
        self.slept = []

    def test_a_404_is_raised_at_once_without_waiting(self):
        calls = []

        async def gone():
            calls.append(1)
            raise spotify_error(404)

        with self.assertRaises(spotipy.exceptions.SpotifyException):
            self.run_async(gone)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.slept, [])

    def test_a_transient_error_is_retried_and_can_recover(self):
        calls = []

        async def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise spotify_error(500)
            return "ok"

        self.assertEqual(self.run_async(flaky), "ok")
        self.assertEqual(len(calls), 3)

    def test_running_out_of_retries_raises_instead_of_ending_the_program(self):
        async def always():
            raise spotify_error(500)

        with self.assertRaises(spotipy.exceptions.SpotifyException):  # not SystemExit
            self.run_async(always)
        self.assertEqual(len(self.slept), 5)

    def test_a_server_error_gives_up_within_two_minutes_but_a_rate_limit_waits_longer(self):
        async def server():
            raise spotify_error(500)

        async def limited():
            raise spotify_error(429)

        with self.assertRaises(spotipy.exceptions.SpotifyException):
            self.run_async(server)
        self.assertEqual(self.slept, [1, 5, 15, 30, 60])
        self.slept.clear()
        with self.assertRaises(spotipy.exceptions.SpotifyException):
            self.run_async(limited)
        self.assertEqual(self.slept, [1, 10, 60, 300, 600])

    def test_permanence(self):
        self.assertTrue(request_utils.is_permanent_error(spotify_error(404)))
        self.assertTrue(request_utils.is_permanent_error(spotify_error(403)))
        self.assertFalse(request_utils.is_permanent_error(spotify_error(429)))
        self.assertFalse(request_utils.is_permanent_error(ValueError("x")))


if __name__ == "__main__":
    unittest.main()
