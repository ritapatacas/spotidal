import importlib.util
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "merge_sp", Path(__file__).resolve().parent.parent / "scripts" / "merge_spotify_playlists.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)


def row(position, added_at, track_id, name=None, isrc="", local=False):
    # distinct titles: without an ISRC, the same title + artist counts as the same song
    return {"position": position, "added_at": added_at, "track_id": track_id, "uri": f"spotify:track:{track_id}",
            "name": f"song {track_id}" if name is None else name, "artists": "A", "isrc": isrc,
            "is_local": local, "added_by": "me"}


class TestPlan(unittest.TestCase):

    def test_source_is_added_oldest_first_at_the_start_when_all_older(self):
        source = [row(1, "2020-05-01", "b"), row(2, "2016-01-01", "a"), row(3, "2023-01-01", "c")]
        target = [row(1, "2024-08-18", "z")]
        plan = script.plan_merge(source, target)
        self.assertEqual([r["track_id"] for r in plan["to_add"]], ["a", "b", "c"])
        self.assertEqual(plan["position"], "start")

    def test_a_source_track_newer_than_the_target_start_forces_the_end(self):
        plan = script.plan_merge([row(1, "2025-01-01", "a")], [row(1, "2024-08-18", "z")])
        self.assertEqual(plan["position"], "end")
        self.assertEqual(len(plan["late"]), 1)

    def test_tracks_already_in_the_target_are_skipped_even_with_another_id(self):
        source = [row(1, "2016-01-01", "a", isrc="ISRC1"), row(2, "2016-01-02", "b", isrc="ISRC2")]
        target = [row(1, "2024-08-18", "other-id", isrc="ISRC1")]
        plan = script.plan_merge(source, target)
        self.assertEqual([r["track_id"] for r in plan["to_add"]], ["b"])
        self.assertEqual([r["track_id"] for r in plan["duplicates"]], ["a"])

    def test_repeated_source_entries_are_added_once(self):
        source = [row(1, "2016-01-01", "a", isrc="I"), row(2, "2017-01-01", "a2", isrc="I")]
        plan = script.plan_merge(source, [row(1, "2024-01-01", "z")])
        self.assertEqual(len(plan["to_add"]), 1)
        self.assertEqual(plan["to_add"][0]["added_at"], "2016-01-01")   # the earliest one

    def test_local_files_and_removed_tracks_are_not_inserted(self):
        source = [row(1, "2016-01-01", "", name=""), row(2, "2016-01-02", "l", local=True), row(3, "2016-01-03", "ok")]
        plan = script.plan_merge(source, [row(1, "2024-01-01", "z")])
        self.assertEqual([r["track_id"] for r in plan["to_add"]], ["ok"])
        self.assertEqual(len(plan["unusable"]), 2)


class FakeSpotify:
    def __init__(self):
        self.calls = []

    def playlist_add_items(self, playlist_id, uris, position=None):
        self.calls.append((playlist_id, list(uris), position))


class TestApply(unittest.TestCase):

    def test_250_tracks_go_in_chunks_of_100_at_consecutive_positions_from_the_start(self):
        rows = [row(i, f"2016-01-{i % 28 + 1:02d}T{i // 28:02d}:00:00Z", f"t{i}", name=f"n{i}") for i in range(1, 251)]
        plan = script.plan_merge(rows, [row(1, "2024-01-01", "z")])
        sp = FakeSpotify()
        placed = script.apply_plan(sp, "target", plan)
        self.assertEqual([(len(c), pos) for _, c, pos in sp.calls], [(100, 0), (100, 100), (50, 200)])
        self.assertEqual(sorted(placed.values()), list(range(250)))
        # the order inserted is the chronological one
        inserted = [uri for _, chunk, _ in sp.calls for uri in chunk]
        self.assertEqual(inserted, [r["uri"] for r in plan["to_add"]])

    def test_the_end_position_sends_no_position(self):
        plan = script.plan_merge([row(1, "2025-01-01", "a")], [row(1, "2024-01-01", "z")])
        sp = FakeSpotify()
        script.apply_plan(sp, "target", plan)
        self.assertEqual(sp.calls[0][2], None)


if __name__ == "__main__":
    unittest.main()
