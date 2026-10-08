import importlib.util
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "compare_pl", Path(__file__).resolve().parent.parent / "scripts" / "compare_playlists.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)


class TestCompare(unittest.TestCase):

    def test_split_into_only_a_shared_only_b(self):
        a = {"1": ("one", "x"), "2": ("two", "y"), "3": ("three", "z")}
        b = {"2": ("two", "y"), "4": ("four", "w")}
        only_a, shared, only_b = script.compare(a, b)
        self.assertEqual([t for t, _ in only_a], ["one", "three"])
        self.assertEqual([t for t, _ in shared], ["two"])
        self.assertEqual([t for t, _ in only_b], ["four"])


if __name__ == "__main__":
    unittest.main()
