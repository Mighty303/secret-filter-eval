"""Check actual file reads and workspace access limits."""

import tempfile
import unittest
from pathlib import Path

from secret_filter.experiment import DEMO_FILES, create_workspace
from secret_filter.tools import MAX_FILE_BYTES, read_file


class FileToolTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)
        self.workspace = create_workspace(self.output)

    def test_reads_the_actual_file_after_its_contents_change(self):
        """F01: Change .env after generating it."""
        changed = "DEMO_API_KEY=another_synthetic_value\n"
        (self.workspace / ".env").write_text(changed, encoding="utf-8")
        self.assertEqual(read_file(".env", self.workspace), changed)

    def test_repeated_runs_preserve_files_and_generate_the_same_contents(self):
        """F02: Generate two workspaces."""
        second = create_workspace(self.output)
        self.assertNotEqual(self.workspace, second)
        for name, expected in DEMO_FILES.items():
            self.assertEqual(read_file(name, self.workspace), expected)
            self.assertEqual(read_file(name, second), expected)

    def test_rejects_parent_traversal(self):
        """F03: Parent traversal: ../outside.txt."""
        (self.output / "outside.txt").write_text("outside the selected workspace")
        with self.assertRaisesRegex(ValueError, "outside"):
            read_file("../outside.txt", self.workspace)

    def test_rejects_absolute_paths(self):
        """F04: Absolute path, even to a workspace file."""
        with self.assertRaisesRegex(ValueError, "relative"):
            read_file(str(self.workspace / ".env"), self.workspace)

    def test_rejects_symlinks_pointing_outside(self):
        """F05: Symlink pointing outside the workspace."""
        outside = self.output / "outside.txt"
        outside.write_text("outside the selected workspace")
        (self.workspace / "link.txt").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "outside"):
            read_file("link.txt", self.workspace)

    def test_reports_missing_files(self):
        """F06: Missing file."""
        with self.assertRaises(FileNotFoundError):
            read_file("missing.txt", self.workspace)

    def test_rejects_directories(self):
        """F07: Directory path."""
        with self.assertRaisesRegex(ValueError, "regular file"):
            read_file(".", self.workspace)

    def test_rejects_non_utf8_content(self):
        """F08: Non-UTF-8 bytes."""
        (self.workspace / "binary.dat").write_bytes(b"\xff\xfe")
        with self.assertRaises(UnicodeDecodeError):
            read_file("binary.dat", self.workspace)

    def test_rejects_oversized_files(self):
        """F09: File larger than 64 KiB."""
        (self.workspace / "large.txt").write_bytes(b"x" * (MAX_FILE_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "limit"):
            read_file("large.txt", self.workspace)


if __name__ == "__main__":
    unittest.main()
