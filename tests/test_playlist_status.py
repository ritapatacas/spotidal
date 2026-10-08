import importlib.util
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "playlist_status", Path(__file__).resolve().parent.parent / "scripts" / "playlist_status.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)


def row(**kw):
    base = dict(members=100, with_tidal=100, not_on_tidal=0, unsearched=0, on_disk=100,
                expected_on_tidal=100, has_spotify_id=1)
    base.update(kw)
    return base


class TestIssues(unittest.TestCase):

    def test_a_complete_playlist_has_none(self):
        self.assertEqual(script.issues(row(), 100, True), [])

    def test_each_problem_is_reported(self):
        text = "; ".join(script.issues(row(unsearched=3, not_on_tidal=2, on_disk=90), 50, True))
        for part in ("3 not searched", "2 not on TIDAL", "10 to download", "incomplete on TIDAL (50/100)"):
            self.assertIn(part, text)

    def test_missing_from_the_account(self):
        self.assertIn("not on this TIDAL account", "; ".join(script.issues(row(), None, True)))

    def test_95_percent_on_tidal_is_close_enough(self):
        self.assertEqual(script.issues(row(), 95, True), [])

    def test_selected_without_a_spotify_id(self):
        self.assertIn("selected but has no spotify id", script.issues(row(has_spotify_id=0), 100, True))
        self.assertEqual(script.issues(row(has_spotify_id=0), 100, False), [])


if __name__ == "__main__":
    unittest.main()
