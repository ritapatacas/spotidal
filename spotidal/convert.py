"""FLAC to MP3 (320 kbps, with tags and cover), and what ffmpeg can tell about a file."""
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import progress
from .text import Text as t

WORKERS = 4


def require_ffmpeg():
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("ffmpeg is needed for this (macOS: brew install ffmpeg)")


def _run(*command):
    # -nostdin/DEVNULL: ffmpeg would otherwise read the keys typed in the screen
    return subprocess.run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL)


def codec(path) -> str:
    return _run(
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(path),
    ).stdout.strip().strip(",")


def audio_seconds(path) -> float:
    """How much audio the file really holds: a full decode, because the header of
    a cut file or a preview still claims the whole length."""
    output = _run(
        "ffmpeg", "-nostdin", "-v", "error", "-nostats", "-progress", "pipe:1",
        "-i", str(path), "-map", "0:a:0", "-f", "null", "-",
    ).stdout
    times = re.findall(r"^out_time_us=(\d+)", output, re.MULTILINE)
    return int(times[-1]) / 1_000_000 if times else 0.0


def to_mp3(flac: Path, mp3: Path):
    mp3.parent.mkdir(parents=True, exist_ok=True)
    unfinished = mp3.with_name(f".{mp3.stem}.part.mp3")
    try:
        done = _run(
            "ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(flac),
            "-map", "0:a:0", "-map", "0:v?", "-map_metadata", "0",
            "-c:a", "libmp3lame", "-b:a", "320k", "-c:v", "copy", "-id3v2_version", "3",
            str(unfinished),
        )
        if done.returncode:
            lines = done.stderr.strip().splitlines()
            raise RuntimeError(lines[-1] if lines else "ffmpeg failed")
        os.replace(unfinished, mp3)
    finally:
        unfinished.unlink(missing_ok=True)


def mp3_folder_for(source: Path) -> Path:
    """.../flac/x -> .../mp3/x; for a folder outside a `flac` one, a `mp3` inside it."""
    parts = list(source.parts)
    for index in range(len(parts) - 1, -1, -1):
        if parts[index].lower() == "flac":
            parts[index] = "mp3"
            return Path(*parts)
    return source / "mp3"


def convert_folder(source: Path, destination: Path | None = None) -> int:
    """Convert every FLAC under `source` that has no MP3 yet. Returns how many failed."""
    require_ffmpeg()
    if not source.is_dir():
        raise RuntimeError(f"no such folder: {source}")
    destination = destination or mp3_folder_for(source)
    flacs = sorted(
        path for path in source.rglob("*")
        if path.suffix.lower() == ".flac"
        and not any(part.startswith(".") for part in path.relative_to(source).parts)
    )
    pending = [
        (flac, mp3) for flac in flacs
        if not (mp3 := (destination / flac.relative_to(source)).with_suffix(".mp3")).exists()
    ]
    failed = 0
    if pending:
        with progress.bar("converting to mp3", len(pending)) as bar, ThreadPoolExecutor(WORKERS) as pool:
            jobs = [(flac, pool.submit(to_mp3, flac, mp3)) for flac, mp3 in pending]
            try:
                for flac, job in jobs:
                    try:
                        job.result()
                    except Exception as error:
                        failed += 1
                        progress.write(t.error(f"{flac.name}: {error}"))
                    bar.update(1)
            except BaseException:  # interrupted: do not start the rest
                pool.shutdown(wait=False, cancel_futures=True)
                raise
    print(t.log(
        f"mp3: {len(pending) - failed} converted, {len(flacs) - len(pending)} already there"
        f"{f', {failed} failed' if failed else ''} ({destination})"
    ))
    return failed
