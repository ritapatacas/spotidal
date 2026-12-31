import unittest
from types import SimpleNamespace
from unittest.mock import patch

import tidalapi

from spotidal import sync
from spotidal.store import Store


def source(n, **extra):
    return {"id": f"sp{n}", "name": f"song {n}", "artists": [{"name": "A"}],
            "duration_ms": 200_000, "external_ids": {"isrc": f"ISRC{n}"}, **extra}


def tidal(n):
    return SimpleNamespace(
        id=n, name=f"song {n}", isrc=f"ISRC{n}", version=None, duration=200, available=True,
        artist=SimpleNamespace(name="A"), artists=[SimpleNamespace(name="A")])


class FakePlaylist:
    def __init__(self, name, ids=()):
        self.id = f"id-{id(self)}"
        self.name, self.items = name, [tidal(i) for i in ids]

    @property
    def ids(self):
        return [track.id for track in self.items]


class FakeAccount:
    """TIDAL, with every song from 1 to 99 in its catalogue."""

    def __init__(self, *playlists):
        self.playlists = list(playlists)
        self.id = "me"
        self.listings = 0
        self.searched = []
        self.failing = set()
        self.user = self

    def playlist(self, id_):
        for playlist in self.playlists:
            if playlist.id == id_:
                return playlist
        raise tidalapi.exceptions.ObjectNotFound("gone")

    def create_playlist(self, name, description):
        self.playlists.append(FakePlaylist(name))
        return self.playlists[-1]


class TestSyncPlaylist(unittest.TestCase):

    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def sync(self, account, tracks, **options):
        async def playlists(user):
            account.listings += 1
            return list(account.playlists)

        async def items(playlist):
            return list(playlist.items)

        async def search(item, limiter, session):
            account.searched.append(item["id"])
            if item["id"] in account.failing:
                raise RuntimeError("boom")
            n = int(item["id"][2:])
            return tidal(n) if n < 100 else None

        def trim(playlist, keep):
            del playlist.items[keep:]

        def add(playlist, ids):
            playlist.items.extend(tidal(i) for i in ids)

        with patch.multiple(sync, get_all_playlists=playlists, get_all_playlist_tracks=items,
                            trim_td_playlist=trim, add_multiple_tracks_to_playlist=add), \
             patch("spotidal.search.td_search", search):
            return sync.sync_playlist(account, self.store, "mix", None, tracks, **options)

    def test_creates_the_playlist_in_source_order(self):
        account = FakeAccount()
        result = self.sync(account, [source(3), source(1), source(100), source(2)])
        self.assertEqual(account.playlists[0].ids, [3, 1, 2])
        self.assertEqual([s["id"] for s in result.not_found], ["sp100"])

    def test_second_run_searches_nothing_and_writes_nothing(self):
        account = FakeAccount()
        tracks = [source(1), source(100)]
        self.sync(account, tracks)
        account.searched.clear()
        result = self.sync(account, tracks)
        self.assertEqual(account.searched, [])
        self.assertFalse(result.written)
        self.assertEqual([s["id"] for s in result.not_found], ["sp100"])

    def test_retry_searches_again_for_what_was_not_found(self):
        account = FakeAccount()
        self.sync(account, [source(1), source(100)])
        account.searched.clear()
        self.sync(account, [source(1), source(100)], retry=True)
        self.assertEqual(account.searched, ["sp100"])

    def test_existing_tracks_are_matched_without_searching(self):
        account = FakeAccount(FakePlaylist("mix", [1, 2]))
        self.sync(account, [source(1), source(2), source(3)])
        self.assertEqual(account.searched, ["sp3"])
        self.assertEqual(account.playlists[0].ids, [1, 2, 3])

    def test_nothing_is_removed_without_confirmation(self):
        account = FakeAccount(FakePlaylist("mix", [1, 50]))
        self.sync(account, [source(1), source(2)])
        self.assertEqual(account.playlists[0].ids, [1, 50])
        self.sync(account, [source(1), source(2)], confirm_removal=lambda removed: True)
        self.assertEqual(account.playlists[0].ids, [1, 2])

    def test_reordering_does_not_need_confirmation(self):
        account = FakeAccount(FakePlaylist("mix", [1, 2, 3]))
        self.sync(account, [source(1), source(3), source(2)])
        self.assertEqual(account.playlists[0].ids, [1, 3, 2])

    def test_dry_run_changes_nothing(self):
        account = FakeAccount()
        result = self.sync(account, [source(1)], dry_run=True)
        self.assertEqual(account.playlists, [])
        self.assertEqual(result.added, 1)

    def test_a_playlist_is_never_emptied_when_nothing_matches(self):
        account = FakeAccount(FakePlaylist("mix", [1]))
        self.sync(account, [source(100)], confirm_removal=lambda removed: True)
        self.assertEqual(account.playlists[0].ids, [1])

    def test_an_outage_leaves_the_playlist_alone_and_is_not_remembered(self):
        account = FakeAccount(FakePlaylist("mix", [1]))
        account.failing = {f"sp{i}" for i in range(2, 10)}
        with self.assertRaises(RuntimeError):
            self.sync(account, [source(i) for i in range(1, 10)])
        self.assertEqual(account.playlists[0].ids, [1])
        self.assertFalse(self.store.recently_not_found("sp2"))

    def test_the_tidal_playlists_are_listed_once(self):
        account = FakeAccount()
        self.sync(account, [source(1)], dry_run=True)
        self.sync(account, [source(1)], dry_run=True)
        self.assertEqual(account.listings, 1)
        self.sync(account, [source(1)])  # about to create: makes sure first
        self.assertEqual(account.listings, 2)
        self.sync(account, [source(1), source(2)])  # the new one is in the cache
        self.assertEqual(account.listings, 2)
        self.assertEqual(account.playlists[0].ids, [1, 2])
        self.store.clear_cache()
        self.sync(account, [source(1), source(2)])
        self.assertEqual(account.listings, 3)
        self.assertEqual(account.searched, ["sp1", "sp2"])  # fresh keeps the matches

    def test_a_playlist_created_elsewhere_is_not_duplicated(self):
        account = FakeAccount()
        self.sync(account, [source(1)], dry_run=True)
        account.playlists.append(FakePlaylist("mix", [1]))
        self.sync(account, [source(1), source(2)])
        self.assertEqual([p.ids for p in account.playlists], [[1, 2]])

    def test_a_playlist_deleted_or_renamed_elsewhere_is_created_again(self):
        account = FakeAccount(FakePlaylist("mix", [1]), FakePlaylist("other"))
        self.sync(account, [source(1)])
        account.playlists[0].name = "renamed"
        self.sync(account, [source(1), source(2)])
        self.assertEqual([(p.name, p.ids) for p in account.playlists],
                         [("renamed", [1]), ("other", []), ("mix", [1, 2])])
        del account.playlists[2]
        self.sync(account, [source(1)])
        self.assertEqual(account.playlists[2].ids, [1])

    def test_two_tidal_playlists_with_the_name_are_an_error(self):
        with self.assertRaises(RuntimeError):
            self.sync(FakeAccount(FakePlaylist("mix"), FakePlaylist("mix")), [source(1)])

    def test_local_files_and_repeats_are_skipped(self):
        account = FakeAccount()
        result = self.sync(account, [source(1), source(1), {"id": None, "name": "local"}])
        self.assertEqual(account.playlists[0].ids, [1])
        self.assertEqual(result.unsupported, 1)


if __name__ == "__main__":
    unittest.main()
