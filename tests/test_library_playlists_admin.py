import sqlite3
import tempfile
import unittest

from spotidal.model.helpers.sync.playlists_handler import _tracks_with_added_at
from spotidal.model.library import MusicLibrary


class LibraryCase(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.library = MusicLibrary(self._tmp.name)

    def playlist(self, name, spotify_id=None):
        return self.library.upsert_playlist(name, spotify_playlist_id=spotify_id, total_tracks=0)

    def track(self, title, isrc=None):
        return self.library.upsert_track_from_spotify(title, "artist", "album", isrc, f"sp_{title}")

    def names(self):
        return sorted(r[0] for r in sqlite3.connect(self.library.database_path).execute("SELECT name FROM playlists"))

    def one(self, sql, *params):
        return sqlite3.connect(self.library.database_path).execute(sql, params).fetchone()[0]


class TestRename(LibraryCase):

    def test_two_playlists_can_swap_names(self):
        self.playlist("Shazam", "old"); self.playlist("My Shazam Tracks", "new")
        self.library.rename_playlists({"Shazam": "old Shazam", "My Shazam Tracks": "Shazam"})
        self.assertEqual(self.names(), ["Shazam", "old Shazam"])
        self.assertEqual(self.one("SELECT spotify_playlist_id FROM playlists WHERE name='Shazam'"), "new")
        self.assertEqual(self.one("SELECT spotify_playlist_id FROM playlists WHERE name='old Shazam'"), "old")

    def test_a_straight_rename_keeps_membership(self):
        pid = self.playlist("2603", "x")
        self.library.add_playlist_tracks(pid, [self.track("a")])
        self.library.rename_playlists({"2603": "2026"})
        self.assertEqual(len(self.library.playlist_member_rows("2026")), 1)

    def test_a_name_taken_by_another_playlist_changes_nothing(self):
        self.playlist("a"); self.playlist("b")
        with self.assertRaises(ValueError):
            self.library.rename_playlists({"a": "b"})
        self.assertEqual(self.names(), ["a", "b"])

    def test_an_unknown_playlist_changes_nothing(self):
        self.playlist("a")
        with self.assertRaises(ValueError):
            self.library.rename_playlists({"a": "x", "ghost": "y"})
        self.assertEqual(self.names(), ["a"])


class TestUpsertAfterRename(LibraryCase):

    def test_upsert_returns_the_stored_id_of_a_renamed_playlist(self):
        original = self.playlist("2603", "sp")
        self.library.rename_playlists({"2603": "2026"})
        self.assertEqual(self.playlist("2026", "sp"), original)

    def test_a_swap_does_not_make_one_playlist_write_into_the_other(self):
        old = self.playlist("Shazam", "old")
        new = self.playlist("My Shazam Tracks", "new")
        self.library.rename_playlists({"Shazam": "old Shazam", "My Shazam Tracks": "Shazam"})
        # the sync of the (renamed) playlist called "Shazam" must reach the row that has the new id
        self.assertEqual(self.playlist("Shazam", "new"), new)
        self.assertEqual(self.playlist("old Shazam", "old"), old)
        t = self.track("a")
        self.library.replace_playlist_tracks(self.playlist("Shazam", "new"), [t])
        self.assertEqual(len(self.library.playlist_member_rows("Shazam")), 1)
        self.assertEqual(len(self.library.playlist_member_rows("old Shazam")), 0)

    def test_a_new_playlist_still_gets_a_stable_id(self):
        self.assertEqual(self.playlist("fresh"), self.playlist("fresh"))


class TestDelete(LibraryCase):

    def test_membership_goes_but_tracks_stay(self):
        pid = self.playlist("fused")
        tid = self.track("a")
        self.library.add_playlist_tracks(pid, [tid])
        self.assertEqual(self.library.delete_playlist("fused"), 1)
        self.assertEqual(self.names(), [])
        self.assertEqual(self.one("SELECT COUNT(*) FROM tracks WHERE track_id=?", tid), 1)
        self.assertEqual(self.one("SELECT COUNT(*) FROM playlist_tracks"), 0)

    def test_deleting_an_unknown_playlist_is_harmless(self):
        self.assertIsNone(self.library.delete_playlist("ghost"))


class TestAddedAt(LibraryCase):

    def test_the_earliest_date_wins_for_the_track_and_the_playlist(self):
        pid = self.playlist("p")
        tid = self.track("a")
        self.library.replace_playlist_tracks(pid, [tid], added_at={tid: "2020-05-01T00:00:00Z"})
        # a later sync sees "now" (after a merge): the original must survive
        self.library.replace_playlist_tracks(pid, [tid], added_at={tid: "2026-10-08T20:00:00Z"})
        self.assertEqual(self.one("SELECT first_added_at FROM tracks WHERE track_id=?", tid), "2020-05-01T00:00:00Z")
        self.assertEqual(self.one("SELECT added_at FROM playlist_tracks WHERE track_id=?", tid), "2020-05-01T00:00:00Z")

    def test_an_older_date_found_later_replaces_a_newer_one(self):
        pid = self.playlist("p")
        tid = self.track("a")
        self.library.replace_playlist_tracks(pid, [tid], added_at={tid: "2026-10-08T00:00:00Z"})
        self.library.note_added_at(tid, "2016-12-04T00:10:51Z", playlist_id=pid)
        self.assertEqual(self.one("SELECT first_added_at FROM tracks WHERE track_id=?", tid), "2016-12-04T00:10:51Z")

    def test_a_track_keeps_its_earliest_date_across_playlists(self):
        a, b = self.playlist("a"), self.playlist("b")
        tid = self.track("x")
        self.library.replace_playlist_tracks(a, [tid], added_at={tid: "2019-01-01T00:00:00Z"})
        self.library.replace_playlist_tracks(b, [tid], added_at={tid: "2024-01-01T00:00:00Z"})
        self.assertEqual(self.one("SELECT first_added_at FROM tracks WHERE track_id=?", tid), "2019-01-01T00:00:00Z")
        self.assertEqual(self.one("SELECT added_at FROM playlist_tracks WHERE playlist_id=?", b), "2024-01-01T00:00:00Z")

    def test_members_added_by_name_keep_existing_ones_and_dates(self):
        pid = self.playlist("dest")
        old, new = self.track("old"), self.track("new")
        self.library.replace_playlist_tracks(pid, [old], added_at={old: "2021-01-01T00:00:00Z"})
        self.library.add_members_by_name("dest", [(old, "2026-01-01T00:00:00Z"), (new, "2018-01-01T00:00:00Z")])
        self.assertEqual(sorted(r[0] for r in self.library.playlist_member_rows("dest")), sorted([old, new]))
        self.assertEqual(self.one("SELECT added_at FROM playlist_tracks WHERE track_id=?", old), "2021-01-01T00:00:00Z")
        self.assertEqual(self.one("SELECT added_at FROM playlist_tracks WHERE track_id=?", new), "2018-01-01T00:00:00Z")

    def test_migration_adds_the_columns_to_an_older_database(self):
        again = MusicLibrary(self._tmp.name)   # second open must not fail
        cols = {r[1] for r in sqlite3.connect(again.database_path).execute("PRAGMA table_info(playlist_tracks)")}
        self.assertIn("added_at", cols)


class TestFetchedTracksCarryTheDate(unittest.TestCase):

    def test_added_at_is_copied_onto_the_track(self):
        items = [{"added_at": "2020-01-01T00:00:00Z", "track": {"id": "1"}}, {"added_at": "x", "track": None},
                 {"track": {"id": "2"}}]
        tracks = _tracks_with_added_at(items)
        self.assertEqual([t["id"] for t in tracks], ["1", "2"])
        self.assertEqual(tracks[0]["added_at"], "2020-01-01T00:00:00Z")
        self.assertNotIn("added_at", tracks[1])


if __name__ == "__main__":
    unittest.main()
