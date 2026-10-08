import importlib.util
import tempfile
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "find_previews", Path(__file__).resolve().parent.parent / "scripts" / "find_preview_files.py"
)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)


class TestHelpers(unittest.TestCase):

    def test_mp3_sits_in_the_mirrored_folder(self):
        self.assertEqual(
            script.mp3_counterpart("/m/dir/flac/Artist/Album/01 - Song.flac", "/m/dir/flac", "/m/dir/mp3"),
            Path("/m/dir/mp3/Artist/Album/01 - Song.mp3"),
        )

    def test_move_keeps_the_folder_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "flac"
            song = root / "Artist" / "Album" / "01.flac"
            song.parent.mkdir(parents=True)
            song.write_bytes(b"x")
            target = script.move_preserving_layout(song, root, Path(tmp) / "_previews" / "flac")
            self.assertEqual(target, Path(tmp) / "_previews" / "flac" / "Artist" / "Album" / "01.flac")
            self.assertTrue(target.is_file())
            self.assertFalse(song.exists())

    def test_only_existing_truncated_files_are_picked(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad, good = Path(tmp) / "bad.flac", Path(tmp) / "good.flac"
            bad.write_bytes(b"1")
            good.write_bytes(b"2")
            rows = [(1, str(bad), "d"), (2, str(good), "d"), (3, str(Path(tmp) / "gone.flac"), "d")]
            found = script.find_previews(rows, lambda path: path.endswith("bad.flac"))
            self.assertEqual([r[0] for r in found], [1])


if __name__ == "__main__":
    unittest.main()
