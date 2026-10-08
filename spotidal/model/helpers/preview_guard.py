"""Detect TIDAL previews that were saved as if they were the track.

A TIDAL account without a working subscription gets ~30 s previews. The
downloader saves them as ordinary files whose header (STREAMINFO) still says
the full length, so the duration in the tags/db looks fine while only the first
30 seconds of audio exist. The only reliable test is to try to decode the end of
the file.
"""
import re
import shutil
import subprocess
from pathlib import Path

from mutagen import File as MutagenFile

QUARANTINE_DIR = Path("~/.config/spotidal/previews").expanduser()
# A preview is ~30 s; below this a file cannot be told apart from a short track.
MIN_HEADER_SECONDS = 40
TAIL_PROBE_SECONDS = 3
_TIME_RE = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")


def header_seconds(path):
    try:
        info = MutagenFile(str(path)).info
        return float(info.length)
    except Exception:
        return None


def decodable_seconds_near_end(path, header, probe=TAIL_PROBE_SECONDS):
    """How much audio can be decoded from a short window just before the length
    the header claims. None when nothing decodes (or ffmpeg is unavailable)."""
    try:
        run = subprocess.run(
            ["ffmpeg", "-hide_banner", "-v", "error", "-stats",
             "-ss", f"{max(header - probe, 0):.2f}", "-i", str(path),
             "-t", "2", "-f", "null", "-"],
            capture_output=True, text=True, timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    times = _TIME_RE.findall((run.stderr or "").replace("\r", "\n"))
    if not times:
        return 0.0
    hours, minutes, seconds = times[-1]
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def is_truncated(path):
    """True if the file claims to be longer than the audio it actually holds."""
    header = header_seconds(path)
    if not header or header < MIN_HEADER_SECONDS:
        return False
    if not shutil.which("ffmpeg"):
        return False
    decoded = decodable_seconds_near_end(path, header)
    return decoded is not None and decoded < 1.0


def quarantine(path, destination=QUARANTINE_DIR):
    """Move a file out of the library tree (to a folder nothing scans)."""
    path = Path(path)
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    target = destination / path.name
    counter = 1
    while target.exists():
        target = destination / f"{path.stem} ({counter}){path.suffix}"
        counter += 1
    shutil.move(str(path), str(target))
    return target
