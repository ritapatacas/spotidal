"""With a fake tidekeeper, and the real ffmpeg when there is one."""
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from spotidal import convert, download

FAKE = '''#!{python}
import subprocess, sys
from pathlib import Path
a = sys.argv
out, id_ = Path(a[a.index("-o") + 1]), int(a[-1].rsplit("/", 1)[1])
if id_ == 7:
    print("\\033[91m[ERR] \\033[0mDL Track failed: gone"); sys.exit(1)
if id_ == 8:
    print("[ERR] Login failed.Operation timed out."); sys.exit(1)
(out / "album").mkdir(parents=True)
seconds, ext = {{5: (30, "flac"), 6: (100, "flac"), 9: (120, "m4a")}}.get(id_, (120, "flac"))
if 50 <= id_ < 60: seconds = 30
subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine", "-t", str(seconds),
                "-metadata", "title=T%d" % id_, str(out / "album" / ("%d.%s" % (id_, ext)))], check=True)
'''


def track(n, name=None, available=True):
    return SimpleNamespace(id=n, name=name or f"song {n}", full_name=None, duration=120,
                           available=available, artist=SimpleNamespace(name="A/B"))


class TestNames(unittest.TestCase):
    def test_names_are_safe_and_do_not_clash(self):
        names = download.file_names([track(1, "Some?"), track(2, "Same"), track(3, "SAME")])
        self.assertEqual(names, {1: "A-B - Some-", 2: "A-B - Same [2]", 3: "A-B - SAME [3]"})
        self.assertEqual(download._safe_name(" .. "), "untitled")
        self.assertEqual(download._safe_name("../x"), "-x")

    def test_mp3_folder(self):
        self.assertEqual(convert.mp3_folder_for(Path("/m/flac/House")), Path("/m/mp3/House"))
        self.assertEqual(convert.mp3_folder_for(Path("/m/other")), Path("/m/other/mp3"))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class TestDownload(unittest.TestCase):

    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        self.music = self.home / "music"
        program = self.home / "bin" / "tidekeeper"
        program.parent.mkdir()
        program.write_text(FAKE.format(python=sys.executable))
        program.chmod(program.stat().st_mode | stat.S_IXUSR)
        for patcher in (
            patch.object(download, "PROFILE", self.home / "profile"),
            patch.dict(os.environ, {"PATH": f"{program.parent}{os.pathsep}{os.environ['PATH']}"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def files(self, folder):
        return sorted(str(p.relative_to(self.music)) for p in (self.music / folder).rglob("*") if p.is_file())

    def test_only_whole_flac_files_enter_the_library(self):
        tracks = [track(1), track(1), track(5), track(6), track(7), track(9), track(10, available=False)]
        result = download.download_playlist("House: 1", tracks, self.music)
        self.assertEqual(self.files("flac"), ["flac/House- 1/A-B - song 1.flac"])
        self.assertEqual(result.downloaded, 1)
        reasons = [reason for _, reason in result.failed]
        self.assertIn("30 s preview", reasons[0])
        self.assertIn("incomplete: 100 s of 120 s", reasons[1])
        self.assertIn("gone", reasons[2])
        self.assertIn("no FLAC", reasons[3])
        self.assertIn("not available", reasons[4])
        self.assertEqual([p.name for p in self.music.iterdir()], ["flac"])  # nothing left behind
        again = download.download_playlist("House: 1", [track(1)], self.music)
        self.assertEqual((again.downloaded, again.existing), (0, 1))

    def test_previews_in_a_row_stop_it(self):
        result = download.download_playlist("x", [track(n) for n in range(50, 56)], self.music)
        self.assertEqual(len(result.failed), 3)
        self.assertIn("subscription", result.stopped)

    def test_a_login_that_was_not_done_stops_it(self):
        with self.assertRaises(download.LoginError):
            download.download_playlist("x", [track(8), track(1)], self.music)

    def test_convert_makes_only_the_missing_mp3s(self):
        download.download_playlist("x", [track(1), track(2)], self.music)
        broken = self.music / "flac" / "x" / "broken.flac"
        broken.write_bytes(b"no")
        (self.music / "flac" / "x" / "._A-B - song 1.flac").write_bytes(b"mac")
        self.assertEqual(convert.convert_folder(self.music / "flac"), 1)
        self.assertEqual(self.files("mp3"), ["mp3/x/A-B - song 1.mp3", "mp3/x/A-B - song 2.mp3"])
        mp3 = self.music / "mp3/x/A-B - song 1.mp3"
        self.assertEqual(convert.codec(mp3), "mp3")
        self.assertAlmostEqual(convert.audio_seconds(mp3), 120, delta=1)
        title = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=title:format=bit_rate",
                                "-of", "csv=p=0", str(mp3)], capture_output=True, text=True).stdout
        self.assertIn("T1", title)
        before = mp3.stat().st_mtime_ns
        broken.unlink()
        self.assertEqual(convert.convert_folder(self.music / "flac"), 0)
        self.assertEqual(mp3.stat().st_mtime_ns, before)


if __name__ == "__main__":
    unittest.main()
