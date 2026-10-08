import importlib.util
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "reorg", Path(__file__).resolve().parent.parent / "scripts" / "reorganize_db_playlists.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)


class TestRenames(unittest.TestCase):

    def test_names_are_taken_from_spotify_by_id_including_swaps(self):
        db = [("Shazam", "old-id"), ("My Shazam Tracks", "new-id"), ("2603", "a"), ("same", "s"), ("nolink", None)]
        live = {"old-id": "old Shazam", "new-id": "Shazam", "a": "2026", "s": "same"}
        self.assertEqual(script.plan_renames(db, live),
                         {"Shazam": "old Shazam", "My Shazam Tracks": "Shazam", "2603": "2026"})

    def test_trailing_spaces_alone_are_not_a_rename(self):
        self.assertEqual(script.plan_renames([("random ", "r")], {"r": "random"}), {})

    def test_a_playlist_gone_from_spotify_is_left_alone(self):
        self.assertEqual(script.plan_renames([("trashy", "t")], {}), {})


class TestFused(unittest.TestCase):

    def test_only_tracks_the_destination_has_on_spotify_are_moved(self):
        k = script.check.track_key
        members = {"08 chills ": [("t1", "I1", "a", "x", "2020-01-01T00:00:00Z"), ("t2", None, "b", "y", None),
                                  ("t3", "I3", "c", "z", None)]}
        keys = {"chilled chill": {k("I1", "a", "x"), k(None, "b", "y")}}
        plan = script.plan_fused({"08 chills ": "chilled chill"}, members, keys)
        info = plan["08 chills "]
        self.assertEqual(info["move"], [("t1", "2020-01-01T00:00:00Z"), ("t2", None)])
        self.assertEqual(info["left"], 1)

    def test_a_playlist_with_no_destination_moves_nothing(self):
        plan = script.plan_fused({"level up": None}, {"level up": []}, {})
        self.assertEqual(plan["level up"], {"destination": None, "move": [], "left": 0})


class TestSelection(unittest.TestCase):

    def test_renames_and_removals_keep_order_without_duplicates(self):
        selection = ["Shazam", "My Shazam Tracks", "2603", "trashy", "random "]
        result = script.update_selection(selection, {"My Shazam Tracks": "Shazam", "2603": "2026"}, {"trashy"})
        self.assertEqual(result, ["Shazam", "2026", "random "])


class TestUnselect(unittest.TestCase):

    def test_the_swap_leaves_only_the_new_shazam_in_the_selection(self):
        selection = ["Shazam", "My Shazam Tracks", "wip"]
        result = script.update_selection(
            selection, {"Shazam": "old Shazam", "My Shazam Tracks": "Shazam"}, set(), {"old Shazam"})
        self.assertEqual(result, ["Shazam", "wip"])


if __name__ == "__main__":
    unittest.main()
