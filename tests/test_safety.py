import os
import tempfile
import unittest
from pathlib import Path

from deskhand import safety


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "allowed"
        self.root.mkdir()
        (self.root / "note.txt").write_text("hello")
        self.outside = Path(self.tmp.name) / "outside"
        self.outside.mkdir()
        (self.outside / "secret.txt").write_text("private")

    def tearDown(self):
        self.tmp.cleanup()

    def test_path_inside_allowed_folder_is_returned(self):
        result = safety.guard(self.root / "note.txt", [self.root], must_exist=True)
        self.assertEqual(result, (self.root / "note.txt").resolve())

    def test_folder_itself_is_allowed(self):
        self.assertEqual(safety.guard(self.root, [self.root]), self.root.resolve())

    def test_path_outside_allowed_folder_is_refused(self):
        with self.assertRaises(safety.NotAllowed):
            safety.guard(self.outside / "secret.txt", [self.root])

    def test_traversal_out_of_allowed_folder_is_refused(self):
        with self.assertRaises(safety.NotAllowed):
            safety.guard(self.root / ".." / "outside" / "secret.txt", [self.root])

    def test_symlink_escape_is_refused(self):
        link = self.root / "shortcut"
        try:
            os.symlink(self.outside, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available here")
        with self.assertRaises(safety.NotAllowed):
            safety.guard(link / "secret.txt", [self.root])

    def test_system_paths_are_refused(self):
        system_file = "/etc/passwd" if os.name != "nt" else os.path.join(
            os.environ.get("SystemRoot", "C:\\Windows"), "win.ini"
        )
        with self.assertRaises(safety.NotAllowed):
            safety.guard(system_file, [self.root])

    def test_no_allowed_folders_is_refused(self):
        with self.assertRaises(safety.NotAllowed):
            safety.guard(self.root / "note.txt", [])

    def test_missing_file_can_be_required(self):
        with self.assertRaises(FileNotFoundError):
            safety.guard(self.root / "nope.txt", [self.root], must_exist=True)

    def test_confirm_accepts_yes(self):
        safety.confirm("sure?", assume_yes=True)

    def test_confirm_refuses_without_a_terminal(self):
        # unittest runs without a tty, so this is the non-interactive path.
        if os.isatty(0):
            self.skipTest("a terminal is attached")
        with self.assertRaises(safety.ConfirmationRequired):
            safety.confirm("sure?", assume_yes=False)


if __name__ == "__main__":
    unittest.main()
