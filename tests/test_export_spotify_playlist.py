import importlib.util
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "export_sp", Path(__file__).resolve().parent.parent / "scripts" / "export_spotify_playlist.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

ITEM = {
    "added_at": "2023-05-04T10:20:30Z", "added_by": {"id": "me"},
    "track": {"id": "t1", "uri": "spotify:track:t1", "name": "Song", "duration_ms": 1000,
              "artists": [{"name": "A"}, {"name": "B"}], "album": {"name": "Alb", "release_date": "2019-01-01"},
              "external_ids": {"isrc": "X1"}, "explicit": False, "popularity": 42,
              "disc_number": 1, "track_number": 3, "available_markets": ["PT", "ES"]},
}


class TestFlatten(unittest.TestCase):

    def test_the_original_added_on_date_and_metadata_survive(self):
        row = script.flatten("Shazam", 7, ITEM)
        self.assertEqual(row["added_at"], "2023-05-04T10:20:30Z")
        self.assertEqual(row["added_by"], "me")
        self.assertEqual((row["name"], row["artists"], row["album"]), ("Song", "A, B", "Alb"))
        self.assertEqual((row["isrc"], row["album_release_date"], row["popularity"]), ("X1", "2019-01-01", 42))
        self.assertEqual((row["position"], row["available_markets"]), (7, 2))

    def test_an_entry_whose_track_is_gone_keeps_its_date(self):
        row = script.flatten("Shazam", 1, {"added_at": "2020-01-01T00:00:00Z", "track": None})
        self.assertEqual(row["added_at"], "2020-01-01T00:00:00Z")
        self.assertEqual(row["track_id"], "")

    def test_every_csv_column_is_produced(self):
        self.assertEqual(set(script.flatten("p", 1, ITEM)), set(script.FIELDS))


class TestSummary(unittest.TestCase):

    def test_range_and_years(self):
        rows = [{"added_at": "2021-03-01T00:00:00Z"}, {"added_at": "2019-01-01T00:00:00Z"},
                {"added_at": "2021-12-31T00:00:00Z"}, {"added_at": ""}]
        first, last, years = script.summarize(rows)
        self.assertEqual((first, last), ("2019-01-01T00:00:00Z", "2021-12-31T00:00:00Z"))
        self.assertEqual(years, {"2019": 1, "2021": 2})


if __name__ == "__main__":
    unittest.main()
