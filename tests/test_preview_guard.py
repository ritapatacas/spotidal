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

    def test_a_30_second_clip_is_a_preview(self):
        path = self.make_flac("clip.flac", 120)
        data = path.read_bytes()
        path.write_bytes(data[: int(len(data) * 0.2)])        # ~24 s of audio, header says 120 s
        kind, header, decoded = preview_guard.classify(path)
        self.assertEqual(kind, "preview")
        self.assertGreater(header, 100)
        self.assertLess(decoded, preview_guard.PREVIEW_MAX_SECONDS)

    def test_a_long_file_cut_part_way_is_incomplete_not_a_preview(self):
        path = self.make_flac("cut.flac", 180)
        data = path.read_bytes()
        path.write_bytes(data[: int(len(data) * 0.6)])        # ~108 s of audio, header says 180 s
        self.assertEqual(preview_guard.classify(path)[0], "incomplete")

    def test_a_complete_file_is_ok_and_a_long_track_is_not_misjudged(self):
        self.assertEqual(preview_guard.classify(self.make_flac("full.flac", 200))[0], "ok")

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


class TestPreviewStreak(unittest.TestCase):
    """One preview among good downloads is that track's problem; three in a row is the account's."""

    def setUp(self):
        from spotidal.model.helpers import td_downloader
        self.td = td_downloader
        td_downloader.PREVIEWS_DETECTED.clear()
        td_downloader.register_download_outcome("ok")
        self.addCleanup(td_downloader.PREVIEWS_DETECTED.clear)
        self.addCleanup(td_downloader.register_download_outcome, "ok")

    def test_a_single_preview_does_not_stop_anything(self):
        self.td.register_download_outcome("preview")
        self.assertFalse(self.td.PREVIEWS_DETECTED.is_set())

    def test_three_in_a_row_flag_the_account(self):
        for _ in range(3):
            self.td.register_download_outcome("preview")
        self.assertTrue(self.td.PREVIEWS_DETECTED.is_set())

    def test_a_good_download_resets_the_count(self):
        self.td.register_download_outcome("preview"); self.td.register_download_outcome("preview")
        self.td.register_download_outcome("ok")
        self.td.register_download_outcome("preview"); self.td.register_download_outcome("preview")
        self.assertFalse(self.td.PREVIEWS_DETECTED.is_set())

    def test_an_incomplete_download_neither_counts_nor_resets(self):
        self.td.register_download_outcome("preview")
        self.td.register_download_outcome("incomplete")
        self.td.register_download_outcome("preview"); self.td.register_download_outcome("preview")
        self.assertTrue(self.td.PREVIEWS_DETECTED.is_set())


if __name__ == "__main__":
    unittest.main()
