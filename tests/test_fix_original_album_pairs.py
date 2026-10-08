import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from spotidal.model.library import MusicLibrary

_spec = importlib.util.spec_from_file_location(
    "fix_pairs", Path(__file__).resolve().parent.parent / "scripts" / "fix_original_album_pairs.py"
)
fix = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fix)


def track(track_id, name, artist, album, duration=200):
    return SimpleNamespace(
        id=track_id, name=name, artist=SimpleNamespace(name=artist),
        album=SimpleNamespace(name=album), duration=duration,
    )


PLAYLIST = [
    track(1, "My Name Is", "Eminem", "The Slim Shady LP"),
    track(2, "Other", "Someone", "Whatever"),
    track(3, "My Name Is", "Eminem", "Curtain Call: The Hits"),
    track(4, "Stayin' Alive", "Bee Gees", "Greatest"),
    track(5, "Stayin' Alive", "Bee Gees", "Staying Alive (Original Motion Picture Soundtrack)"),
    track(6, "Superstition", "Stevie Wonder", "The Definitive Collection"),
    track(7, "Latch", "Disclosure", "Settle (Deluxe Version)"),
    track(8, "Latch", "Disclosure", "Settle (Special Edition)"),
]


class TestPlan(unittest.TestCase):

    def test_compilation_is_dropped_when_the_original_stays(self):
        plan, warnings = fix.plan_removals(PLAYLIST)
        dropped = {item["song"]: [t.id for _, t in item["drop"]] for item in plan}
        self.assertEqual(dropped["my name is / eminem"], [3])
        self.assertEqual(dropped["stayin' alive / bee gees"], [4])

    def test_exact_match_does_not_hit_other_albums(self):
        plan, _ = fix.plan_removals(PLAYLIST)
        song = next(i for i in plan if i["song"].startswith("stayin'"))
        self.assertNotIn(5, [t.id for _, t in song["drop"]])

    def test_a_song_with_only_the_compilation_is_left_alone(self):
        plan, warnings = fix.plan_removals(PLAYLIST)
        self.assertNotIn("superstition / stevie wonder", [i["song"] for i in plan])
        self.assertTrue(any("superstition" in w for w in warnings))

    def test_songs_outside_the_table_are_never_touched(self):
        plan, _ = fix.plan_removals(PLAYLIST)
        self.assertNotIn("latch / disclosure", [i["song"] for i in plan])


class TestDuration(unittest.TestCase):

    def songs(self, original_seconds, compilation_seconds):
        return [
            track(1, "Superstition", "Stevie Wonder", "Talking Book", original_seconds),
            track(2, "Superstition", "Stevie Wonder", "The Definitive Collection", compilation_seconds),
        ]

    def test_same_length_is_dropped(self):
        plan, _ = fix.plan_removals(self.songs(245, 246))
        self.assertEqual([t.id for _, t in plan[0]["drop"]], [2])

    def test_different_length_is_kept_and_warned_about(self):
        plan, warnings = fix.plan_removals(self.songs(260, 200))
        self.assertEqual(plan, [])
        self.assertTrue(any("same length" in w for w in warnings))

    def test_unknown_length_never_matches(self):
        plan, _ = fix.plan_removals(self.songs(None, 200))
        self.assertEqual(plan, [])

    def test_tolerance_boundary(self):
        self.assertEqual(len(fix.plan_removals(self.songs(200, 203))[0]), 1)
        self.assertEqual(fix.plan_removals(self.songs(200, 204))[0], [])

    def test_only_the_matching_compilation_is_dropped(self):
        songs = [
            track(1, "Sweet Disposition", "The Temper Trap", "Conditions", 232),
            track(2, "Sweet Disposition", "The Temper Trap", "Conditions Remixed", 233),
            track(3, "Sweet Disposition", "The Temper Trap", "(500) Days of Summer (Music from the Motion Picture)", 300),
        ]
        plan, warnings = fix.plan_removals(songs)
        self.assertEqual([t.id for _, t in plan[0]["drop"]], [2])
        self.assertTrue(any("500) days" in w for w in warnings))


class FakePlaylist:
    def __init__(self, ids):
        self.ids = list(ids)

    def _reparse(self):
        pass


class TestRemove(unittest.TestCase):

    def test_removes_only_the_requested_ids_even_across_chunks(self):
        playlist = FakePlaylist(range(200))
        drop = {5, 50, 51, 120, 199}

        def fetch(pl):
            return [SimpleNamespace(id=i) for i in pl.ids]

        def remove(pl, indices):
            for index in sorted(indices, reverse=True):
                del pl.ids[index]

        fix.remove_track_ids(playlist, drop, fetch, remove)
        self.assertEqual(playlist.ids, [i for i in range(200) if i not in drop])

    def test_more_than_one_chunk(self):
        playlist = FakePlaylist(range(100))
        drop = set(range(0, 100, 3))  # 34 ids -> two chunks of <= 20

        def fetch(pl):
            return [SimpleNamespace(id=i) for i in pl.ids]

        def remove(pl, indices):
            for index in sorted(indices, reverse=True):
                del pl.ids[index]

        fix.remove_track_ids(playlist, drop, fetch, remove)
        self.assertEqual(playlist.ids, [i for i in range(100) if i not in drop])

    def test_stops_if_a_delete_removes_something_unexpected(self):
        playlist = FakePlaylist(range(10))

        def fetch(pl):
            return [SimpleNamespace(id=i) for i in pl.ids]

        def remove(pl, indices):
            del pl.ids[0]  # wrong track

        with self.assertRaises(RuntimeError):
            fix.remove_track_ids(playlist, {5}, fetch, remove)


class TestRepoint(unittest.TestCase):

    def test_repoints_tracks_without_a_file_and_spares_downloaded_ones(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = MusicLibrary(tmp)
            free = library.upsert_track_from_spotify("My Name Is", "Eminem", "al", "I1", "sp1")
            library.set_tidal_id(free, 3)
            held = library.upsert_track_from_spotify("My Name Is", "Eminem", "al", "I2", "sp2")
            library.set_tidal_id(held, 3)
            with sqlite3.connect(library.database_path) as connection:
                connection.execute(
                    "INSERT INTO locations(location_id,name,root_path,type,created_at,updated_at) "
                    "VALUES('l','l','/x','main','now','now')"
                )
                connection.execute(
                    "INSERT INTO files(track_id,location_id,format,path,filename,created_at,updated_at) "
                    "VALUES(?,'l','flac','a.flac','a.flac','now','now')",
                    (held,),
                )
            plan, _ = fix.plan_removals(PLAYLIST)
            changed = fix.repoint_library(library.database_path, [i for i in plan if i["song"].startswith("my name")])
            ids = {
                row[0]: row[1] for row in sqlite3.connect(library.database_path).execute(
                    "SELECT spotify_id, tidal_id FROM tracks"
                )
            }
            self.assertEqual(ids["sp1"], "1")
            self.assertEqual(ids["sp2"], "3")
            self.assertEqual(changed, 1)


if __name__ == "__main__":
    unittest.main()
