"""`spotidal nightly`: an unattended catch-up run.

1. database  — pull each Spotify playlist into the library db (the db is the
               reference; nothing is re-downloaded from TIDAL for this)
2. tidal     — only for playlists whose membership changed or that still have
               tracks without a tidal id: forget the cached "not found" so those
               tracks are searched again, then sync the playlist to TIDAL
3. files     — reconcile disk against the db, then download what the db knows a
               tidal id for but has no file for

It never asks anything. Every playlist and every phase is isolated: an error is
logged (with its traceback in the log file), retried, and the run goes on. The
one thing it cannot do on its own is a TIDAL login that needs a person; then it
stops using TIDAL, finishes what it can without it, and says so in the summary.
"""
import os
import sqlite3
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

from ..model.helpers import td_downloader
from ..model.helpers.sync.request_utils import is_permanent_error
from ..model.helpers.td_downloader import InteractiveLoginRequired, TidalSessionStaleError

LOG_DIR = Path("~/.config/spotidal/logs").expanduser()
MAX_ATTEMPTS = 3
RETRY_DELAY_S = 60
MAX_DOWNLOAD_ROUNDS = 3


class NightlyLog:
    """Timestamped lines on the console and in a file; tracebacks go to the
    file only, so the console stays readable."""

    def __init__(self, path, out=print, clock=datetime.now):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._out = out
        self._clock = clock

    def _write(self, text):
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")

    def line(self, text):
        stamped = f"[{self._clock():%H:%M:%S}] {text}"
        self._out(stamped)
        self._write(stamped)

    def error(self, text, exception=None):
        self.line(f"ERROR {text}")
        if exception is not None:
            self._write("".join(traceback.format_exception(
                type(exception), exception, exception.__traceback__
            )))


def keep_awake():
    """Stop macOS from idle-sleeping for as long as this process lives."""
    if sys.platform != "darwin":
        return None
    try:
        return subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
    except Exception:
        return None


INCOMPLETE_BELOW = 0.9   # a TIDAL copy under 90 % of what the db expects is redone
MIN_KNOWN_FOR_ACCOUNT_CHECK = 5
MIN_ACCOUNT_OVERLAP = 0.5


def check_tidal_account(account_playlist_ids, known_playlist_ids,
                        current_user_id=None, accepted_user_id=None):
    """Is the logged-in TIDAL account the one this library was built from?
    `known_playlist_ids`: {tidal playlist id: name} the db mirrored earlier.
    `accepted_user_id`: an account the user explicitly accepted
    (`nightly --accept-account`), which passes without the playlist overlap.
    Returns (ok, message). With too few known playlists it cannot tell, and
    does not block."""
    if accepted_user_id and current_user_id and str(accepted_user_id) == str(current_user_id):
        return True, f"user {current_user_id} was accepted earlier with --accept-account"
    known = {str(k) for k in known_playlist_ids}
    found = known & {str(i) for i in account_playlist_ids}
    if len(known) < MIN_KNOWN_FOR_ACCOUNT_CHECK:
        return True, f"cannot tell: the db only knows {len(known)} TIDAL playlist(s)"
    share = len(found) / len(known)
    message = f"{len(found)} of the {len(known)} TIDAL playlists the db mirrored are in this account"
    return share >= MIN_ACCOUNT_OVERLAP, message


def missing_on_account(names, sizes, expected):
    """(absent, short): the playlists that are not on this TIDAL account at all,
    and those there with clearly fewer tracks than the db expects. `sizes`:
    {name: tracks on the account}; `expected`: {name: tracks the db expects}."""
    absent = [n for n in names if n not in sizes and expected.get(n)]
    short = [
        n for n in names
        if n in sizes and expected.get(n) and (sizes[n] or 0) < INCOMPLETE_BELOW * expected[n]
    ]
    return absent, short


def parse_subscription(data):
    """TIDAL's `users/<id>/subscription` answer -> (active, text). `active` is
    None when the answer does not say."""
    if not isinstance(data, dict):
        return None, "unknown"
    status = str(data.get("status") or "").upper()
    kind = (data.get("subscription") or {}).get("type") or "?"
    until = str(data.get("validUntil") or "")[:10]
    text = f"{status or 'unknown'} ({kind}{', until ' + until if until else ''})"
    if not status:
        return None, text
    return status == "ACTIVE", text


def tidal_subscription(td_session):
    """Read-only. (active, text) for the account this session belongs to."""
    try:
        response = td_session.request.request("GET", f"users/{td_session.user.id}/subscription")
        return parse_subscription(response.json())
    except Exception as error:
        return None, f"unknown ({type(error).__name__})"


class Nightly:
    def __init__(self, app, log, sleep=time.sleep, restore_since=None, tidal_playlists=None):
        self.app = app
        self.restore_since = restore_since
        # None: off. []: every TIDAL playlist the db does not know. [names]: those.
        self.tidal_playlists = tidal_playlists
        self._tidal_entries = {}
        self.log = log
        self._sleep = sleep
        self.tidal_blocked = False
        self.downloads_blocked = False
        self.failures = []  # (phase, what, error)

    # -- helpers ---------------------------------------------------------
    def _attempt(self, phase, what, action):
        """Run `action`, retrying transient failures. Returns True on success."""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                action()
                return True
            except KeyboardInterrupt:
                raise
            except InteractiveLoginRequired as error:
                self.tidal_blocked = True
                self.log.error(f"{phase}: {what}: {error}", error)
                self.failures.append((phase, what, str(error)))
                return False
            except TidalSessionStaleError as error:
                self.log.line(f"{phase}: {what}: TIDAL session is stale, refreshing")
                try:
                    refreshed = self.app.refresh_td_session()
                except InteractiveLoginRequired:
                    refreshed = False
                if not refreshed:
                    self.tidal_blocked = True
                    message = "TIDAL session could not be refreshed without a login"
                    self.log.error(f"{phase}: {what}: {message}", error)
                    self.failures.append((phase, what, message))
                    return False
            except SystemExit as error:
                # something deep down called sys.exit(); it must not end the run
                message = f"exit requested (code {error.code})"
                self.log.error(f"{phase}: {what}: {message}")
                self.failures.append((phase, what, message))
                return False
            except sqlite3.IntegrityError as error:
                # a constraint violation repeats identically; waiting cannot fix it
                message = f"{type(error).__name__}: {error} (database constraint, not retried)"
                self.log.error(f"{phase}: {what}: {message}", error)
                self.failures.append((phase, what, message))
                return False
            except Exception as error:
                if is_permanent_error(error):
                    message = (f"{type(error).__name__}: {error} "
                               "(permanent; the item is gone or no longer yours, not retried)")
                    self.log.error(f"{phase}: {what}: {message}", error)
                    self.failures.append((phase, what, message))
                    return False
                self.log.error(f"{phase}: {what}: {type(error).__name__}: {error}"
                               f" (attempt {attempt}/{MAX_ATTEMPTS})", error)
                if attempt == MAX_ATTEMPTS:
                    self.failures.append((phase, what, f"{type(error).__name__}: {error}"))
                    return False
                self._sleep(RETRY_DELAY_S * attempt)
        # only reachable when every attempt ended in a stale session
        self.failures.append((phase, what, "TIDAL session kept going stale"))
        return False

    def _files_needed(self, names):
        """What has to be downloaded: the playlists' tracks the db knows a tidal id
        for but has no file for, plus (with --restore-since) every track that lost
        its file since that day, whatever playlist it was in."""
        entries = dict(self.app.missing_file_entries(names))
        for tidal_id, entry in self.app.filter_still_missing(self._tidal_entries).items():
            entries.setdefault(tidal_id, entry)
        if self.restore_since:
            for tidal_id, entry in self.app.lost_file_entries(self.restore_since).items():
                entries.setdefault(tidal_id, entry)
        return entries

    # -- phases ----------------------------------------------------------
    def phase_database(self, names):
        self.log.line(f"1/3 database: pulling {len(names)} playlist(s) from Spotify")
        synced, diffs = [], {}
        for name in names:
            if self._attempt("database", name, lambda n=name: self._pull(n, synced, diffs)):
                continue
        changed = [n for n, d in diffs.items() if d.get("added") or d.get("removed")]
        self.log.line(
            f"database: {len(synced)}/{len(names)} playlist(s) synced, "
            f"{len(changed)} with membership changes"
        )
        return synced, diffs

    def _pull(self, name, synced, diffs):
        done = self.app.sync_playlists_from_spotify([name])
        if done:
            synced.extend(n for n in done if n not in synced)
            diffs.update(getattr(self.app, "last_playlist_diffs", {}) or {})

    def phase_tidal(self, synced, diffs, retry_not_found=True):
        unresolved = self.app.unresolved_tidal_by_playlist(synced)
        # what this TIDAL account actually has, from one listing for the whole phase
        with self.app.tidal_batch():
            sizes = self.app.tidal_playlist_sizes()
            expected = self.app.expected_tidal_counts(synced)
        absent, short = (set(x) for x in missing_on_account(synced, sizes, expected))
        targets = [
            name for name in synced
            if (diffs.get(name, {}).get("added") or diffs.get(name, {}).get("removed"))
            or (retry_not_found and unresolved.get(name))
            or name in absent or name in short
        ]
        self.log.line(
            f"2/3 tidal: {len(targets)} of {len(synced)} playlist(s) need work: "
            f"{len(absent)} not on this account yet, {len(short)} incomplete there, "
            f"{sum(len(v) for v in unresolved.values())} track(s) without a tidal id"
        )
        done = 0
        # one listing of the user's TIDAL playlists for the whole phase
        with self.app.tidal_batch():
            for index, name in enumerate(targets, 1):
                if self.tidal_blocked:
                    self.log.line("tidal: skipped, TIDAL needs a login")
                    break
                self.log.line(f"tidal {index}/{len(targets)}: {name}")
                if retry_not_found:
                    self.app.forget_tidal_failures(unresolved.get(name, []))
                ok = self._attempt("tidal", name, lambda n=name: self.app.sync([n]))
                if ok:
                    done += 1
                    self._attempt("tidal", f"{name} (original albums)",
                                  lambda: self.app.resolve_original_album_choices(auto=True))
                else:
                    # a half-finished playlist leaves the cached TIDAL objects stale
                    self.app.reset_tidal_playlist_cache()
        self.log.line(f"tidal: {done}/{len(targets)} playlist(s) synced")
        return done

    def phase_files(self, names):
        self.log.line("3/3 files: reconciling disk against the db")
        self._attempt("files", "reconcile", self.app.reconcile_library)
        if self.tidal_blocked:
            self.log.line("files: downloads skipped, TIDAL needs a login")
            return 0
        if self.tidal_playlists is not None and not self.tidal_blocked:
            self._attempt("files", "tidal playlists", self._read_tidal_playlists)
        entries = self._files_needed(names)
        self.log.line(f"files: {len(entries)} track(s) known on TIDAL but missing on disk")
        for round_number in range(1, MAX_DOWNLOAD_ROUNDS + 1):
            if not entries or self.tidal_blocked:
                break
            self.log.line(f"files: download round {round_number}/{MAX_DOWNLOAD_ROUNDS}")
            self._attempt("files", f"download round {round_number}",
                          lambda e=entries: self.app.download_missing_entries(e))
            if self.app.previews_detected():
                message = (
                    "downloads are coming back as 30 s previews: the TIDAL account in use "
                    "has no working subscription for downloads. Nothing was imported; "
                    "stopped downloading."
                )
                self.log.error(f"files: {message}")
                self.failures.append(("files", "download", message))
                self.downloads_blocked = True
                break
            remaining = self._files_needed(names)
            progress = len(entries) - len(remaining)
            self.log.line(f"files: {progress} downloaded, {len(remaining)} still missing")
            if progress == 0 and round_number >= 2:
                break  # nothing moves even after a session refresh: leave it
            if progress == 0:
                try:
                    if not self.app.refresh_td_session():
                        self.tidal_blocked = True
                except InteractiveLoginRequired:
                    self.tidal_blocked = True
            entries = remaining
        self._attempt("files", "reconcile after download", self.app.reconcile_library)
        return len(entries)

    def _read_tidal_playlists(self):
        names = list(self.tidal_playlists) or self.app.tidal_only_playlist_names()
        self.log.line(f"files: reading {len(names)} TIDAL playlist(s) the db does not follow")
        self._tidal_entries = self.app.tidal_playlist_entries(names)
        self.log.line(f"files: {len(self._tidal_entries)} track(s) of those are not on disk")

    # -- run -------------------------------------------------------------
    def run(self, names, retry_not_found=True, download=True, database_only=False, files_only=False):
        started = time.monotonic()
        self.log.line(f"nightly run on {len(names)} playlist(s); log: {self.log.path}")
        interrupted = False
        try:
            if files_only:
                # the db and the TIDAL playlists are already up to date (a run just did them):
                # go straight to reconciling the disk and downloading
                self.log.line("files only: skipping the Spotify and TIDAL phases")
                self.phase_files(names)
                return self.summary(names, started, False)
            synced, diffs = self.phase_database(names)
            if not database_only:
                self.phase_tidal(synced, diffs, retry_not_found)
                if download:
                    self.phase_files(synced)
        except KeyboardInterrupt:
            interrupted = True
            self.log.line("interrupted; progress so far is saved in the db")
        return self.summary(names, started, interrupted)

    def summary(self, names, started, interrupted):
        unresolved = self.app.unresolved_tidal_by_playlist(names)
        missing_files = self._files_needed(names)
        elapsed = int(time.monotonic() - started)
        self.log.line("")
        self.log.line(f"summary ({elapsed // 3600}h{elapsed % 3600 // 60:02d}m)")
        self.log.line(f"  tracks still without a tidal id : {sum(len(v) for v in unresolved.values())}")
        self.log.line(f"  tracks on TIDAL, missing on disk: {len(missing_files)}")
        if self.tidal_blocked:
            self.log.line("  TIDAL needed an interactive login: run spotidal, then run nightly again")
        for phase, what, error in self.failures:
            self.log.line(f"  FAILED {phase}: {what}: {error}")
        if not self.failures and not interrupted:
            self.log.line("  no errors")
        return {
            "failures": list(self.failures),
            "unresolved": sum(len(v) for v in unresolved.values()),
            "missing_files": len(missing_files),
            "tidal_blocked": self.tidal_blocked,
            "downloads_blocked": self.downloads_blocked,
            "interrupted": interrupted,
        }


def run_nightly_cli(controller, args):
    """Entry point for `spotidal nightly [--all] [--no-retry] [--no-download]
    [--check] [--force-account] [--accept-account] [--restore-since YYYY-MM-DD]
    [--tidal-only-playlists] [--tidal-playlist NAME ...]
    [--db-only] [--files-only] [--playlist NAME ...]`."""
    app = controller.app
    if not getattr(app, "_library", None):
        print("the library database is unavailable (is the external disk mounted?); nothing to do")
        return 2
    td_downloader.NONINTERACTIVE = True  # from here on, never wait for a person

    selected = list(controller.playlists.load())
    names = (
        controller.playlists.names()
        if "--all" in args or not selected
        else selected
    )
    only = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--playlist"]
    if only:
        unknown = [n for n in only if n not in names]
        if unknown:
            print(f"not among the playlists this run would sync: {unknown}")
            return 2
        names = only
    log = NightlyLog(LOG_DIR / f"nightly-{datetime.now():%Y%m%d-%H%M%S}.log")

    # which accounts is this about to write to?
    sessions = controller.model.sessions
    try:
        log.line(f"spotify user: {sessions['sp'].current_user()['id']}")
    except Exception as error:
        log.line(f"spotify user: unknown ({type(error).__name__})")
    try:
        from ..model.helpers.sync.playlists_handler import get_td_playlists_wrapper

        td = sessions["td"]
        account = get_td_playlists_wrapper(td)
        log.line(f"tidal user: {td.user.id} ({len(account)} playlists)")
        from ..model.helpers.type.file import Files

        saved = Files.SETTINGS.load() or {}
        ok, message = check_tidal_account(
            [p.id for p in account.values()], app._library.tidal_playlist_ids(),
            current_user_id=td.user.id, accepted_user_id=saved.get("tidalAccountId"),
        )
        log.line(f"tidal account check: {message}")
        sizes = {name: getattr(p, "num_tracks", None) for name, p in account.items()}
        absent_names, short_names = missing_on_account(
            names, sizes, app._library.expected_tidal_counts(names)
        )
        log.line(
            f"of the {len(names)} playlist(s) to sync: {len(absent_names)} are not on this "
            f"TIDAL account yet, {len(short_names)} are there but incomplete"
        )
        for label, group in (("not on the account", absent_names), ("incomplete", short_names)):
            if group:
                log.line(f"  {label}: " + ", ".join(sorted(group, key=str.casefold)))
        known = set(app._library.playlist_names())
        foreign = sorted((n for n in account if n not in known), key=str.casefold)
        log.line(f"{len(foreign)} playlist(s) on this TIDAL account are not followed by the db "
                 "(not yours on Spotify?); --tidal-only-playlists would keep their files complete")
        if foreign:
            log.line("  " + ", ".join(foreign))
        if "--accept-account" in args:
            saved["tidalAccountId"] = str(td.user.id)
            Files.SETTINGS.save(saved)
            log.line(f"TIDAL user {td.user.id} recorded as the account to use")
            ok = True
        downloader_user = td_downloader.tidekeeper_user_id()
        if downloader_user and str(downloader_user) != str(td.user.id):
            log.line(
                f"WARNING tidekeeper (the downloader) is logged in as TIDAL user {downloader_user}, "
                f"not {td.user.id}. Tokens are no longer copied between the two; downloads "
                "use the downloader's account."
            )
        else:
            log.line(f"tidekeeper user: {downloader_user or 'unknown'}")
        subscription_active, subscription_text = tidal_subscription(td)
        log.line(f"tidal subscription of {td.user.id}: {subscription_text}")
        if subscription_active is False:
            log.line("this account has no active subscription: downloads would fail, "
                     "so they are skipped (the database and playlist work still runs)")
        if not ok and "--force-account" not in args:
            log.line("this does not look like the TIDAL account used before; stopping "
                     "(--accept-account to use this one from now on, --force-account for this run only)")
            return 3
    except Exception as error:
        log.error(f"could not check the TIDAL account: {type(error).__name__}: {error}", error)
        return 3
    if "--check" in args:
        return 0
    keep_awake()
    restore_since = None
    if "--restore-since" in args:
        index = args.index("--restore-since")
        restore_since = args[index + 1] if index + 1 < len(args) else None
        if not restore_since:
            print("--restore-since needs a date, e.g. --restore-since 2026-10-08")
            return 2
    tidal_playlists = None
    explicit = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--tidal-playlist"]
    if explicit:
        tidal_playlists = explicit
    elif "--tidal-only-playlists" in args:
        tidal_playlists = []
    summary = Nightly(app, log, restore_since=restore_since, tidal_playlists=tidal_playlists).run(
        names,
        retry_not_found="--no-retry" not in args,
        download="--no-download" not in args and subscription_active is not False,
        database_only="--db-only" in args,
        files_only="--files-only" in args,
    )
    if summary["interrupted"]:
        return 130
    return 1 if summary["failures"] else 0
