import argparse
import asyncio
import sys
from pathlib import Path

from . import auth, config, convert, download, spotify, tidal
from .search import describe
from .store import Store
from .sync import find_playlist, sync_playlist
from .text import Text as t


def _parser():
    parser = argparse.ArgumentParser(prog="spotidal", description="Playlists to TIDAL. Without a command, opens the interactive screen.")
    commands = parser.add_subparsers(dest="command")
    sync = commands.add_parser("sync", help="copy Spotify playlists to TIDAL")
    sync.add_argument("playlists", nargs="+", metavar="playlist", help="Spotify playlist URL, URI or id")
    sync.add_argument("--name", help="name of the TIDAL playlist (default: same as the source)")
    sync.add_argument("--dry-run", action="store_true", help="search and report, change nothing on TIDAL")
    sync.add_argument("--retry", action="store_true", help="search again for tracks not found in the last 7 days")
    sync.add_argument("--fresh", action="store_true", help="ask Spotify and TIDAL for everything again instead of using the cache")
    sync.add_argument("--yes", action="store_true", help="do not ask before removing tracks from a TIDAL playlist")
    down = commands.add_parser("download", help="download TIDAL playlists as FLAC")
    down.add_argument("playlists", nargs="+", metavar="playlist", help="TIDAL playlist URL or id, or the name of one of yours")
    down.add_argument("--folder", help="where to keep the music; remembered for the next time")
    down.add_argument("--mp3", action="store_true", help="also make an MP3 of each file")
    down.add_argument("--login", action="store_true", help="log in to TIDAL again for the downloads, to change account")
    conv = commands.add_parser("convert", help="convert FLAC files to MP3 (320 kbps)")
    conv.add_argument("source", nargs="?", help="folder with FLAC files (default: everything downloaded)")
    conv.add_argument("--output", help="where to put the MP3 files (default: a mp3 folder next to the flac one)")
    return parser


def _confirm_removal(removed):
    print(t.warning(f"{len(removed)} track(s) in the TIDAL playlist are not in the source and would be removed:"))
    for track in removed[:20]:
        print(t.grey(f"    {track.name} — {track.artist.name if track.artist else '?'}"))
    if len(removed) > 20:
        print(t.grey(f"    ... and {len(removed) - 20} more"))
    if not sys.stdin.isatty():
        print(t.error("not an interactive terminal: use --yes to allow it"))
        return False
    return input("remove them? [y/N] ").strip().lower() in ("y", "yes")


def _report(result):
    print(t.log(f"{result.name}: {result.matched}/{result.total} on TIDAL"
                f"{f', +{result.added} / -{result.removed}' if result.written else ''}"))
    for label, tracks in (("not found", result.not_found), ("search failed", result.errors)):
        for track in tracks:
            print(t.grey(f"    {label}: {describe(track)}"))
    if result.unsupported:
        print(t.grey(f"    {result.unsupported} local file(s) skipped"))


def reference_problem(reference) -> str | None:
    if "youtube.com" in reference or "youtu.be" in reference:
        return "YouTube playlists are not supported yet"
    if not spotify.playlist_id(reference):
        return f"not a Spotify playlist: {reference}"
    return None


def open_store() -> Store:
    config.ensure_config_dir()
    return Store(config.DATABASE)


def sync_all(sp, td, references, *, name=None, fresh=False, **options) -> int:
    """Sync each playlist and print its report; returns how many failed."""
    store = open_store()
    failed = 0
    try:
        if fresh:
            store.clear_cache()
        for reference in references:
            try:
                playlist, tracks = spotify.get_playlist(sp, reference, store)
                _report(sync_playlist(
                    td, store, name or playlist["name"], playlist.get("description"), tracks,
                    **options,
                ))
            except Exception as error:  # one playlist failing must not stop the others
                failed += 1
                print(t.error(f"{reference}: {error}"))
    finally:
        store.close()
    return failed


def run_sync(args) -> int:
    problem = next(filter(None, map(reference_problem, args.playlists)), None)
    if args.name and len(args.playlists) > 1:
        problem = "--name only works with one playlist"
    if problem:
        print(t.error(problem))
        return 2
    failed = sync_all(
        auth.open_spotify(), auth.open_tidal(), args.playlists, name=args.name,
        dry_run=args.dry_run, retry=args.retry, fresh=args.fresh,
        confirm_removal=(lambda removed: True) if args.yes else _confirm_removal,
    )
    return 1 if failed else 0


def download_all(td, references, folder, *, mp3=False) -> int:
    """Download each TIDAL playlist and print its report; returns how many had problems."""
    folder = Path(folder).expanduser()
    store = open_store()
    problems = 0
    try:
        for reference in references:
            try:
                id_ = tidal.playlist_id(reference)
                playlist = td.playlist(id_) if id_ else find_playlist(td, store, reference, sure=True)
                if playlist is None:
                    raise RuntimeError("you have no TIDAL playlist with that name")
                tracks = asyncio.run(tidal.get_all_playlist_tracks(playlist))
                result = download.download_playlist(playlist.name, tracks, folder)
                print(t.log(
                    f"{result.name}: {result.downloaded} downloaded, {result.existing} already there"
                    f"{f', {len(result.failed)} failed' if result.failed else ''} ({folder / 'flac'})"
                ))
                problems += bool(result.failed)
                if mp3:
                    source = download.playlist_folder(folder, playlist.name)
                    problems += bool(convert.convert_folder(source))
                if result.stopped:
                    print(t.error(result.stopped))
                    break
            except Exception as error:  # one playlist failing must not stop the others
                problems += 1
                print(t.error(f"{reference}: {error}"))
    finally:
        store.close()
    return problems


def run_download(args) -> int:
    if args.folder:
        config.save_download_folder(str(Path(args.folder).expanduser().absolute()))
    if args.login:
        download.forget_login()
    return 1 if download_all(
        auth.open_tidal(), args.playlists, config.download_folder(), mp3=args.mp3
    ) else 0


def run_convert(args) -> int:
    source = Path(args.source or Path(config.download_folder()) / "flac").expanduser().absolute()
    output = Path(args.output).expanduser().absolute() if args.output else None
    return 1 if convert.convert_folder(source, output) else 0


def main():
    args = _parser().parse_args()
    if args.command is None:
        from .tui import SpotidalApp  # only the screen needs Textual

        SpotidalApp().run()
        return
    try:
        run = {"sync": run_sync, "download": run_download, "convert": run_convert}[args.command]
        sys.exit(run(args))
    except KeyboardInterrupt:
        print("\n" + t.log("interrupted; run it again to continue"))
        sys.exit(130)
    except Exception as error:
        print(t.error(str(error)))
        sys.exit(1)


if __name__ == "__main__":
    main()
