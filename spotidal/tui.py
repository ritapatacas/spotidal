"""The interactive screen (`spotidal` without arguments). The work runs in a
background thread and is the same as the command line's: what it prints goes to
the log, its progress to the bar, its questions to dialogs."""
import threading
from concurrent.futures import Future
from contextlib import closing
from pathlib import Path

from rich.text import Text as RichText
from textual import events, on
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import (
    Button, Checkbox, Footer, Header, Input, Label, ProgressBar, RichLog, SelectionList, Static,
    TabbedContent, TabPane,
)
from textual.widgets.selection_list import Selection

from . import auth, config, convert, progress, spotify, sync, tidal
from .cli import download_all, open_store, reference_problem, sync_all
from .text import Text as t


class ConfirmRemoval(ModalScreen[bool]):
    BINDINGS = [("escape", "dismiss(False)", "Cancel")]

    def __init__(self, removed):
        super().__init__()
        self.removed = removed

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(
                f"{len(self.removed)} track(s) in the TIDAL playlist are not in the source. Remove them?"
            )
            with VerticalScroll():
                yield Static("\n".join(
                    f"{track.name} — {track.artist.name if track.artist else '?'}"
                    for track in self.removed
                ), markup=False)
            with Horizontal(classes="buttons"):
                yield Button("Cancel", id="cancel")
                yield Button("Remove", id="remove", variant="error")

    @on(Button.Pressed)
    def answer(self, event):
        self.dismiss(event.button.id == "remove")


class SpotifyCredentials(ModalScreen[tuple]):
    BINDINGS = [("escape", "cancel", "Cancel")]

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label("Spotify app credentials (see README: Credentials)")
            yield Input(placeholder="client id", id="client-id")
            yield Input(placeholder="client secret", id="client-secret", password=True)
            with Horizontal(classes="buttons"):
                yield Button("Cancel", id="cancel")
                yield Button("Save", id="save", variant="primary")

    def action_cancel(self):
        self.dismiss(("", ""))

    @on(Button.Pressed, "#cancel")
    def cancel(self):
        self.action_cancel()

    @on(Button.Pressed, "#save")
    @on(Input.Submitted, "#client-secret")
    def save(self):
        self.dismiss((
            self.query_one("#client-id", Input).value,
            self.query_one("#client-secret", Input).value,
        ))


class _Bar:
    def __init__(self, app, description, total):
        self.app = app
        app.call_from_thread(app.start_bar, description, total)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.app.call_from_thread(self.app.end_bar)

    def update(self, count):
        self.app.call_from_thread(self.app.advance_bar, count)


class PlaylistPicker(Vertical):
    """A list of playlists to choose from; its box filters it or takes a pasted link."""

    class Changed(Message):
        """The choice changed, or a link was added."""

    def __init__(self, title, *, parse, problem, **kwargs):
        super().__init__(**kwargs)
        self.title = title
        self.parse = parse  # reference -> playlist id or None
        self.problem = problem  # reference -> what is wrong with it, or None
        self.names = {}  # playlist id -> name, in the order shown
        self.totals = {}  # playlist id -> number of tracks, when known
        self.unnamed = []  # pasted links whose name is still to be looked up
        self.chosen = set()

    def compose(self) -> ComposeResult:
        yield Input(placeholder="filter, or paste a link + enter")
        yield SelectionList()

    def on_mount(self):
        self.query_one(SelectionList).border_title = self.title
        self.show_count()

    def references(self):
        return [id_ for id_ in self.names if id_ in self.chosen]

    def load(self, playlists):
        """`playlists`: (id, name, number of tracks) tuples. Keeps the pasted links."""
        links = {id_: name for id_, name in self.names.items() if id_ in self.chosen}
        self.names = {**links, **{id_: name for id_, name, _ in playlists}}
        self.totals.update((id_, total) for id_, _, total in playlists)
        self.show()

    def named(self, id_, name, total):
        self.names[id_], self.totals[id_] = name, total
        self.show()

    def label(self, id_):
        total = self.totals.get(id_)
        label = RichText(self.names[id_])
        return label if total is None else label.append(f"  {total}", style="dim")

    def show(self):
        wanted = self.query_one(Input).value.strip().lower()
        shown = self.query_one(SelectionList)
        highlighted = shown.highlighted
        shown.clear_options()
        shown.add_options(
            Selection(self.label(id_), id_, id_ in self.chosen)
            for id_, name in self.names.items() if wanted in name.lower()
        )
        if shown.option_count:
            # never None, so that space works without moving first
            shown.highlighted = min(highlighted or 0, shown.option_count - 1)

    def show_count(self):
        self.query_one(SelectionList).border_subtitle = f"{len(self.chosen)} selected"

    @on(Input.Changed)
    def filter(self, event):
        event.stop()
        self.show()

    @on(Input.Submitted)
    def add_link(self, event):
        event.stop()
        reference = event.value.strip()
        if not reference:
            return
        id_ = self.parse(reference)
        if not id_:
            if "/" not in reference and ":" not in reference:
                self.query_one(SelectionList).focus()  # it was a filter
            else:
                self.notify(self.problem(reference), severity="error", markup=False)
            return
        if id_ not in self.names:
            self.unnamed.append(id_)
        self.names = {id_: self.names.get(id_, f"link: {id_}"), **self.names}
        self.chosen.add(id_)
        event.input.value = ""
        self.show()
        self.show_count()
        self.post_message(self.Changed())

    @on(SelectionList.SelectionToggled)
    def toggle(self, event):
        event.stop()
        id_ = event.selection.value
        if id_ in event.selection_list.selected:
            self.chosen.add(id_)
        else:
            self.chosen.discard(id_)
        self.show_count()
        self.post_message(self.Changed())


class SpotidalApp(App):
    TITLE = "Spotidal"
    SUB_TITLE = "Spotify to TIDAL to FLAC and MP3"
    CSS = """
    #main { height: 1fr; }
    #left { width: 1fr; min-width: 48; }
    #right { width: 1fr; }
    TabPane { padding: 0; }
    PlaylistPicker { height: 1fr; }
    SelectionList, RichLog { height: 1fr; border: round $primary; }
    .options { height: 3; }
    .options Button { margin-right: 1; }
    #status { height: 1; padding: 0 1; }
    #step { width: 1fr; }
    #bar { width: 40; }
    #bar Bar { width: 1fr; }
    ModalScreen { align: center middle; }
    .dialog { width: 80; max-width: 90%; height: auto; max-height: 80%;
              padding: 1 2; border: thick $primary; background: $surface; }
    .dialog VerticalScroll { height: auto; max-height: 15; margin: 1 0; }
    .buttons { height: 3; align-horizontal: right; }
    .buttons Button { margin-left: 1; }
    """
    BINDINGS = [
        ("ctrl+p", "preview", "Preview"),
        ("ctrl+s", "run", "Sync / Download"),
        ("ctrl+r", "fresh", "Fresh"),
        ("ctrl+q", "quit", "Quit"),
    ]
    ENABLE_COMMAND_PALETTE = False  # it would take ctrl+p

    def __init__(self):
        super().__init__()
        self.busy = False
        self.writing = False
        self.sp = self.td = None
        self._answers = set()
        self._line = ""

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="main"):
            with TabbedContent(id="left"):
                with TabPane("Spotify → TIDAL", id="sync-tab"):
                    yield PlaylistPicker(
                        "Spotify playlists", id="spotify",
                        parse=spotify.playlist_id, problem=reference_problem,
                    )
                    yield Checkbox("search again for tracks not found before", id="retry")
                    with Horizontal(classes="options"):
                        yield Button("Preview", id="preview", disabled=True)
                        yield Button("Sync", id="sync", variant="primary", disabled=True)
                with TabPane("TIDAL → FLAC", id="download-tab"):
                    yield PlaylistPicker(
                        "TIDAL playlists", id="tidal",
                        parse=tidal.playlist_id, problem=lambda link: f"not a TIDAL playlist: {link}",
                    )
                    yield Input(config.download_folder(), placeholder="folder for the music", id="folder")
                    yield Checkbox("also make an MP3 of each file", id="mp3")
                    with Horizontal(classes="options"):
                        yield Button("Download", id="download", variant="primary", disabled=True)
                        yield Button("FLAC → MP3", id="convert", disabled=True)
            with Vertical(id="right"):
                yield RichLog(id="log", wrap=True)
        with Horizontal(id="status"):
            yield Label("", id="step")
            yield ProgressBar(id="bar", show_eta=False)
        yield Footer()

    def on_mount(self):
        self.query_one("#log").border_title = "Log"
        self.query_one("#bar").display = False
        self.begin_capture_print(self)
        progress.use(self)
        self.start("connecting (a login page may open in the browser)", self._connect)

    def on_unmount(self):
        progress.use(progress.Terminal())
        for answer in self._answers:
            answer.cancel()

    # --- running things in the background ---

    def start(self, step, job):
        if self.busy:
            self.notify("wait for the current step to finish", severity="warning")
            return
        self.busy = True
        self.query_one("#step", Label).update(step)
        self.refresh_buttons()

        def run():
            try:
                job()
            except Exception as error:
                print(t.error(str(error) or type(error).__name__))
            finally:
                if self.is_running:
                    self.call_from_thread(self.finish)

        # a daemon, so that quitting does not wait for a login or a retry pause
        threading.Thread(target=run, daemon=True).start()

    def finish(self):
        self.busy = self.writing = False
        self.query_one("#step", Label).update("")
        self.refresh_buttons()
        self.look_up_links()

    def ask(self, screen):
        """Called from the background: show a dialog and wait for its answer."""
        answer = Future()
        self._answers.add(answer)
        try:
            self.call_from_thread(self.push_screen, screen, answer.set_result)
            return answer.result()
        finally:
            self._answers.discard(answer)

    def on_print(self, event: events.Print):
        *lines, self._line = (self._line + event.text).split("\n")
        for line in lines:
            self.query_one("#log", RichLog).write(RichText.from_ansi(line))

    # --- progress display (see progress.py) ---

    def bar(self, description, total, writing=False):
        self.writing = writing
        return _Bar(self, description, total)

    def write(self, text):
        print(text)

    def start_bar(self, description, total):
        self.query_one("#step", Label).update(description)
        bar = self.query_one("#bar", ProgressBar)
        bar.update(total=total, progress=0)
        bar.display = True

    def advance_bar(self, count):
        self.query_one("#bar", ProgressBar).advance(count)

    def end_bar(self):
        self.query_one("#bar").display = False
        self.query_one("#step", Label).update("")

    # --- choosing playlists ---

    def refresh_buttons(self):
        ready = not self.busy and bool(self.sp and self.td)
        to_sync, to_download = (
            bool(self.query_one(id_, PlaylistPicker).chosen) for id_ in ("#spotify", "#tidal")
        )
        self.query_one("#preview", Button).disabled = not (ready and to_sync)
        self.query_one("#sync", Button).disabled = not (ready and to_sync)
        self.query_one("#download", Button).disabled = not (ready and to_download)
        self.query_one("#convert", Button).disabled = self.busy

    @on(PlaylistPicker.Changed)
    def choice_changed(self):
        self.refresh_buttons()
        self.look_up_links()

    def look_up_links(self):
        """Name and size of the pasted links, only while nothing else is running
        (`finish` calls it again)."""
        if self.busy or not (self.sp and self.td):
            return

        def look_up_tidal(id_):
            playlist = self.td.playlist(id_)
            return playlist.name, playlist.num_tracks

        pending = []
        for selector, look_up in (
            ("#spotify", lambda id_: spotify.look_up(self.sp, id_)), ("#tidal", look_up_tidal),
        ):
            picker = self.query_one(selector, PlaylistPicker)
            pending += [(picker, look_up, id_) for id_ in picker.unnamed]
            picker.unnamed = []
        if not pending:
            return

        def run():
            for picker, look_up, id_ in pending:
                try:
                    found = look_up(id_)
                except Exception:
                    continue  # it keeps the id as its name; using it reports the error
                if self.is_running:
                    self.call_from_thread(picker.named, id_, *found)

        threading.Thread(target=run, daemon=True).start()

    # --- actions ---

    def action_fresh(self):
        self.start("asking for the playlists again", lambda: self._connect(fresh=True))

    def _show(self, selector, playlists):
        self.call_from_thread(self.query_one(selector, PlaylistPicker).load, playlists)

    def _connect(self, fresh=False):
        with closing(open_store()) as store:
            mine = None if fresh else spotify.cached_my_playlists(store)
            if mine is not None:  # shown at once, before the logins
                self._show("#spotify", [(id_, *rest) for id_, rest in mine.items()])
            self.sp = self.sp or auth.open_spotify(lambda: self.ask(SpotifyCredentials()))
            self.td = self.td or auth.open_tidal()
            if fresh:
                store.clear_cache()
            theirs = sync.cached_playlists(self.td, store)
            saved = mine is not None and theirs is not None
            if mine is None:
                mine = spotify.load_my_playlists(self.sp, store)
                self._show("#spotify", [(id_, *rest) for id_, rest in mine.items()])
            if theirs is None:
                theirs = sync.list_playlists(self.td, store)
            self._show("#tidal", theirs)
        print(t.log(
            f"connected; {len(mine)} Spotify and {len(theirs)} TIDAL playlist(s)"
            f"{', saved from before (ctrl+r for fresh ones)' if saved else ''}"
        ))

    def action_preview(self):
        if self.query_one("#left", TabbedContent).active == "sync-tab":
            self._sync(dry_run=True)

    def action_run(self):
        if self.query_one("#left", TabbedContent).active == "sync-tab":
            self._sync(dry_run=False)
        else:
            self._download()

    @on(Button.Pressed, "#preview")
    def preview_pressed(self):
        self._sync(dry_run=True)

    @on(Button.Pressed, "#sync")
    def sync_pressed(self):
        self._sync(dry_run=False)

    @on(Button.Pressed, "#download")
    def download_pressed(self):
        self._download()

    @on(Button.Pressed, "#convert")
    def convert_pressed(self):
        folder = self._folder()
        if folder:
            self.start("converting", lambda: convert.convert_folder(folder / "flac"))

    def _chosen(self, selector):
        """The chosen playlists, or None (and a message) if it cannot start."""
        if len(self.screen_stack) > 1:
            return None
        references = self.query_one(selector, PlaylistPicker).references()
        if not references or not (self.sp and self.td):
            self.notify("connect and choose a playlist first", severity="warning")
            return None
        return references

    def _folder(self):
        folder = self.query_one("#folder", Input).value.strip()
        if not folder:
            self.notify("choose a folder for the music", severity="warning")
            return None
        folder = Path(folder).expanduser().absolute()
        config.save_download_folder(str(folder))
        return folder

    def _sync(self, dry_run):
        references = self._chosen("#spotify")
        if not references:
            return
        retry = self.query_one("#retry", Checkbox).value

        def job():
            failed = sync_all(
                self.sp, self.td, references, dry_run=dry_run, retry=retry,
                confirm_removal=lambda removed: self.ask(ConfirmRemoval(removed)),
            )
            if not dry_run:
                with closing(open_store()) as store:
                    self._show("#tidal", sync.cached_playlists(self.td, store) or [])
            print(t.log("done" if not failed else f"done, {failed} playlist(s) failed"))

        self.start("previewing" if dry_run else "syncing", job)

    def _download(self):
        references = self._chosen("#tidal")
        folder = references and self._folder()
        if not folder:
            return
        mp3 = self.query_one("#mp3", Checkbox).value

        def job():
            problems = download_all(self.td, references, folder, mp3=mp3)
            print(t.log("done" if not problems else "done, with problems (see above)"))

        self.start("downloading", job)

    async def action_quit(self):
        if self.writing:
            self.notify("changing a TIDAL playlist, wait for it to finish", severity="warning")
            return
        self.exit()
