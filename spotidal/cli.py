import argparse
import sys

from . import auth, config, spotify
from .search import describe
from .store import Store
from .sync import sync_playlist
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


def main():
    args = _parser().parse_args()
    if args.command is None:
        from .tui import SpotidalApp  # only the screen needs Textual

        SpotidalApp().run()
        return
    try:
        sys.exit(run_sync(args))
    except KeyboardInterrupt:
        print("\n" + t.log("interrupted; run it again to continue"))
        sys.exit(130)
    except Exception as error:
        print(t.error(str(error)))
        sys.exit(1)


if __name__ == "__main__":
    main()
