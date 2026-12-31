"""TIDAL playlist -> <folder>/flac/<playlist>/<artist> - <title>.flac

The download itself is done by an external program, tidekeeper. It gets its own
profile (settings and login), so other uses of it on this machine are not touched,
and works in a temporary folder: a file only enters the library once checked."""
import atexit
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unicodedata
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, Queue

from . import config, convert, progress
from .text import Text as t

PROFILE = config.CONFIG_DIR / "tidekeeper"
SILENCE_LIMIT_S = 15 * 60  # it waits for logins and rate limits, but says so
PREVIEW_MAX_S = 45  # a TIDAL preview has ~30 s
PREVIEWS_TO_STOP = 3
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_LOGIN_RE = re.compile(r"(?:https?://)?link\.tidal\.com/\w+")
_running = set()
_quitting = threading.Event()


class PreviewError(RuntimeError):
    pass


class LoginError(RuntimeError):
    pass


@dataclass
class Result:
    name: str
    downloaded: int = 0
    existing: int = 0
    failed: list = field(default_factory=list)  # (label, reason)
    stopped: str = ""


@atexit.register
def _kill_running():
    _quitting.set()
    for process in list(_running):
        process.kill()


def _safe_name(text) -> str:
    """Usable as a file name also on exFAT/Windows disks."""
    text = unicodedata.normalize("NFC", text)
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", text).strip().strip(".").strip()
    while len(text.encode()) > 200:
        text = text[:-1]
    return text.strip() or "untitled"


def label(track) -> str:
    return f"{track.artist.name if track.artist else 'Unknown'} - {track.full_name or track.name}"


def file_names(tracks) -> dict:
    """{track id: file name without extension}. Tracks that would share a name
    (on a disk that ignores case, too) get their id added."""
    names = {track.id: _safe_name(label(track)) for track in tracks}
    count = {}
    for name in names.values():
        count[name.casefold()] = count.get(name.casefold(), 0) + 1
    return {
        id_: name if count[name.casefold()] == 1 else f"{name} [{id_}]"
        for id_, name in names.items()
    }


def playlist_folder(folder: Path, name) -> Path:
    return folder / "flac" / _safe_name(name)


def _prepare_profile():
    PROFILE.mkdir(parents=True, exist_ok=True, mode=0o700)
    settings = PROFILE / ".tidal-dl.json"
    try:
        saved = json.loads(settings.read_text())
    except (OSError, ValueError):
        saved = {}
    settings.write_text(json.dumps({
        **saved,
        "saveAsFlac": True, "saveCovers": False, "downloadVideos": False, "lyricFile": False,
        "checkExist": False, "showProgress": False, "showTrackInfo": False,
        # what is left out it reads as null, not as its default
        "language": 0, "multiThread": False, "downloadDelay": True, "includeEP": True,
        "saveAlbumInfo": False, "usePlaylistFolder": False,
        "albumFolderFormat": "album", "trackFileFormat": "{TrackID}",
    }))


def forget_login():
    """The next download asks for a TIDAL login again."""
    (PROFILE / ".tidal-dl.token.json").unlink(missing_ok=True)


def _run_tidekeeper(track_id, folder):
    """Returns the last error it printed, or None if it succeeded."""
    if _quitting.is_set():
        return "interrupted"
    process = subprocess.Popen(
        ["tidekeeper", "-c", str(PROFILE), "-o", str(folder),
         "-q", "Max", "--quality-priority", "Max,HiFi",  # lossless only
         "-l", f"https://tidal.com/browse/track/{track_id}"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace", env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    _running.add(process)
    lines = Queue()

    def read():
        for line in process.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=read, daemon=True).start()
    error, last_sign = "", time.monotonic()
    try:
        while True:
            try:
                line = lines.get(timeout=1)
            except Empty:
                if time.monotonic() - last_sign > SILENCE_LIMIT_S:
                    return "tidekeeper stopped responding"
                continue
            if line is None:
                break
            last_sign = time.monotonic()
            line = _ANSI_RE.sub("", line).strip()
            login = _LOGIN_RE.search(line)
            if login:
                url = login.group(0)
                url = url if url.startswith("http") else f"https://{url}"
                progress.write(t.log(f"downloads need their own TIDAL login (the account with the subscription): {url}"))
                webbrowser.open(url)
            elif "Too many requests" in line:
                progress.write(t.warning(line))
            elif "[ERR]" in line or "failed" in line.lower():
                error = line.replace("[ERR]", "").strip()
        return None if process.wait() == 0 else error or "tidekeeper failed"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdout.close()
        _running.discard(process)


def _check(path, track):
    """TIDAL can answer with something other than the whole track in FLAC."""
    if path.suffix.lower() != ".flac" or convert.codec(path) != "flac":
        raise RuntimeError("no FLAC version available")
    expected, seconds = track.duration, convert.audio_seconds(path)
    if not expected or seconds >= expected - max(3, 0.02 * expected):
        return
    if seconds <= PREVIEW_MAX_S:
        raise PreviewError(f"TIDAL sent a {seconds:.0f} s preview")
    raise RuntimeError(f"incomplete: {seconds:.0f} s of {expected} s")


def _download_track(track, target, workspace):
    with tempfile.TemporaryDirectory(dir=workspace) as folder:
        error = _run_tidekeeper(track.id, folder)
        audio = [
            path for path in Path(folder).rglob("*")
            if path.suffix.lower() in (".flac", ".m4a", ".mp4") and not path.name.startswith(".")
        ]
        if error and "login failed" in error.lower():
            raise LoginError("the TIDAL login for downloads was not completed")
        if error or len(audio) != 1:
            raise RuntimeError(error or "tidekeeper left no file")
        _check(audio[0], track)
        os.replace(audio[0], target)


def download_playlist(name, tracks, folder: Path) -> Result:
    """Download the tracks that are not in the folder yet."""
    if not shutil.which("tidekeeper"):
        raise RuntimeError("tidekeeper is needed to download (pipx install tidekeeper)")
    convert.require_ffmpeg()
    result = Result(name)
    tracks = list({track.id: track for track in tracks}.values())
    names = file_names(tracks)
    destination = playlist_folder(folder, name)
    destination.mkdir(parents=True, exist_ok=True)
    targets = {track.id: destination / f"{names[track.id]}.flac" for track in tracks}
    pending = [track for track in tracks if not targets[track.id].exists()]
    result.existing = len(tracks) - len(pending)
    if not pending:
        return result
    _prepare_profile()
    previews = 0
    # next to the library: the final move is then instantaneous, never a half copy
    with tempfile.TemporaryDirectory(prefix=".spotidal-", dir=folder) as workspace, \
            progress.bar(f"downloading '{name}'", len(pending)) as bar:
        for track in pending:
            try:
                if not track.available:
                    raise RuntimeError("not available on TIDAL")
                _download_track(track, targets[track.id], workspace)
                result.downloaded += 1
                previews = 0
                progress.write(t.grey(f"    {label(track)}"))
            except LoginError:
                raise  # every other track would ask again
            except (RuntimeError, OSError) as error:
                result.failed.append((label(track), str(error)))
                progress.write(t.error(f"{label(track)}: {error}"))
                previews += isinstance(error, PreviewError)
            bar.update(1)
            if previews >= PREVIEWS_TO_STOP:
                result.stopped = (
                    "TIDAL is sending 30 s previews: the account used for downloads has no active "
                    "subscription. To log in with another: spotidal download --login <playlist>"
                )
                break
    return result
