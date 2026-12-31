import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from textual.widgets import Button, Input, RichLog, SelectionList

from spotidal import config, progress, tui

LINK = "37i9dQZF1DXcBWIGoYBM5M"
MINE = [{"id": "a" * 22, "name": "House [2024]", "tracks": {"total": 128}}, {"id": "b" * 22, "name": "Techno"}]


class FakeSpotify:
    listings = 0

    def current_user_playlists(self, limit, offset):
        self.listings += 1
        return {"items": MINE, "next": None}

    def playlist(self, id_, fields):
        return {"name": "From a link", "tracks": {"total": 7}}


T1, T2 = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"


class FakeTidal:
    user = SimpleNamespace(id="me")
    listings = 0

    def playlist(self, id_):
        return SimpleNamespace(id=id_, name="Someone else's", num_tracks=9)


class TestScreen(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.calls = []
        self.sp = FakeSpotify()
        self.td = FakeTidal()
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        for patcher in (
            patch.object(config, "CONFIG_DIR", Path(home.name)),
            patch.object(config, "DATABASE", Path(home.name) / "matches.db"),
            patch.object(tui.auth, "open_spotify", lambda ask: self.sp),
            patch.object(config, "SETTINGS", Path(home.name) / "settings.yml"),
            patch.object(tui.auth, "open_tidal", lambda: self.td),
            patch.object(tui.sync, "get_all_playlists", self.fake_listing),
            patch.object(tui, "download_all", self.fake_download),
            patch.object(tui, "sync_all", self.fake_sync),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def fake_listing(self, user):
        self.td.listings += 1
        return [SimpleNamespace(id=T1, name="Mine", num_tracks=3)]

    def fake_download(self, td, references, folder, mp3):
        self.calls.append((references, folder, mp3))
        return 0

    def fake_sync(self, sp, td, references, **options):
        confirm = options.pop("confirm_removal")
        with progress.bar("searching", 2) as bar:
            bar.update(2)
        print("a line from the sync")
        answer = None
        if not options["dry_run"]:
            answer = confirm([SimpleNamespace(name="Old [x]", artist=None)])
        self.calls.append((references, options, answer))
        return 0

    async def until(self, pilot, condition):
        for _ in range(200):
            await pilot.pause(0.01)
            if condition():
                return
        self.fail("timed out")

    async def ready(self, pilot):
        await self.until(pilot, lambda: not pilot.app.busy)

    async def test_filter_keeps_the_selection_and_preview_runs(self):
        app = tui.SpotidalApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.ready(pilot)
            shown = app.query_one("#spotify SelectionList", SelectionList)
            self.assertEqual(shown.option_count, 2)
            self.assertTrue(app.query_one("#sync", Button).disabled)
            shown.focus()
            await pilot.press("space")
            app.query_one("#spotify Input", Input).value = "tech"
            await self.until(pilot, lambda: shown.option_count == 1)
            app.query_one("#spotify Input", Input).value = ""
            await self.until(pilot, lambda: shown.option_count == 2)
            self.assertEqual(shown.selected, ["a" * 22])
            await pilot.click("#preview")
            await self.until(pilot, lambda: self.calls)
            await self.ready(pilot)
            self.assertEqual(self.calls, [(["a" * 22], {"dry_run": True, "retry": False}, None)])
            lines = [line.text for line in app.query_one(RichLog).lines]
            self.assertTrue(any("a line from the sync" in line for line in lines), lines)

    async def test_link_is_added_and_removal_is_asked(self):
        for button, expected in (("#remove", True), ("#cancel", False)):
            self.calls.clear()
            app = tui.SpotidalApp()
            async with app.run_test(size=(120, 40)) as pilot:
                await self.ready(pilot)
                app.query_one("#spotify Input", Input).focus()
                app.query_one("#spotify Input", Input).value = f"https://open.spotify.com/playlist/{LINK}?si=1"
                await pilot.press("enter")
                await pilot.press("ctrl+s")
                await self.until(pilot, lambda: isinstance(app.screen, tui.ConfirmRemoval))
                await pilot.pause()
                await pilot.click(button)
                await self.until(pilot, lambda: self.calls)
                await self.ready(pilot)
            self.assertEqual(self.calls[0][0], [LINK])
            self.assertIs(self.calls[0][2], expected)

    async def test_playlists_are_loaded_once_until_fresh(self):
        for _ in range(2):
            app = tui.SpotidalApp()
            async with app.run_test() as pilot:
                await self.ready(pilot)
                self.assertEqual(app.query_one("#spotify SelectionList", SelectionList).option_count, 2)
        self.assertEqual((self.sp.listings, self.td.listings), (1, 1))
        app = tui.SpotidalApp()
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await pilot.press("ctrl+r")
            await self.until(pilot, lambda: (self.sp.listings, self.td.listings) == (2, 2))
            await self.ready(pilot)

    async def test_number_of_tracks_is_shown_also_for_links(self):
        def labels(app):
            shown = app.query_one("#spotify SelectionList", SelectionList)
            return [str(shown.get_option_at_index(i).prompt) for i in range(shown.option_count)]

        app = tui.SpotidalApp()
        async with app.run_test() as pilot:
            await self.ready(pilot)
            self.assertEqual(labels(app), ["House [2024]  128", "Techno"])
            app.busy = True  # something is running: the link waits
            app.query_one("#spotify Input", Input).focus()
            app.query_one("#spotify Input", Input).value = LINK
            await pilot.press("enter")
            await pilot.pause(0.05)
            self.assertEqual(labels(app)[0], f"link: {LINK}")
            app.finish()
            await self.until(pilot, lambda: labels(app)[0] == "From a link  7")
            self.assertEqual(app.query_one("#spotify SelectionList", SelectionList).selected, [LINK])

    async def test_download_tab(self):
        app = tui.SpotidalApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.ready(pilot)
            app.query_one("#left").active = "download-tab"
            await pilot.pause()
            box = app.query_one("#tidal Input", Input)
            box.focus()
            box.value = f"https://tidal.com/browse/playlist/{T2}"
            await pilot.press("enter")
            shown = app.query_one("#tidal SelectionList", SelectionList)
            await self.until(pilot, lambda: str(shown.get_option_at_index(0).prompt) == "Someone else's  9")
            self.assertEqual(str(shown.get_option_at_index(1).prompt), "Mine  3")
            app.query_one("#folder", Input).value = "/music"
            app.query_one("#mp3").value = True
            await pilot.press("ctrl+s")
            await self.until(pilot, lambda: self.calls)
            await self.ready(pilot)
            self.assertEqual(self.calls, [([T2], Path("/music"), True)])
            self.assertEqual(config.download_folder(), "/music")

    async def test_youtube_link_is_refused(self):
        app = tui.SpotidalApp()
        async with app.run_test() as pilot:
            await self.ready(pilot)
            app.query_one("#spotify Input", Input).focus()
            app.query_one("#spotify Input", Input).value = "https://youtube.com/playlist?list=x"
            await pilot.press("enter")
            self.assertEqual(app.query_one("#spotify").chosen, set())

    async def test_a_failed_login_is_reported_and_can_be_retried(self):
        def broken(ask):
            raise RuntimeError("no network")

        app = tui.SpotidalApp()
        with patch.object(tui.auth, "open_spotify", broken):
            async with app.run_test() as pilot:
                await self.ready(pilot)
                self.assertIsNone(app.sp)
                with patch.object(tui.auth, "open_spotify", lambda ask: self.sp):
                    await pilot.press("ctrl+r")
                    await self.until(pilot, lambda: app.sp is self.sp)
                    await self.ready(pilot)

    async def test_missing_credentials_are_asked_for(self):
        got = []
        app = tui.SpotidalApp()
        with patch.object(tui.auth, "open_spotify", lambda ask: got.append(ask()) or self.sp):
            async with app.run_test(size=(120, 40)) as pilot:
                await self.until(pilot, lambda: isinstance(app.screen, tui.SpotifyCredentials))
                app.screen.query_one("#client-id", Input).value = "id"
                app.screen.query_one("#client-secret", Input).value = "secret"
                await pilot.click("#save")
                await self.ready(pilot)
        self.assertEqual(got, [("id", "secret")])

    async def test_no_quitting_while_tidal_is_being_changed(self):
        app = tui.SpotidalApp()
        async with app.run_test() as pilot:
            await self.ready(pilot)
            app.writing = True
            await pilot.press("ctrl+q")
            self.assertTrue(app.is_running)
            app.writing = False


if __name__ == "__main__":
    unittest.main()
