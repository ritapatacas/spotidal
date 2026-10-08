import tempfile
import unittest
from pathlib import Path

from spotidal.model.helpers import td_downloader as td
from spotidal.model.normalize_audio import BACKUP_DIR_NAME, CONVERTIBLE_EXTENSIONS


def old_flac_files(root):
    """The implementation this replaced (kept as the reference)."""
    root = Path(root)
    return {p for p in root.rglob("*.flac")
            if not p.name.startswith("._") and ".tmp." not in p.name and ".part" not in p.name}


def old_stray_audio_files(root):
    root = Path(root)
    return {p for ext in CONVERTIBLE_EXTENSIONS for p in root.rglob(f"*{ext}")
            if not p.name.startswith("._") and ".tmp." not in p.name
            and BACKUP_DIR_NAME not in p.relative_to(root).parts}


class TestScanAudio(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        for name in [
            "Artist/Album/01 - A - One.flac", "Artist/Album/02 - A - Two.flac", "Other/Deep/er/03 - O - Three.flac",
            "Artist/Album/._01 - A - One.flac",                  # macOS resource fork
            "Artist/Album/04 - A - Four.flac.tmp.123",           # tidekeeper temp file (not .flac)
            "Artist/Album/05 - A - Five.tmp.9.flac",             # temp name that ends in .flac
            "Artist/Album/06 - A - Six.flac.part",               # partial
            "Artist/Album/07 - A - Seven.m4a", "Other/Deep/08 - O - Eight.wav", "Other/09.ogg",
            "Other/10.mp3", "Artist/cover.jpg",
            f"{BACKUP_DIR_NAME}/Artist/Album/old.m4a",           # archived original
            f"{BACKUP_DIR_NAME}/x.flac",
        ]:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")

    def test_flac_files_match_the_old_implementation_outside_the_backup_folder(self):
        old = {p for p in old_flac_files(self.root) if BACKUP_DIR_NAME not in p.relative_to(self.root).parts}
        self.assertEqual(td._scan_audio(self.root)[0], old)

    def test_stray_files_match_the_old_implementation(self):
        self.assertEqual(td._scan_audio(self.root)[1], old_stray_audio_files(self.root))

    def test_what_it_finds(self):
        flac, stray = td._scan_audio(self.root)
        self.assertEqual(sorted(p.name for p in flac), ["01 - A - One.flac", "02 - A - Two.flac", "03 - O - Three.flac"])
        self.assertEqual(sorted(p.name for p in stray), ["07 - A - Seven.m4a", "08 - O - Eight.wav", "09.ogg"])

    def test_a_missing_folder_is_empty(self):
        self.assertEqual(td._scan_audio(self.root / "nope"), (set(), set()))

    def test_the_old_entry_points_still_work(self):
        self.assertEqual(td._flac_files(self.root), td._scan_audio(self.root)[0])
        self.assertEqual(td._stray_audio_files(self.root), td._scan_audio(self.root)[1])

    def test_partial_folders_are_found(self):
        (self.root / "Artist" / "x.part.parts").mkdir()
        (self.root / "Artist" / "y.part.parts").write_bytes(b"x")
        self.assertEqual(sorted(p.name for p in td._find_partials(self.root)), ["x.part.parts", "y.part.parts"])


if __name__ == "__main__":
    unittest.main()
