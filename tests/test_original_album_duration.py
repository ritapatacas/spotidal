import unittest
from types import SimpleNamespace

from spotidal.model.helpers.sync.search import (
    original_album_duration_diff,
    original_album_duration_matches,
)


def choice(sp_ms=None, spotify_seconds=None, original_seconds=None):
    return {
        "sp_track": {"duration_ms": sp_ms} if sp_ms is not None else {},
        "spotify_track": SimpleNamespace(duration=spotify_seconds),
        "original_track": SimpleNamespace(duration=original_seconds),
    }


class TestOriginalAlbumDuration(unittest.TestCase):

    def test_same_length_matches(self):
        self.assertTrue(original_album_duration_matches(choice(sp_ms=215000, original_seconds=216)))

    def test_within_three_seconds_matches(self):
        self.assertTrue(original_album_duration_matches(choice(sp_ms=215000, original_seconds=218)))

    def test_longer_version_does_not_match(self):
        self.assertFalse(original_album_duration_matches(choice(sp_ms=215000, original_seconds=240)))

    def test_falls_back_to_the_tidal_spotify_version(self):
        c = choice(spotify_seconds=200, original_seconds=201)
        self.assertEqual(original_album_duration_diff(c), 1)
        self.assertTrue(original_album_duration_matches(c))

    def test_unknown_duration_never_matches(self):
        self.assertIsNone(original_album_duration_diff(choice(sp_ms=215000, original_seconds=None)))
        self.assertFalse(original_album_duration_matches(choice(original_seconds=200)))


if __name__ == "__main__":
    unittest.main()
