import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from spotidal.model.helpers import preview_guard

HAS_FFMPEG = shutil.which("ffmpeg") is not None


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg is needed to build the test files")
class TestPreviewGuard(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def make_flac(self, name, seconds):
        path = self.dir / name
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"anoisesrc=d={seconds}:c=pink",
             "-ac", "2", str(path)], check=True)
        return path

    def test_a_complete_file_is_not_truncated(self):
        self.assertFalse(preview_guard.is_truncated(self.make_flac("full.flac", 60)))

    def test_a_file_cut_short_but_with_the_full_header_is_truncated(self):
        path = self.make_flac("preview.flac", 60)
        data = path.read_bytes()
        path.write_bytes(data[: len(data) // 4])   # header still says 60 s
        self.assertGreater(preview_guard.header_seconds(path), 55)
        self.assertTrue(preview_guard.is_truncated(path))

    def test_short_tracks_are_never_flagged(self):
        path = self.make_flac("short.flac", 20)
        data = path.read_bytes()
        path.write_bytes(data[: len(data) // 4])
        self.assertFalse(preview_guard.is_truncated(path))

    def test_unreadable_files_are_not_flagged(self):
        junk = self.dir / "junk.flac"
        junk.write_bytes(b"not audio")
        self.assertFalse(preview_guard.is_truncated(junk))

    def test_quarantine_moves_the_file_and_never_overwrites(self):
        first = self.dir / "a" / "song.flac"
        first.parent.mkdir()
        first.write_bytes(b"1")
        quarantine = self.dir / "q"
        moved = preview_guard.quarantine(first, quarantine)
        self.assertFalse(first.exists())
        again = self.dir / "b" / "song.flac"
        again.parent.mkdir()
        again.write_bytes(b"2")
        moved_again = preview_guard.quarantine(again, quarantine)
        self.assertNotEqual(moved, moved_again)
        self.assertEqual(moved.read_bytes(), b"1")


if __name__ == "__main__":
    unittest.main()
