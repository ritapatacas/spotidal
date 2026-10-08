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


class TestMissingCountsDuplicateRows(unittest.TestCase):

    def test_a_file_on_a_duplicate_row_with_the_same_tidal_id_is_not_missing(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            library = MusicLibrary(tmp)
            member = library.upsert_track_from_spotify("Song", "x", "al", "I1", "sp1")
            library.set_tidal_id(member, 42)
            twin = library.upsert_track_from_spotify("Song", "x", "al", "I2", None)
            library.set_tidal_id(twin, 42)
            other = library.upsert_track_from_spotify("Other", "y", "al", "I3", "sp3")
            library.set_tidal_id(other, 43)
            playlist_id = library.upsert_playlist("pl", spotify_playlist_id="s", total_tracks=2)
            library.add_playlist_tracks(playlist_id, [member, other])
            with sqlite3.connect(library.database_path) as connection:
                connection.execute(
                    "INSERT INTO locations(location_id,name,root_path,type,created_at,updated_at) "
                    "VALUES('l','l','/x','main','now','now')")
                connection.execute(
                    "INSERT INTO files(track_id,location_id,format,path,filename,created_at,updated_at) "
                    "VALUES(?,'l','flac','a.flac','a.flac','now','now')", (twin,))
            titles = [row[2] for row in library.missing_downloads_for_playlists(["pl"])]
            self.assertEqual(titles, ["Other"])


class TestTidalStatus(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.library = MusicLibrary(self._tmp.name)
        ids = [
            self.library.upsert_track_from_spotify(title, "x", "al", f"ISRC_{title}", f"sp_{title}")
            for title in ("found", "gone", "new")
        ]
        playlist_id = self.library.upsert_playlist("pl", spotify_playlist_id="sp_pl", total_tracks=3)
        self.library.add_playlist_tracks(playlist_id, ids)

    def status(self):
        rows = self.library.missing_downloads_for_playlists(["pl"])
        return {row[2]: row[8] for row in rows}

    def test_everything_starts_unsearched(self):
        self.assertEqual(
            self.status(), {"found": "unsearched", "gone": "unsearched", "new": "unsearched"}
        )

    def test_found_not_found_and_unsearched_are_told_apart(self):
        self.library.fill_tidal_ids_by_spotify_id({"sp_found": 1})
        self.library.mark_tidal_not_found(["sp_gone", "sp_found"])
        self.assertEqual(
            self.status(), {"found": "found", "gone": "not_found", "new": "unsearched"}
        )

    def test_not_found_is_never_recorded_for_a_track_that_has_a_tidal_id(self):
        self.library.fill_tidal_ids_by_spotify_id({"sp_found": 1})
        self.library.mark_tidal_not_found(["sp_found"])
        self.assertEqual(self.status()["found"], "found")

    def test_finding_it_later_wins_over_an_earlier_miss(self):
        self.library.mark_tidal_not_found(["sp_gone"])
        self.library.fill_tidal_ids_by_spotify_id({"sp_gone": 7})
        self.assertEqual(self.status()["gone"], "found")

    def test_a_deliberate_choice_overwrites_the_tidal_id(self):
        self.library.fill_tidal_ids_by_spotify_id({"sp_found": 1})
        self.library.set_tidal_id_by_spotify_id("sp_found", 99)
        self.assertEqual(self.library.tidal_ids_by_spotify_id(["sp_found"]), {"sp_found": "99"})
        self.library.set_tidal_id_by_spotify_id(None, 5)  # no-op, must not raise

    def test_expected_counts_are_distinct_tidal_ids_per_playlist(self):
        self.library.fill_tidal_ids_by_spotify_id({"sp_found": 1, "sp_gone": 1})  # same id twice
        self.assertEqual(self.library.expected_tidal_counts(["pl"]), {"pl": 1})
        self.library.fill_tidal_ids_by_spotify_id({"sp_new": 2})
        self.assertEqual(self.library.expected_tidal_counts(["pl", "other"]), {"pl": 2})

    def test_migration_is_idempotent(self):
        MusicLibrary(self._tmp.name)  # second open must not fail on the column
        self.assertEqual(self.status()["gone"], "unsearched")


if __name__ == "__main__":
    unittest.main()
