import importlib.util
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "where_lost", Path(__file__).resolve().parent.parent / "scripts" / "where_are_lost_tracks.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)


class TestGroup(unittest.TestCase):

    def test_tracks_are_attributed_to_every_playlist_that_holds_them(self):
        found, nowhere = script.group_by_playlist(
            {"1", "2", "3"}, {"A": ["1", "9", "1"], "B": ["1", "2"], "C": ["8"]})
        self.assertEqual(found, {"A": ["1"], "B": ["1", "2"]})
        self.assertEqual(nowhere, {"3"})


if __name__ == "__main__":
    unittest.main()
