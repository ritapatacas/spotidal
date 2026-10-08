import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from spotidal.controller.nightly import (
    MAX_ATTEMPTS,
    Nightly,
    NightlyLog,
    check_tidal_account,
    missing_on_account,
    parse_subscription,
)
from types import SimpleNamespace

from spotidal.model.helpers.td_downloader import (
    InteractiveLoginRequired,
    TidalSessionStaleError,
    credentials_match_session,
)


class FakeApp:
    def __init__(self, names, unresolved=None, diffs=None):
        self.names = names
        self.unresolved = unresolved or {}
        self.diffs = diffs or {}
        self.last_playlist_diffs = {}
        self.pull_errors = {}      # name -> list of exceptions to raise, in order
        self.sync_errors = {}
        self.synced = []
        self.forgotten = []
        self.resolved = 0
        self.cache_resets = 0
        self.refreshes = 0
        self.refresh_result = True
        self.reconciles = 0
        self.missing = {}          # tidal_id -> entry
        self.download_rounds = []
        self.downloads_per_round = 10 ** 9   # how many it manages each round
        self.previews = False
        self.downloaded_ids = set()
        self.sizes = {}            # name -> tracks on this TIDAL account
        self.expected = {}         # name -> tracks the db expects there

    def sync_playlists_from_spotify(self, names):
        (name,) = names
        errors = self.pull_errors.get(name)
        if errors:
            raise errors.pop(0)
        self.last_playlist_diffs = {name: self.diffs.get(name, {"added": 0, "removed": 0})}
        return [name]

    def unresolved_tidal_by_playlist(self, names):
        return {n: v for n, v in self.unresolved.items() if n in names}

    def forget_tidal_failures(self, ids):
        self.forgotten.extend(ids)

    @contextmanager
    def tidal_batch(self):
        yield

    def reset_tidal_playlist_cache(self):
        self.cache_resets += 1

    def sync(self, names):
        (name,) = names
        errors = self.sync_errors.get(name)
        if errors:
            raise errors.pop(0)
        self.synced.append(name)

    def resolve_original_album_choices(self, auto=False):
        assert auto, "the unattended run must never open a menu"
        self.resolved += 1

    def refresh_td_session(self):
        self.refreshes += 1
        if isinstance(self.refresh_result, Exception):
            raise self.refresh_result
        return self.refresh_result

    def reconcile_library(self):
        self.reconciles += 1

    def missing_file_entries(self, names):
        return dict(self.missing)

    def tidal_playlist_sizes(self):
        return dict(self.sizes)

    def expected_tidal_counts(self, names):
        return {n: c for n, c in self.expected.items() if n in names}

    def tidal_only_playlist_names(self):
        return list(getattr(self, "foreign", []))

    def tidal_playlist_entries(self, names):
        self.read_playlists = list(names)
        return dict(getattr(self, "foreign_entries", {}))

    def filter_still_missing(self, entries):
        return {k: v for k, v in entries.items() if k not in self.downloaded_ids}

    def lost_file_entries(self, since):
        self.restore_asked_since = since
        return dict(getattr(self, "lost", {}))

    def previews_detected(self):
        return self.previews

    def download_missing_entries(self, entries):
        self.download_rounds.append(len(entries))
        if self.previews:
            return
        for tidal_id in list(entries)[: self.downloads_per_round]:
            self.missing.pop(tidal_id, None)
            getattr(self, "lost", {}).pop(tidal_id, None)
            self.downloaded_ids.add(tidal_id)


class NightlyTestCase(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.log = NightlyLog(Path(self._tmp.name) / "n.log", out=lambda text: None)
        self.sleeps = []

    def run_nightly(self, app, **kwargs):
        nightly = Nightly(app, self.log, sleep=self.sleeps.append)
        return nightly, nightly.run(app.names, **kwargs)


class TestSelection(NightlyTestCase):

    def test_only_changed_or_unresolved_playlists_touch_tidal(self):
        app = FakeApp(
            ["quiet", "changed", "has_gaps"],
            unresolved={"has_gaps": ["sp1", "sp2"]},
            diffs={"changed": {"added": 2, "removed": 0}},
        )
        self.run_nightly(app)
        self.assertEqual(app.synced, ["changed", "has_gaps"])
        self.assertEqual(app.forgotten, ["sp1", "sp2"])  # retried, not served from the failure cache

    def test_no_retry_leaves_unresolved_alone(self):
        app = FakeApp(["has_gaps"], unresolved={"has_gaps": ["sp1"]})
        self.run_nightly(app, retry_not_found=False)
        self.assertEqual(app.synced, [])
        self.assertEqual(app.forgotten, [])

    def test_original_albums_are_resolved_without_a_menu(self):
        app = FakeApp(["a"], diffs={"a": {"added": 1, "removed": 0}})
        self.run_nightly(app)
        self.assertEqual(app.resolved, 1)


class TestWhatThisAccountIsMissing(NightlyTestCase):

    def test_a_playlist_that_is_not_on_the_account_is_created_even_if_nothing_changed(self):
        app = FakeApp(["new_here", "there"])
        app.expected = {"new_here": 50, "there": 50}
        app.sizes = {"there": 50}
        self.run_nightly(app)
        self.assertEqual(app.synced, ["new_here"])

    def test_an_incomplete_copy_is_redone(self):
        app = FakeApp(["half", "whole", "close"])
        app.expected = {"half": 100, "whole": 100, "close": 100}
        app.sizes = {"half": 40, "whole": 100, "close": 95}   # 95 % is close enough
        self.run_nightly(app)
        self.assertEqual(app.synced, ["half"])

    def test_a_playlist_with_nothing_resolved_yet_is_not_created_empty(self):
        app = FakeApp(["nothing"])
        app.expected = {}
        app.sizes = {}
        self.run_nightly(app)
        self.assertEqual(app.synced, [])


class TestErrorsDoNotStopTheRun(NightlyTestCase):

    def test_a_transient_error_is_retried(self):
        app = FakeApp(["a"], diffs={"a": {"added": 1, "removed": 0}})
        app.sync_errors["a"] = [ConnectionError("reset"), ConnectionError("reset")]
        _, summary = self.run_nightly(app)
        self.assertEqual(app.synced, ["a"])
        self.assertEqual(summary["failures"], [])
        self.assertEqual(len(self.sleeps), 2)

    def test_a_playlist_that_always_fails_is_recorded_and_the_next_one_still_runs(self):
        app = FakeApp(["bad", "good"], diffs={
            "bad": {"added": 1, "removed": 0}, "good": {"added": 1, "removed": 0}})
        app.sync_errors["bad"] = [RuntimeError("boom")] * MAX_ATTEMPTS
        _, summary = self.run_nightly(app)
        self.assertEqual(app.synced, ["good"])
        self.assertEqual([f[1] for f in summary["failures"]], ["bad"])
        self.assertEqual(app.cache_resets, 1)  # cached tidal objects may be stale

    def test_a_failing_database_pull_does_not_block_the_others(self):
        app = FakeApp(["bad", "good"], diffs={"good": {"added": 1, "removed": 0}})
        app.pull_errors["bad"] = [RuntimeError("spotify 500")] * MAX_ATTEMPTS
        _, summary = self.run_nightly(app)
        self.assertEqual(app.synced, ["good"])
        self.assertEqual(len(summary["failures"]), 1)

    def test_the_error_and_its_traceback_reach_the_log_file(self):
        app = FakeApp(["bad"], diffs={"bad": {"added": 1, "removed": 0}})
        app.sync_errors["bad"] = [ValueError("kaboom")] * MAX_ATTEMPTS
        self.run_nightly(app)
        text = self.log.path.read_text()
        self.assertIn("kaboom", text)
        self.assertIn("Traceback", text)


class TestPermanentErrorsAndExits(NightlyTestCase):

    def test_a_404_is_not_retried_and_the_next_playlist_still_runs(self):
        import spotipy
        app = FakeApp(["trashy", "good"])
        app.pull_errors["trashy"] = [spotipy.exceptions.SpotifyException(404, -1, "not found")]
        _, summary = self.run_nightly(app)
        self.assertEqual(self.sleeps, [])                 # no waiting for something that cannot change
        self.assertEqual([f[1] for f in summary["failures"]], ["trashy"])
        self.assertIn("permanent", summary["failures"][0][2])

    def test_a_sys_exit_deep_down_does_not_end_the_run(self):
        app = FakeApp(["a", "b"], diffs={
            "a": {"added": 1, "removed": 0}, "b": {"added": 1, "removed": 0}})
        app.sync_errors["a"] = [SystemExit(1)]
        _, summary = self.run_nightly(app)
        self.assertEqual(app.synced, ["b"])
        self.assertTrue(any("exit requested" in f[2] for f in summary["failures"]))


class TestDatabaseConstraintErrors(NightlyTestCase):

    def test_an_integrity_error_is_not_retried(self):
        import sqlite3
        app = FakeApp(["a", "b"])
        app.pull_errors["a"] = [sqlite3.IntegrityError("FOREIGN KEY constraint failed")] * 3
        _, summary = self.run_nightly(app)
        self.assertEqual(self.sleeps, [])
        self.assertEqual([f[1] for f in summary["failures"]], ["a"])
        self.assertIn("constraint", summary["failures"][0][2])


class TestTidalSession(NightlyTestCase):

    def test_a_stale_session_is_refreshed_and_the_playlist_retried(self):
        app = FakeApp(["a"], diffs={"a": {"added": 1, "removed": 0}})
        app.sync_errors["a"] = [TidalSessionStaleError("stale")]
        _, summary = self.run_nightly(app)
        self.assertEqual(app.refreshes, 1)
        self.assertEqual(app.synced, ["a"])
        self.assertEqual(summary["failures"], [])

    def test_a_login_that_needs_a_person_stops_tidal_but_not_the_run(self):
        app = FakeApp(["a", "b"], diffs={
            "a": {"added": 1, "removed": 0}, "b": {"added": 1, "removed": 0}})
        app.sync_errors["a"] = [InteractiveLoginRequired("login")]
        app.missing = {"1": {"label": "x"}}
        nightly, summary = self.run_nightly(app)
        self.assertTrue(summary["tidal_blocked"])
        self.assertEqual(app.synced, [])          # b is not even tried
        self.assertEqual(app.download_rounds, [])  # downloads need TIDAL too
        self.assertGreaterEqual(app.reconciles, 1) # but the disk/db check still ran
        self.assertIn("run spotidal", self.log.path.read_text())

    def test_a_refresh_that_needs_a_login_is_handled(self):
        app = FakeApp(["a"], diffs={"a": {"added": 1, "removed": 0}})
        app.sync_errors["a"] = [TidalSessionStaleError("stale")]
        app.refresh_result = InteractiveLoginRequired("login")
        _, summary = self.run_nightly(app)
        self.assertTrue(summary["tidal_blocked"])


class TestDownloads(NightlyTestCase):

    def test_everything_missing_is_downloaded(self):
        app = FakeApp(["a"])
        app.missing = {str(i): {"label": str(i)} for i in range(5)}
        _, summary = self.run_nightly(app)
        self.assertEqual(app.download_rounds, [5])
        self.assertEqual(summary["missing_files"], 0)

    def test_a_partial_round_is_followed_by_another(self):
        app = FakeApp(["a"])
        app.missing = {str(i): {"label": str(i)} for i in range(5)}
        app.downloads_per_round = 3
        self.run_nightly(app)
        self.assertEqual(app.download_rounds, [5, 2])

    def test_a_download_that_never_advances_gives_up_after_a_session_refresh(self):
        app = FakeApp(["a"])
        app.missing = {str(i): {"label": str(i)} for i in range(5)}
        app.downloads_per_round = 0
        _, summary = self.run_nightly(app)
        self.assertEqual(app.download_rounds, [5, 5])
        self.assertEqual(app.refreshes, 1)
        self.assertEqual(summary["missing_files"], 5)

    def test_previews_stop_the_downloads_at_once_and_are_reported(self):
        app = FakeApp(["a"])
        app.missing = {str(i): {"label": str(i)} for i in range(5)}
        app.previews = True
        nightly, summary = self.run_nightly(app)
        self.assertEqual(app.download_rounds, [5])      # one round, then it stops
        self.assertTrue(summary["downloads_blocked"])
        self.assertTrue(any("previews" in f[2] for f in summary["failures"]))

    def test_restore_since_adds_tracks_that_are_in_no_playlist(self):
        app = FakeApp(["a"])
        app.missing = {"1": {"label": "in a playlist"}}
        app.lost = {"2": {"label": "lost, in no playlist"}, "1": {"label": "dup"}}
        nightly = Nightly(app, self.log, sleep=self.sleeps.append, restore_since="2026-10-08")
        nightly.run(app.names)
        self.assertEqual(app.download_rounds, [2])
        self.assertEqual(app.restore_asked_since, "2026-10-08")

    def test_without_restore_since_only_the_playlists_are_looked_at(self):
        app = FakeApp(["a"])
        app.missing = {"1": {"label": "x"}}
        app.lost = {"2": {"label": "y"}}
        self.run_nightly(app)
        self.assertEqual(app.download_rounds, [1])

    def test_tidal_only_playlists_are_read_from_tidal_and_downloaded(self):
        app = FakeApp(["a"])
        app.foreign = ["On the road", "lynch"]
        app.foreign_entries = {"10": {"label": "x"}, "11": {"label": "y"}}
        nightly = Nightly(app, self.log, sleep=self.sleeps.append, tidal_playlists=[])
        nightly.run(app.names)
        self.assertEqual(app.read_playlists, ["On the road", "lynch"])
        self.assertEqual(app.download_rounds, [2])

    def test_only_the_named_tidal_playlists_when_given(self):
        app = FakeApp(["a"])
        app.foreign = ["On the road", "lynch"]
        app.foreign_entries = {"10": {"label": "x"}}
        nightly = Nightly(app, self.log, sleep=self.sleeps.append, tidal_playlists=["lynch"])
        nightly.run(app.names)
        self.assertEqual(app.read_playlists, ["lynch"])

    def test_tidal_playlists_are_ignored_unless_asked_for(self):
        app = FakeApp(["a"])
        app.foreign = ["On the road"]
        app.foreign_entries = {"10": {"label": "x"}}
        self.run_nightly(app)
        self.assertEqual(app.download_rounds, [])

    def test_database_only_never_touches_tidal_or_files(self):
        app = FakeApp(["a"], diffs={"a": {"added": 1, "removed": 0}})
        app.missing = {"1": {"label": "x"}}
        _, summary = self.run_nightly(app, database_only=True)
        self.assertEqual(app.synced, [])
        self.assertEqual(app.download_rounds, [])
        self.assertEqual(app.reconciles, 0)

    def test_files_only_skips_spotify_and_tidal_and_goes_straight_to_the_downloads(self):
        app = FakeApp(["a", "b"], diffs={"a": {"added": 1, "removed": 0}}, unresolved={"a": ["sp1"]})
        app.missing = {"1": {"label": "x"}, "2": {"label": "y"}}
        pulled = []
        app.sync_playlists_from_spotify = lambda names: pulled.append(names) or names
        _, summary = self.run_nightly(app, files_only=True)
        self.assertEqual(pulled, [])                    # no Spotify pull
        self.assertEqual(app.synced, [])                # no TIDAL sync
        self.assertEqual(app.forgotten, [])             # and nothing forgotten for a re-search
        self.assertEqual(app.download_rounds, [2])
        self.assertGreaterEqual(app.reconciles, 1)

    def test_no_download_flag(self):
        app = FakeApp(["a"])
        app.missing = {"1": {"label": "x"}}
        self.run_nightly(app, download=False)
        self.assertEqual(app.download_rounds, [])


class TestInterrupt(NightlyTestCase):

    def test_ctrl_c_ends_with_a_summary(self):
        app = FakeApp(["a"], diffs={"a": {"added": 1, "removed": 0}})
        app.sync_errors["a"] = [KeyboardInterrupt()]
        _, summary = self.run_nightly(app)
        self.assertTrue(summary["interrupted"])
        self.assertIn("summary", self.log.path.read_text())


class TestAccountCheck(unittest.TestCase):
    KNOWN = {f"id{i}": f"playlist {i}" for i in range(10)}

    def test_the_same_account_passes(self):
        ok, message = check_tidal_account([f"id{i}" for i in range(10)] + ["extra"], self.KNOWN)
        self.assertTrue(ok)
        self.assertIn("10 of the 10", message)

    def test_another_account_is_refused(self):
        ok, message = check_tidal_account(["other1", "other2", "id0"], self.KNOWN)
        self.assertFalse(ok)
        self.assertIn("1 of the 10", message)

    def test_an_account_accepted_by_the_user_passes_without_overlap(self):
        ok, message = check_tidal_account(
            ["other"], self.KNOWN, current_user_id=87478960, accepted_user_id="87478960")
        self.assertTrue(ok)
        self.assertIn("accepted", message)

    def test_an_accepted_account_does_not_cover_another_one(self):
        ok, _ = check_tidal_account(
            ["other"], self.KNOWN, current_user_id=1, accepted_user_id="87478960")
        self.assertFalse(ok)

    def test_a_db_that_knows_too_little_does_not_block(self):
        ok, message = check_tidal_account(["x"], {"a": "A", "b": "B"})
        self.assertTrue(ok)
        self.assertIn("cannot tell", message)


class TestTokensAreNotCopiedAcrossAccounts(unittest.TestCase):
    session = SimpleNamespace(user=SimpleNamespace(id=209129696))

    def test_same_account_may_be_copied(self):
        self.assertTrue(credentials_match_session({"user_id": "209129696"}, self.session))
        self.assertTrue(credentials_match_session({"user_id": 209129696}, self.session))

    def test_another_account_must_not_be_copied(self):
        self.assertFalse(credentials_match_session({"user_id": "84900506"}, self.session))

    def test_unknown_ids_do_not_block(self):
        self.assertTrue(credentials_match_session({}, self.session))
        self.assertTrue(credentials_match_session({"user_id": "1"}, SimpleNamespace(user=None)))
        self.assertTrue(credentials_match_session(None, self.session))


class TestMissingOnAccount(unittest.TestCase):

    def test_absent_and_incomplete_are_told_apart(self):
        absent, short = missing_on_account(
            ["gone", "half", "ok", "empty_in_db"],
            sizes={"half": 10, "ok": 100, "empty_in_db": 0},
            expected={"gone": 5, "half": 100, "ok": 100},
        )
        self.assertEqual(absent, ["gone"])
        self.assertEqual(short, ["half"])


class TestSubscription(unittest.TestCase):

    def test_active(self):
        active, text = parse_subscription(
            {"status": "ACTIVE", "subscription": {"type": "HIFI"}, "validUntil": "2026-12-01T00:00:00.000+0000"})
        self.assertTrue(active)
        self.assertIn("HIFI", text)
        self.assertIn("2026-12-01", text)

    def test_expired_blocks(self):
        self.assertFalse(parse_subscription({"status": "EXPIRED", "subscription": {"type": "FREE"}})[0])

    def test_an_answer_that_says_nothing_never_blocks(self):
        self.assertIsNone(parse_subscription({})[0])
        self.assertIsNone(parse_subscription(None)[0])


if __name__ == "__main__":
    unittest.main()
