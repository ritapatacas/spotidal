import importlib.util
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "import_added_at", Path(__file__).resolve().parent.parent / "scripts" / "import_added_at.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

ROWS = [("t1", "spA", "ISRC1", "Song One", "Artist A"), ("t2", None, "ISRC2", "Song Two", "Artist B"),
        ("t3", None, None, "Água de Beber", "Tom Jobim, X")]


class TestMatch(unittest.TestCase):

    def setUp(self):
        self.index = script.build_index(ROWS)

    def test_by_spotify_id_first(self):
        self.assertEqual(script.match({"id": "spA", "name": "zzz"}, self.index), ["t1"])

    def test_then_by_isrc(self):
        self.assertEqual(script.match({"id": "other", "external_ids": {"isrc": "ISRC2"}}, self.index), ["t2"])

    def test_then_by_title_and_first_artist_ignoring_case_and_accents(self):
        track = {"id": "x", "name": "agua de beber", "artists": [{"name": "Tom Jobim"}]}
        self.assertEqual(script.match(track, self.index), ["t3"])

    def test_no_match(self):
        self.assertEqual(script.match({"id": "x", "name": "nothing", "artists": [{"name": "nobody"}]}, self.index), [])


class TestMergeRecord(unittest.TestCase):

    def test_inserted_rows_are_read_and_skipped_ones_are_not(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "merge.csv"
            path.write_text(
                "source,target,uri,name,artists,original_added_at,original_added_by,inserted_at_position\n"
                "old Shazam,Shazam,spotify:track:AAA,One,X,2016-12-04T00:10:51Z,me,0\n"
                "old Shazam,Shazam,spotify:track:BBB,Two,Y,2017-01-01T00:00:00Z,me,skipped: already in the target\n",
                encoding="utf-8")
            self.assertEqual(script.read_merge_record(path), [("Shazam", "AAA", "2016-12-04T00:10:51Z", "One", "X")])


if __name__ == "__main__":
    unittest.main()
