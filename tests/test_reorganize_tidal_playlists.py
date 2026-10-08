import importlib.util
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "reorg_tidal", Path(__file__).resolve().parent.parent / "scripts" / "reorganize_tidal_playlists.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)


class TestOverlap(unittest.TestCase):

    def test_counts_distinct_ids(self):
        self.assertEqual(script.overlap(["1", "2", "2", "3"], ["3", "4"]), (1, 2, 1))


class TestSwap(unittest.TestCase):

    def test_both_present_gives_two_ordered_steps(self):
        steps, problems = script.plan_swap(["Shazam", "My Shazam Tracks", "x"])
        self.assertEqual(problems, [])
        self.assertEqual(steps, ["rename 'Shazam' -> 'old Shazam'", "rename 'My Shazam Tracks' -> 'Shazam'"])

    def test_a_missing_playlist_blocks_it(self):
        steps, problems = script.plan_swap(["Shazam"])
        self.assertEqual(steps, [])
        self.assertTrue(any("My Shazam Tracks" in p for p in problems))

    def test_an_existing_old_shazam_would_clash(self):
        steps, problems = script.plan_swap(["Shazam", "My Shazam Tracks", "old Shazam"])
        self.assertEqual(steps, [])
        self.assertTrue(any("clash" in p for p in problems))


if __name__ == "__main__":
    unittest.main()
