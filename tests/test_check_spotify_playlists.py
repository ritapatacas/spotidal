import importlib.util
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "check_sp", Path(__file__).resolve().parent.parent / "scripts" / "check_spotify_playlists.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)


class TestKeys(unittest.TestCase):

    def test_isrc_wins_over_text(self):
        self.assertEqual(script.track_key("GB123", "Song", "A"), script.track_key("GB123", "Other", "B"))

    def test_text_fallback_ignores_case_accents_and_extra_artists(self):
        self.assertEqual(script.track_key(None, "Água de Beber", "Tom Jobim, Vinicius"),
                         script.track_key(None, "agua de beber", "tom jobim"))


class TestOverlaps(unittest.TestCase):

    def test_a_merged_playlist_is_found_in_the_one_that_absorbed_it(self):
        wanted = {"a", "b", "c", "d"}
        found = script.overlaps(wanted, {"big": {"a", "b", "c", "x", "y"}, "other": {"a"}, "none": {"z"}})
        self.assertEqual([name for _, _, name in found], ["big"])
        self.assertEqual(found[0][:2], (0.75, 3))

    def test_nothing_to_compare(self):
        self.assertEqual(script.overlaps(set(), {"x": {"a"}}), [])


if __name__ == "__main__":
    unittest.main()
