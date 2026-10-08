import asyncio
import json
import re
import shutil
import subprocess
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import tidalapi
from mutagen.flac import FLAC
from mutagen.id3 import ID3
from tqdm import tqdm

from .helpers.td_downloader import (
    IncompleteDownloadError,
    PREVIEWS_DETECTED,
    PreviewDownloadError,
    DownloadCancelled, TidalSessionStaleError, refresh_tidekeeper_token,
    clean_tmp, _current_rate_limit_delay,
)
from .helpers.sync.playlists_handler import get_td_playlists_wrapper
from .helpers.tidalapi import get_all_playlist_tracks
from .helpers.type.file import Files
from .library import MusicLibrary, _first
from ..view.text import Text as t


# Known-good short TIDAL track used by the download doctor (verified absent
# from the library on Sep 2026); the downloaded file is verified end-to-end
# (disk, tags, db) and removed afterwards.
TEST_TRACK_ID = "128093416"
LOG_DIR = Path("~/.config/spotidal/logs").expanduser()
_ANSI_RE = re.compile(r"\033\[[0-9;]*m")


_MISSING_TRACKS_ANALYSIS_LOCK = threading.Lock()


class DoctorReport:
    def __init__(self, name):
        self.name = name
        self.started = datetime.now()
        self.start = time.monotonic()
        self.lines = [f"spotidal {name} doctor - {self.started.isoformat(timespec='seconds')}"]
        self.ok_count = 0
        self.warning_count = 0
        self.failed_count = 0

    def _record(self, rendered, kind):
        plain = _ANSI_RE.sub("", rendered)
        self.lines.append(plain)
        tqdm.write(rendered)

    def ok(self, text):
        self.ok_count += 1
        self._record(t.log(text), "ok")

    def info(self, text):
        self._record(t.log_grey(text), "info")

    def warn(self, text):
        self.warning_count += 1
        self._record(t.warning(text), "warn")

    def fail(self, text):
        self.failed_count += 1
        self._record(t.error(text), "fail")

    def step(self, text):
        self._record(f"\n{t.b(text)}", "step")

    @property
    def success(self):
        return self.failed_count == 0

    def finish(self):
        elapsed = time.monotonic() - self.start
        summary = (
            f"{self.name} doctor finished in {elapsed:.0f}s "
            f"({self.ok_count} ok, {self.warning_count} warnings, "
            f"{self.failed_count} failures)"
        )
        tqdm.write(t.log(summary) if self.success else t.error(summary))
        self.lines.append(summary)
        stamp = self.started.strftime("%Y%m%d-%H%M%S")
        slug = re.sub(r"[^a-z0-9]+", "-", self.name.casefold()).strip("-")
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            log_path = LOG_DIR / f"doctor-{slug}-{stamp}.log"
            log_path.write_text("\n".join(self.lines) + "\n", encoding="utf-8")
            tqdm.write(t.log_grey(f"report saved to {log_path}"))
        except OSError as error:
            tqdm.write(t.warning(f"unable to write doctor log: {error}"))
        return self.success


def _read_track_id(file_path):
    try:
        if file_path.suffix.lower() == ".flac":
            return _first(FLAC(file_path).tags or {}, "TRACK_ID")
        return _first(ID3(file_path), "TXXX:TRACK_ID")
    except Exception:
        return None


MP3_TARGET_BITRATE = 320_000
MP3_BITRATE_TOLERANCE = 24_000
MP3_DURATION_TOLERANCE = 1.5


def _ffprobe_stream_info(file_path):
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "a:0",
                "-show_entries", "stream=bit_rate:format=duration",
                "-of", "json",
                str(file_path),
            ],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, str(error)
    if result.returncode != 0:
        errors = result.stderr.strip().splitlines()
        return None, errors[-1] if errors else "ffprobe failed"
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        return None, f"unparsable ffprobe output: {error}"
    stream = (data.get("streams") or [{}])[0]
    duration = data.get("format", {}).get("duration")
    bit_rate = stream.get("bit_rate")
    return {
        "duration": float(duration) if duration else None,
        "bit_rate": int(bit_rate) if bit_rate else None,
    }, None


def _format_track_line(track):
    artists = ", ".join(
        getattr(a, "name", str(a)) for a in (getattr(track, "artists", None) or [])
    )
    album = getattr(getattr(track, "album", None), "name", "")
    title = getattr(track, "full_name", None) or getattr(track, "name", str(track))
    line = f"{title} - {artists}"
    return f"{line} [{album}]" if album else line


class Doctor:
    def __init__(self, model, settings, downloader):
        self._model = model
        self._settings = settings
        self._downloader = downloader
        self._library = None

    def _get_library(self):
        if not self._settings.get_database_enabled():
            return None
        if self._library is None:
            self._library = MusicLibrary(
                self._settings.get_download_dir(),
                self._settings.get_database_path(),
            )
        return self._library

    def _selection_names(self):
        raw = Files.SELECTION.load() or []
        if isinstance(raw, dict):
            raw = [raw]
        names = set()
        for item in raw:
            if isinstance(item, dict):
                name = item.get("name")
            elif item:
                name = str(item)
            else:
                name = None
            if name:
                names.add(name)
        return names

    def run_download_doctor(self):
        report = DoctorReport("download")
        td_session = (self._model.sessions or {}).get("td")

        report.step("tmp cleanup")
        try:
            removed_parts = clean_tmp(self._settings.get_download_dir())
            message = f"temporary download files cleaned ({removed_parts} parts folder(s) deleted)"
            library = self._get_library()
            if library:
                purged = library.purge_temp_artifacts()
                if purged["files"]:
                    message += (
                        f", {purged['files']} orphaned tmp track(s) purged from database"
                        f" ({purged['tracks']} track record(s) removed)"
                    )
            report.ok(message)
        except Exception as error:
            report.warn(f"tmp cleanup failed: {error}")

        report.step("tidekeeper")
        try:
            version = subprocess.run(
                ["tidekeeper", "--version"], capture_output=True, text=True
            )
            if version.returncode == 0:
                report.ok(f"tidekeeper available ({version.stdout.strip()})")
            else:
                report.fail("tidekeeper is not installed or not runnable")
        except FileNotFoundError:
            report.fail("tidekeeper binary not found in PATH")

        report.step("tidal access token")
        if td_session is None:
            report.fail("no TIDAL session available")
        else:
            try:
                if self._model.refresh_td_session():
                    report.ok("TIDAL access token refreshed")
                else:
                    report.fail("unable to refresh TIDAL access token")
            except Exception as error:
                report.fail(f"TIDAL token refresh error: {error}")
            try:
                if td_session.check_login():
                    report.ok("TIDAL login check passed")
                else:
                    report.fail("TIDAL session is not logged in")
            except Exception as error:
                report.fail(f"TIDAL login check error: {error}")
            try:
                if refresh_tidekeeper_token():
                    report.ok("tidekeeper token refreshed")
                else:
                    report.warn("tidekeeper token refresh was rejected")
            except Exception as error:
                report.warn(f"tidekeeper token refresh error: {error}")

        report.step("database")
        library = None
        try:
            library = self._get_library()
        except Exception as error:
            report.fail(f"database unavailable: {error}")
        if library is None:
            if self._library is None:
                report.fail("local database is disabled or unavailable")
        else:
            report.ok(
                f"database reachable ({self._settings.get_database_path()}, "
                f"{len(library.locations())} location(s))"
            )

        report.step(f"test download (track {TEST_TRACK_ID})")
        track = None
        if td_session is not None:
            try:
                track = td_session.track(TEST_TRACK_ID)
                report.ok(f"test track resolved on TIDAL: {_format_track_line(track)}")
            except Exception as error:
                report.fail(f"unable to resolve test track on TIDAL: {error}")
        if track is None:
            return report.finish()

        pre_existing = {}
        if library is not None:
            try:
                for row in library.file_details_for_tidal_id(TEST_TRACK_ID):
                    pre_existing[
                        (Path(row[7]).expanduser() / row[4]).resolve()
                    ] = row
            except Exception as error:
                report.fail(f"unable to query database for test track: {error}")

        files_to_check = []
        newly_downloaded = False
        if pre_existing:
            report.info(
                "test track already available locally; verifying existing files"
            )
            files_to_check = sorted(pre_existing)
        else:
            try:
                result = self._downloader.by_track_url(
                    f"https://tidal.com/track/{TEST_TRACK_ID}", return_titles=True
                )
            except TidalSessionStaleError:
                report.fail("TIDAL session is stale; aborting test download")
                return report.finish()
            except Exception as error:
                report.fail(f"test download raised: {error}")
                return report.finish()
            if not result:
                report.fail("test download failed (see tidekeeper output above)")
                return report.finish()
            completed_files = [Path(file_path) for file_path in result[0]]
            files_to_check = completed_files
            newly_downloaded = bool(completed_files)
            if completed_files:
                report.ok(
                    f"test track downloaded ({', '.join(f.name for f in completed_files)})"
                )
            else:
                report.info("tidekeeper reported the track was already on disk (skip)")

        for file_path in files_to_check:
            if not file_path.is_file():
                report.fail(f"downloaded file is gone: {file_path}")
                continue
            size = file_path.stat().st_size
            if size == 0:
                report.fail(f"downloaded file is empty: {file_path}")
            else:
                report.ok(f"file on disk: {file_path.name} ({size} bytes)")
            tag_track_id = _read_track_id(file_path)
            if tag_track_id:
                report.ok(f"TRACK_ID tag present: {tag_track_id}")
            else:
                report.warn(f"no TRACK_ID tag in {file_path.name}")

        if library is not None:
            report.step("database entries for the test track")
            try:
                rows = library.file_details_for_tidal_id(TEST_TRACK_ID)
            except Exception as error:
                report.fail(f"unable to query the files table: {error}")
                rows = []
            if not rows:
                report.fail("no entry in the files table for the test track")
            for track_row_id, title, artist, _, path, filename, missing_at, root in rows:
                absolute = Path(root).expanduser() / path
                if missing_at:
                    report.fail(f"files row is marked missing: {path}")
                elif not absolute.is_file():
                    report.fail(f"files row points to a missing path: {path}")
                else:
                    report.ok(f"files row matches disk entry: {path}")
                tag_track_id = _read_track_id(absolute) if absolute.is_file() else None
                if tag_track_id and tag_track_id != track_row_id:
                    report.fail(
                        f"TRACK_ID tag ({tag_track_id}) does not match files.track_id "
                        f"({track_row_id}) for {filename}"
                    )
                elif tag_track_id:
                    report.ok("TRACK_ID tag matches the files table entry")
                report.ok(
                    f"tracks entry linked to tidal_id {TEST_TRACK_ID}: "
                    f"{title} - {artist} (track_id={track_row_id})"
                )

            if newly_downloaded:
                report.step("cleanup")
                for file_path in files_to_check:
                    try:
                        file_path.unlink(missing_ok=True)
                    except OSError as error:
                        report.warn(f"unable to remove test file {file_path}: {error}")
                try:
                    purged = library.purge_tidal_track(TEST_TRACK_ID)
                    report.ok(
                        f"test artifacts removed ({purged['files']} files row(s), "
                        f"track row {'removed' if purged['track_removed'] else 'kept'})"
                    )
                except Exception as error:
                    report.warn(f"unable to remove test db rows: {error}")

        return report.finish()

    def run_playlists_doctor(self):
        report = DoctorReport("playlists")
        names = self._selection_names()
        report.info(f"{len(names)} selected playlist(s), using the local database cache")
        if not names:
            report.warn("no playlists are selected (utils > manage selected playlist)")
            return report.finish()

        library = None
        try:
            library = self._get_library()
        except Exception as error:
            report.fail(f"database unavailable: {error}")
        if library is None:
            report.fail("local database is disabled or unavailable")
            return report.finish()

        unsynced = 0
        totals = {"missing_in_db": 0, "unresolved_tidal_id": 0, "missing_files": 0}
        for name in sorted(names, key=str.casefold):
            try:
                audit = library.audit_playlist(name)
            except Exception as error:
                report.fail(f"{name}: audit failed ({error})")
                continue
            if not audit["synced"]:
                unsynced += 1
                report.warn(
                    f"{name}: not in database (run 'watch playlist files' "
                    f"or the missing tracks doctor)"
                )
                continue
            total = audit["total"] or 0
            membership = audit["membership"]
            matched = audit["matched"]
            unresolved = audit["missing_tidal_id"]
            no_files = audit["missing_files"]
            # Coverage is the number of TIDAL playlist ids matched to the
            # library, not the number of distinct local files: a single file
            # can cover several playlist entries (duplicate versions).
            coverage = matched if matched is not None else membership
            missing_in_db = max(0, total - coverage)
            totals["missing_in_db"] += missing_in_db
            totals["unresolved_tidal_id"] += len(unresolved)
            totals["missing_files"] += len(no_files)
            line = (
                f"{name}: {coverage} covered of {total}, "
                f"{missing_in_db} missing in db"
            )
            if unresolved:
                line += f", {len(unresolved)} without tidal_id"
            if no_files:
                line += f", {len(no_files)} file missing"
            if missing_in_db or unresolved or no_files:
                report.warn(line)
            else:
                report.ok(line)
            for _, title, artist in unresolved:
                report.info(f"  no tidal_id: {title} - {artist}")
            for _, title, artist in no_files:
                report.info(f"  file missing: {title} - {artist}")

        report.step("summary")
        report.info(f"playlists not synced to db: {unsynced}")
        report.info(f"total missing in db: {totals['missing_in_db']}")
        report.info(f"total tracks without tidal_id: {totals['unresolved_tidal_id']}")
        report.info(f"total tracks with missing file: {totals['missing_files']}")
        if totals["missing_in_db"]:
            report.info(
                "run the missing tracks doctor to resolve and download these tracks"
            )
        return report.finish()

    def run_missing_tracks_doctor(self, confirm=True, mode="find_and_download"):
        report = DoctorReport("missing tracks")
        td_session = (self._model.sessions or {}).get("td")
        if td_session is None:
            report.fail("no TIDAL session available")
            return report.finish()
        library = None
        try:
            library = self._get_library()
        except Exception as error:
            report.fail(f"database unavailable: {error}")
        if library is None:
            report.fail("local database is disabled or unavailable")
            return report.finish()

        if mode == "download":
            unique_tracks = self._load_missing_tracks_analysis(report)
            if unique_tracks is None:
                return report.finish()
        else:
            names = self._selection_names()
            report.info(f"checking {len(names)} selected playlist(s) against TIDAL")
            if not names:
                report.warn("no playlists are selected (utils > manage selected playlist)")
                return report.finish()
            try:
                td_playlists = get_td_playlists_wrapper(td_session)
            except Exception as error:
                report.fail(f"unable to fetch TIDAL playlists: {error}")
                return report.finish()
            unique_tracks = self._analyze_missing_tracks(report, td_playlists, library, names)
            self._save_missing_tracks_analysis(unique_tracks)
            if mode == "find":
                return report.finish()

        if not unique_tracks:
            report.info("no missing tracks to download")
            return report.finish()

        return self._download_missing_tracks(
            report, td_session, library, unique_tracks, confirm
        )

    def _analyze_missing_tracks(self, report, td_playlists, library, names):
        missing = []
        for name in tqdm(sorted(names, key=str.casefold),
                         desc=t.busy("analyzing playlists"), unit="playlist"):
            playlist = td_playlists.get(name)
            if playlist is None:
                report.warn(f"{name}: not found among your TIDAL playlists")
                continue
            try:
                tracks = asyncio.run(
                    get_all_playlist_tracks(
                        playlist, show_log=False, show_progress=False
                    )
                )
            except Exception as error:
                report.fail(f"{name}: unable to fetch tracks ({error})")
                continue
            try:
                match_map = library.available_track_id_map(tracks)
            except Exception as error:
                report.fail(f"{name}: unable to match against the db ({error})")
                continue
            missing_tracks = [
                track for track in tracks if str(track.id) not in match_map
            ]
            # Keep the cached membership used by the playlists doctor accurate,
            # so tracks downloaded after the last 'watch playlist files' run
            # (by this doctor or a concurrent instance) stop showing up as
            # "missing in db" until the next explicit refresh. Coverage counts
            # playlist entries, not unique ids (a duplicated track must not
            # count as a missing entry).
            try:
                library.save_playlist_membership(
                    name, str(playlist.id), len(tracks), match_map.values(),
                    matched_tracks=len(tracks) - len(missing_tracks),
                )
            except Exception:
                pass
            if missing_tracks:
                report.warn(
                    f"{name}: {len(missing_tracks)} of {len(tracks)} track(s) missing"
                )
                for track in missing_tracks:
                    report.info(f"  missing: {_format_track_line(track)}")
                    missing.append((name, track))
            else:
                report.ok(f"{name}: complete ({len(tracks)} tracks)")

        report.step("analysis")
        unique_tracks = {}
        for playlist_name, track in missing:
            entry = unique_tracks.setdefault(str(track.id), {
                "track": track,
                "label": _format_track_line(track),
                "name": getattr(track, "name", str(track)),
                "artist_name": getattr(getattr(track, "artist", None), "name", "") or ", ".join(
                    getattr(a, "name", "") for a in (getattr(track, "artists", None) or [])
                ),
                "playlists": [],
            })
            entry["playlists"].append(playlist_name)
        report.info(
            f"total missing tracks across selection: {len(missing)} "
            f"({len(unique_tracks)} unique)"
        )
        return unique_tracks

    def _save_missing_tracks_analysis(self, unique_tracks):
        try:
            Files.MISSING_TRACKS_ANALYSIS.save({
                "analyzed_at": datetime.now().isoformat(timespec="seconds"),
                "tracks": {
                    tidal_id: {
                        "label": entry["label"],
                        "name": entry["name"],
                        "artist_name": entry["artist_name"],
                        "playlists": entry["playlists"],
                    }
                    for tidal_id, entry in unique_tracks.items()
                },
            })
        except Exception:
            pass

    def _load_missing_tracks_analysis(self, report):
        data = Files.MISSING_TRACKS_ANALYSIS.load() or {}
        tracks = data.get("tracks") or {}
        if not tracks:
            report.warn(
                "no saved analysis found; run 'find missing tracks' "
                "(or 'find and download missing tracks') first"
            )
            return None
        analyzed_at = data.get("analyzed_at", "unknown time")
        tqdm.write("")
        report.info(t.right_align(
            f"using previous analysis from {analyzed_at} - {len(tracks)} tracks",
            f"@ {datetime.now():%H:%M}",
            prefix_len=3,  # report.info() prepends " _ " via log_grey
        ))
        return {
            tidal_id: {
                "track": None,
                "label": entry["label"],
                "name": entry.get("name", ""),
                "artist_name": entry.get("artist_name", ""),
                "playlists": entry["playlists"],
            }
            for tidal_id, entry in tracks.items()
        }

    def _prune_missing_tracks_analysis(self, resolved_ids):
        if not resolved_ids:
            return
        with _MISSING_TRACKS_ANALYSIS_LOCK:
            try:
                data = Files.MISSING_TRACKS_ANALYSIS.load() or {}
                tracks = data.get("tracks") or {}
                remaining = {
                    tidal_id: entry for tidal_id, entry in tracks.items()
                    if tidal_id not in resolved_ids
                }
                if len(remaining) == len(tracks):
                    return
                data["tracks"] = remaining
                Files.MISSING_TRACKS_ANALYSIS.save(data)
            except Exception:
                pass

    def _download_missing_tracks(self, report, td_session, library, unique_tracks, confirm):
        from InquirerPy import prompt as inquirer_prompt

        if confirm:
            answer = inquirer_prompt([{
                "type": "confirm",
                "name": "confirm",
                "message": f"attempt to download {len(unique_tracks)} missing track(s)?",
                "default": False,
            }])
            if not answer.get("confirm"):
                report.info("download attempts cancelled")
                return report.finish()

        report.info(f"delay between requests: {_current_rate_limit_delay():.1f}s")

        def indexed_files_rows(tidal_id):
            try:
                return [
                    row for row in library.file_details_for_tidal_id(tidal_id)
                    if not row[6]
                    and (Path(row[7]).expanduser() / row[4]).is_file()
                ]
            except Exception:
                return []

        # Split off tracks that are already indexed (e.g. downloaded since
        # the analysis was saved) before spinning up the thread pool, and
        # report them as one grouped block instead of a line per track.
        already_available = []
        pending = {}
        for tidal_id, entry in unique_tracks.items():
            if indexed_files_rows(tidal_id):
                already_available.append((tidal_id, entry))
            else:
                pending[tidal_id] = entry

        resolved_ids = {tidal_id for tidal_id, _ in already_available}
        if already_available:
            report.step("already available")
            for _, entry in already_available:
                report.info(f"  {entry['label']} ({', '.join(entry['playlists'])})")
            report.info(
                f"skipping {len(already_available)} track(s) - "
                f"{len(pending)} still missing"
            )
            # Prune immediately rather than waiting for the whole (possibly
            # hours-long) run to finish, so an interrupted/restarted run
            # doesn't leave the saved analysis stale.
            self._prune_missing_tracks_analysis(resolved_ids)

        downloaded = len(already_available)
        failures = []
        not_found = []
        stale_session = threading.Event()
        download_workers = 2

        def _stand_in_track(entry):
            artist = types.SimpleNamespace(name=entry.get("artist_name", ""))
            return types.SimpleNamespace(
                name=entry.get("name", ""), artist=artist, artists=[artist],
                album=None, full_name=None,
            )

        def _process_one(tidal_id, entry):
            label = f"{entry['label']} ({', '.join(entry['playlists'])})"
            if stale_session.is_set():
                return ("skipped", label)
            # A concurrent instance (watcher/other download) may have already
            # indexed the track since the analysis pass.
            if indexed_files_rows(tidal_id):
                return ("downloaded", label, "already available, skipping: {label}")
            try:
                result = self._downloader.by_track_url(
                    f"https://tidal.com/track/{tidal_id}", return_titles=True
                )
            except TidalSessionStaleError:
                stale_session.set()
                return ("stale", label)
            except DownloadCancelled:
                stale_session.set()
                return ("cancelled", label)
            except PreviewDownloadError as error:
                if PREVIEWS_DETECTED.is_set():     # three in a row: the account, not this track
                    stale_session.set()
                    return ("preview", label, str(error))
                return ("failure", label, str(error))
            except IncompleteDownloadError as error:
                return ("failure", label, str(error))
            except Exception as error:
                return ("failure", label, f"download error: {error}")
            if not result:
                # tidekeeper reported a failure, but the file may still be on
                # disk and indexed (e.g. matched by a concurrent importer).
                if indexed_files_rows(tidal_id):
                    return (
                        "downloaded", label,
                        "tidekeeper failed but track is already indexed: {label}",
                    )
                elif not self._track_exists_on_tidal(td_session, tidal_id):
                    return ("not_found", label, entry.get("track") or _stand_in_track(entry))
                else:
                    return ("failure", label, "tidekeeper download failed")
            healthy = indexed_files_rows(tidal_id)
            if not healthy:
                try:
                    rows = library.file_details_for_tidal_id(tidal_id)
                except Exception as error:
                    return ("failure", label, f"db verification error: {error}")
                if rows:
                    return ("failure", label, "indexed but marked missing in the db")
                return (
                    "failure", label,
                    "no files table entry after download (import failed)",
                )
            track_row_id = healthy[0][0]
            tag_track_id = _read_track_id(Path(healthy[0][7]).expanduser() / healthy[0][4])
            if tag_track_id and tag_track_id != track_row_id:
                return (
                    "failure", label,
                    f"TRACK_ID tag {tag_track_id} != track_id {track_row_id}",
                )
            return ("downloaded", label, None)

        # A live \r-redrawn bar fights with the worker threads' own
        # tqdm.write() calls (access token, "Too many requests",
        # conversions, ...) no matter how the two are synchronized, because
        # a bar redraw and a plain log line are fundamentally different
        # things sharing one terminal line. Simpler and reliable: no bar,
        # just a plain snapshot line printed to scrollback per track.
        total = len(pending)
        count_width = len(str(total))
        start = time.monotonic()
        progress_lock = threading.Lock()
        n_done = 0

        def _format_elapsed(seconds):
            minutes, secs = divmod(int(seconds), 60)
            hours, minutes = divmod(minutes, 60)
            return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"

        def _report_progress():
            nonlocal n_done
            with progress_lock:
                n_done += 1
                n = n_done
            elapsed = time.monotonic() - start
            left = total - n
            pct = 100 * n / total if total else 100
            rate = elapsed / n if n else 0
            body = (
                f" .. downloading  -  {pct:3.0f}%  -  {n:>{count_width}}/{total} "
                f"- {left:>{count_width}} left  -  {rate:.0f}s/t"
            )
            tail = f"[{_format_elapsed(elapsed)}] @ {datetime.now():%H:%M}"
            report.info(t.right_align(body, tail, prefix_len=3))  # " _ " from log_grey

        with ThreadPoolExecutor(max_workers=download_workers) as executor:
            futures = {
                executor.submit(_process_one, tidal_id, entry): tidal_id
                for tidal_id, entry in pending.items()
            }
            for future in as_completed(futures):
                tidal_id = futures[future]
                outcome = future.result()
                kind, label, *rest = outcome
                if kind == "downloaded":
                    downloaded += 1
                    resolved_ids.add(tidal_id)
                    # Prune per track (not just at the very end) so a run
                    # that gets interrupted partway still leaves the saved
                    # analysis reflecting what was actually resolved.
                    self._prune_missing_tracks_analysis({tidal_id})
                    if rest and rest[0]:
                        report.info(rest[0].format(label=label))
                elif kind == "not_found":
                    not_found.append((label, rest[0]))
                elif kind == "failure":
                    failures.append((label, rest[0]))
                elif kind == "preview":
                    failures.append((label, rest[0]))
                    report.fail(f"{rest[0]}; aborting downloads")
                elif kind == "stale":
                    report.fail("TIDAL session is stale; aborting downloads")
                elif kind == "cancelled":
                    report.info("download cancelled by user; aborting remaining downloads")
                # "skipped" tracks (queued after a stale session was detected)
                # are silently dropped from the counts, same as never attempted.
                _report_progress()

        report.step("download results")
        report.info(
            f"successfully downloaded and indexed: {downloaded}/{len(unique_tracks)}"
        )
        if not_found:
            report.warn(f"tracks not found/available on TIDAL: {len(not_found)}")
            for label, _ in not_found:
                report.info(f"  unavailable: {label}")
        for label, reason in failures:
            report.fail(f"{label}: {reason}")

        if not_found and confirm:
            answer = inquirer_prompt([{
                "type": "confirm",
                "name": "confirm",
                "message": f"do you want to manually search these {len(not_found)} track(s)?",
                "default": True,
            }])
            if answer.get("confirm"):
                resolved = 0
                for label, track in not_found:
                    status, detail = self._manual_search_track(
                        td_session, library, label, track, indexed_files_rows
                    )
                    if status == "resolved":
                        resolved += 1
                        downloaded += 1
                        report.ok(f"manually resolved: {label} -> {detail}")
                    elif status == "skipped":
                        report.info(f"skipped: {label}")
                    else:
                        report.fail(f"manual search failed: {label}: {detail}")
                report.info(
                    f"manually resolved {resolved}/{len(not_found)} "
                    f"unavailable track(s)"
                )
            else:
                report.info("manual search skipped")

        return report.finish()

    def _track_exists_on_tidal(self, td_session, tidal_id):
        try:
            return bool(td_session.track(str(tidal_id)))
        except Exception:
            return False

    def _manual_search_track(self, td_session, library, label, track, indexed_files_rows):
        from InquirerPy import prompt as inquirer_prompt

        query = (
            f"{track.name} "
            f"{getattr(getattr(track, 'artist', None), 'name', '')}"
        ).strip()
        try:
            results = td_session.search(query, models=[tidalapi.media.Track])
        except Exception as error:
            return "failed", f"search error: {error}"
        candidates = (results or {}).get("tracks") or []
        if not candidates:
            return "failed", f"no search results for '{query}'"

        def duration(candidate):
            seconds = getattr(candidate, "duration", None)
            return f" ({seconds // 60}:{seconds % 60:02d})" if seconds else ""

        choice_lines = [
            f"{_format_track_line(candidate)}{duration(candidate)} "
            f"[tidal id {candidate.id}]"
            for candidate in candidates[:15]
        ]
        choice_lines.append("skip this track")
        answer = inquirer_prompt([{
            "type": "list",
            "name": "choice",
            "message": f"choose a TIDAL match for '{label}':",
            "choices": choice_lines,
        }])
        chosen = answer.get("choice")
        if chosen is None or chosen == "skip this track":
            return "skipped", None
        candidate = candidates[choice_lines.index(chosen)]
        candidate_id = str(candidate.id)
        if candidate_id == str(track.id):
            return "failed", "selected track is the same unavailable id"

        try:
            result = self._downloader.by_track_url(
                f"https://tidal.com/track/{candidate_id}", return_titles=True
            )
        except TidalSessionStaleError:
            return "failed", "TIDAL session is stale"
        except Exception as error:
            return "failed", f"download error: {error}"
        rows = indexed_files_rows(candidate_id)
        if not rows:
            return "failed", (
                "selected match did not produce an indexed file"
                + ("" if result else " (download failed)")
            )
        try:
            # The playlist still references the removed track id; repoint the
            # local file's track record to it so future runs treat it as the
            # official substitute instead of reporting it missing forever.
            library.set_tidal_id(rows[0][0], track.id)
        except Exception as error:
            return "failed", f"downloaded but could not relink track row: {error}"
        return "resolved", f"{_format_track_line(candidate)} [tidal id {candidate_id}]"

    def run_mp3_quality_doctor(self):
        report = DoctorReport("mp3 quality")
        if not shutil.which("ffprobe"):
            report.fail(
                "ffprobe not found; install ffmpeg (includes ffprobe) to check mp3 quality"
            )
            return report.finish()

        flac_dir = Path(self._settings.get_flac_dir())
        mp3_dir = Path(self._settings.get_mp3_dir())
        if not mp3_dir.is_dir():
            report.fail(f"mp3 directory not found: {mp3_dir}")
            return report.finish()

        report.step("scanning mp3 files")
        mp3_files = sorted(
            path for path in mp3_dir.rglob("*.mp3")
            if not path.name.startswith("._")
        )
        report.info(f"{len(mp3_files)} mp3 file(s) found under {mp3_dir}")
        if not mp3_files:
            return report.finish()

        checked = 0
        for mp3_file in tqdm(
            mp3_files, desc=t.busy("checking mp3 quality"), unit="file"
        ):
            relative = mp3_file.relative_to(mp3_dir)
            flac_file = flac_dir / relative.with_suffix(".flac")

            info, error = _ffprobe_stream_info(mp3_file)
            if info is None:
                report.fail(f"{relative}: unreadable/corrupted ({error})")
                continue
            checked += 1

            bit_rate = info["bit_rate"]
            if bit_rate is None:
                report.warn(f"{relative}: could not determine bitrate")
            elif abs(bit_rate - MP3_TARGET_BITRATE) > MP3_BITRATE_TOLERANCE:
                report.warn(
                    f"{relative}: bitrate {bit_rate // 1000}kbps deviates "
                    f"from expected 320kbps"
                )
            else:
                report.ok(f"{relative}: bitrate {bit_rate // 1000}kbps")

            if not flac_file.is_file():
                report.warn(f"{relative}: no matching source flac at {flac_file}")
                continue

            flac_info, flac_error = _ffprobe_stream_info(flac_file)
            if (
                flac_info is None
                or flac_info["duration"] is None
                or info["duration"] is None
            ):
                report.warn(
                    f"{relative}: unable to compare duration against source "
                    f"flac ({flac_error or 'no duration'})"
                )
                continue
            drift = abs(flac_info["duration"] - info["duration"])
            if drift > MP3_DURATION_TOLERANCE:
                report.fail(
                    f"{relative}: duration mismatch vs flac "
                    f"({info['duration']:.1f}s vs {flac_info['duration']:.1f}s)"
                )
            else:
                report.ok(
                    f"{relative}: duration matches source flac "
                    f"({info['duration']:.1f}s)"
                )

        report.step("summary")
        report.info(f"{checked}/{len(mp3_files)} file(s) readable by ffprobe")
        return report.finish()

    def run_all(self):
        results = []
        for runner in (
            self.run_download_doctor,
            self.run_playlists_doctor,
            self.run_missing_tracks_doctor,
            self.run_mp3_quality_doctor,
        ):
            results.append(runner())
        return all(results)
