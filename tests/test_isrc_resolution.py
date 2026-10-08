import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path

from spotidal.model.helpers.sync.cache import extend_known_with_isrc
from spotidal.model.library import MusicLibrary

_spec = importlib.util.spec_from_file_location(
    "fill_ids", Path(__file__).resolve().parent.parent / "scripts" / "fill_tidal_ids_from_playlists.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)


class TestExtendKnown(unittest.TestCase):

    def test_only_tracks_without_an_id_are_answered_and_counted(self):
        tracks = [{"id": "a", "external_ids": {"isrc": "I1"}}, {"id": "b", "external_ids": {"isrc": "I2"}},
                  {"id": "c", "external_ids": {"isrc": "NONE"}}, {"id": "d"}, {"id": None}]
        known, added = extend_known_with_isrc(tracks, {"a": "10"}, {"I1": "99", "I2": "20"})
        self.assertEqual(known, {"a": "10", "b": "20"})      # "a" keeps the id it already had
        self.assertEqual(added, 1)

    def test_the_input_is_not_modified(self):
        known = {}
        extend_known_with_isrc([{"id": "a", "external_ids": {"isrc": "I"}}], known, {"I": "1"})
        self.assertEqual(known, {})


class LibraryCase(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.library = MusicLibrary(self._tmp.name)

    def track(self, title, isrc, tidal_id=None):
        track_id = self.library.upsert_track_from_spotify(title, "a", "al", isrc, f"sp_{title}")
        if tidal_id:
            self.library.set_tidal_id(track_id, tidal_id)
        return track_id

    def duplicate_row(self, title, isrc, tidal_id):
        """A second db row for the same recording (what importing a file creates), unlike
        upsert_track_from_spotify, which reuses the row of an ISRC it already knows."""
        track_id = f"dup-{title}"
        with sqlite3.connect(self.library.database_path) as connection:
            connection.execute(
                "INSERT INTO tracks(track_id,title,artist,album,isrc,tidal_id,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,'n','n')", (track_id, title, "a", "al", isrc, str(tidal_id)))
        return track_id

    def add_file(self, track_id):
        with sqlite3.connect(self.library.database_path) as connection:
            connection.execute("INSERT OR IGNORE INTO locations(location_id,name,root_path,type,created_at,updated_at) "
                               "VALUES('l','l','/x','main','n','n')")
            connection.execute("INSERT INTO files(track_id,location_id,format,path,filename,created_at,updated_at) "
                               "VALUES(?,'l','flac',?,?,'n','n')", (track_id, f"{track_id}.flac", f"{track_id}.flac"))


class TestIdsByIsrc(LibraryCase):

    def test_an_unambiguous_isrc_is_answered(self):
        self.track("one", "I1", 101)
        self.assertEqual(self.library.tidal_ids_by_isrc(["I1", "ZZZ", None]), {"I1": "101"})

    def test_two_rows_with_the_same_id_are_still_unambiguous(self):
        self.track("one", "I1", 101); self.duplicate_row("one again", "I1", 101)
        self.assertEqual(self.library.tidal_ids_by_isrc(["I1"]), {"I1": "101"})

    def test_two_different_ids_are_skipped_unless_exactly_one_has_a_file(self):
        album = self.track("album", "I1", 101); self.duplicate_row("compilation", "I1", 202)
        self.assertEqual(self.library.tidal_ids_by_isrc(["I1"]), {})
        self.add_file(album)
        self.assertEqual(self.library.tidal_ids_by_isrc(["I1"]), {"I1": "101"})

    def test_two_ids_with_files_stay_ambiguous(self):
        a = self.track("a", "I1", 101); b = self.duplicate_row("b", "I1", 202)
        self.add_file(a); self.add_file(b)
        self.assertEqual(self.library.tidal_ids_by_isrc(["I1"]), {})

    def test_a_large_lookup_is_chunked(self):
        self.track("one", "I1", 101)
        self.assertEqual(self.library.tidal_ids_by_isrc([f"X{n}" for n in range(1200)] + ["I1"]), {"I1": "101"})


class TestFillByIsrc(LibraryCase):

    def test_fills_only_empty_ids_and_clears_not_found(self):
        empty = self.track("empty", "I1")
        self.library.mark_tidal_not_found(["sp_empty"])
        taken = self.track("taken", "I2", 555)
        filled = self.library.fill_tidal_ids_by_isrc({"I1": 7, "I2": 8})
        self.assertEqual(filled, 1)
        with sqlite3.connect(self.library.database_path) as connection:
            row = connection.execute("SELECT tidal_id, tidal_not_found_at FROM tracks WHERE track_id=?", (empty,)).fetchone()
            kept = connection.execute("SELECT tidal_id FROM tracks WHERE track_id=?", (taken,)).fetchone()[0]
        self.assertEqual(row, ("7", None))
        self.assertEqual(kept, "555")


class TestHarvest(unittest.TestCase):

    def test_ambiguous_and_unavailable_tracks_are_not_used(self):
        resolved, conflicts = script.isrc_to_tidal([
            ("I1", 1, True), ("I1", 1, True),          # same id twice: fine
            ("I2", 2, True), ("I2", 3, True),          # two versions: skipped
            ("I3", 4, False),                          # not available
            (None, 5, True),
        ])
        self.assertEqual(resolved, {"I1": "1"})
        self.assertEqual(conflicts, ["I2"])


if __name__ == "__main__":
    unittest.main()
