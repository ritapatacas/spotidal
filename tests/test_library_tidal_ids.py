import tempfile
import unittest

from spotidal.model.library import MusicLibrary


class TestTidalIdsBySpotifyId(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.library = MusicLibrary(self._tmp.name)
        self.a = self.library.upsert_track_from_spotify("A", "x", "al", "ISRC_A", "sp_a")
        self.b = self.library.upsert_track_from_spotify("B", "y", "al", "ISRC_B", "sp_b")

    def test_unresolved_tracks_are_absent(self):
        self.assertEqual(self.library.tidal_ids_by_spotify_id(["sp_a", "sp_b"]), {})

    def test_fill_then_lookup(self):
        self.library.fill_tidal_ids_by_spotify_id({"sp_a": 111})
        self.assertEqual(
            self.library.tidal_ids_by_spotify_id(["sp_a", "sp_b", None]),
            {"sp_a": "111"},
        )

    def test_fill_never_overwrites(self):
        self.library.fill_tidal_ids_by_spotify_id({"sp_a": 111})
        self.library.fill_tidal_ids_by_spotify_id({"sp_a": 222})
        self.assertEqual(self.library.tidal_ids_by_spotify_id(["sp_a"]), {"sp_a": "111"})

    def test_spotify_id_links_existing_row_without_overwriting(self):
        self.library.set_tidal_id(self.a, 77)
        row = self.library.upsert_track_from_spotify("C", "z", "al", "ISRC_C", None)
        self.library.set_tidal_id(row, 88)
        self.library.set_spotify_id_if_missing(row, "sp_c")
        self.library.set_spotify_id_if_missing(row, "sp_other")
        self.library.set_spotify_id_if_missing(row, None)
        self.assertEqual(
            self.library.tidal_ids_by_spotify_id(["sp_c", "sp_other"]), {"sp_c": "88"}
        )

    def test_large_lookup_is_chunked(self):
        ids = [f"sp_{n}" for n in range(1200)] + ["sp_a"]
        self.library.fill_tidal_ids_by_spotify_id({"sp_a": 5})
        self.assertEqual(self.library.tidal_ids_by_spotify_id(ids), {"sp_a": "5"})


if __name__ == "__main__":
    unittest.main()
