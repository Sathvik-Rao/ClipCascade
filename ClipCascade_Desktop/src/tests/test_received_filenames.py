"""Received file names are made safe instead of costing the user the whole batch."""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from clipboard import file_utils  # noqa: E402
from clipboard.file_utils import sanitize_filename  # noqa: E402

# Shared with the mobile client's tests; both must give exactly these results.
VECTORS = [
    ("report.txt", "report.txt"),
    ("10:12 notes.txt", "10_12 notes.txt"),
    ('a<b>c"d|e?f*g.txt', "a_b_c_d_e_f_g.txt"),
    ("back\\slash.txt", "back_slash.txt"),
    ("dir/name.txt", "dir_name.txt"),
    ("tab\there.txt", "tab_here.txt"),
    ("trailing. . ", "trailing"),
    ("  spaced.txt  ", "spaced.txt"),
    ("report‮txt.exe", "reporttxt.exe"),
    ("CON", "_CON"),
    ("con.txt", "_con.txt"),
    ("LPT1.tar.gz", "_LPT1.tar.gz"),
    ("COM0", "_COM0"),
    ("CONIN$", "_CONIN$"),
    ("console.txt", "console.txt"),
    ("..", "file"),
    ("", "file"),
    (".hidden", ".hidden"),
    ("é" * 300 + ".txt", "é" * 125 + ".txt"),
    ("a" * 300, "a" * 255),
    ("a" * 300 + ".verylongextension123", "a" * 255),
    # Shortening leaves a device name, which is then made safe like any other.
    ("CON" + " " * 250 + "日本", "_CON"),
    ("aux" + " " * 246 + "日本.txt", "_aux.txt"),
    # Only ASCII letters are compared without regard to case.
    ("conın$.txt", "conın$.txt"),
]


class SanitizeFilenameTests(unittest.TestCase):
    def test_required_vectors(self):
        for name, expected in VECTORS:
            with self.subTest(name=name):
                self.assertEqual(sanitize_filename(name), expected)
        self.assertEqual(len(sanitize_filename("é" * 300 + ".txt").encode("utf-8")), 254)

    def test_more_cases(self):
        cases = [
            (".", "file"), ("...", "file"), (" . . ", "file"), ("‮", "file"),
            ("../../evil.txt", ".._.._evil.txt"), ("/etc/passwd", "_etc_passwd"),
            ("..\\..\\evil.txt", ".._.._evil.txt"), ("a\x00b", "a_b"), ("del\x7f", "del_"),
            ("C:name.txt", "C_name.txt"), ("notes:secret", "notes_secret"),
            ("report.txt.", "report.txt"), ("report.txt ", "report.txt"),
            ("PRN", "_PRN"), ("aux.log", "_aux.log"), ("NUL", "_NUL"), ("nul.tar.gz", "_nul.tar.gz"),
            ("COM9", "_COM9"), ("lpt0", "_lpt0"), ("com¹.log", "_com¹.log"),
            ("LPT³", "_LPT³"), ("conout$.txt", "_conout$.txt"),
            ("COM10.txt", "COM10.txt"), ("aux_file.txt", "aux_file.txt"),
            ("nul-device.md", "nul-device.md"), ("a.b.c", "a.b.c"), ("_CON", "_CON"),
            # Windows also opens the device when spaces precede the extension.
            ("aux .txt", "_aux .txt"),
            ("‎left‏⁦x⁩؜.txt", "leftx.txt"),
            # Controls that only matter to a terminal showing the name, and
            # code points no file system encoding accepts.
            ("csi\x9b.txt", "csi_.txt"), ("bad\ud800.txt", "bad_.txt"),
            ("日本語.txt", "日本語.txt"), ("emoji \U0001f600.png", "emoji \U0001f600.png"),
            # The stem is cut, the short extension kept.
            ("a" * 254 + ". b", "a" * 252 + ". b"),
            ("a" * 250 + ".tar.gz", "a" * 250 + ".t.gz"),
            # Cutting must not leave a trailing dot or space behind.
            ("a" * 250 + ". . . .txt", "a" * 250 + ".txt"),
            ("." + "x" * 300, "." + "x" * 254),
            ("\U0001f600" * 80 + ".png", "\U0001f600" * 62 + ".png"),
        ]
        for name, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(sanitize_filename(name), expected)

    def test_result_is_always_a_safe_bare_name_and_stable(self):
        names = [name for name, _ in VECTORS] + [
            "a/b\\c:d", "x" * 1000 + "." + "y" * 1000, "\x00" * 300, "CON." + "a" * 300,
            " .. /.. ", "‮" * 10 + "..", "nul" + "." * 300, "\ud800" * 400,
        ]
        for name in names:
            with self.subTest(name=name):
                safe = sanitize_filename(name)
                self.assertTrue(safe)
                self.assertNotIn(safe, (".", ".."))
                self.assertLessEqual(len(safe.encode("utf-8")), 255)
                self.assertIsNone(file_utils._UNSAFE_CHARACTERS.search(safe))
                self.assertNotIn(safe[-1], ". ")
                self.assertNotEqual(safe[0], " ")
                self.assertEqual(os.path.basename(safe), safe)
                # Sanitizing again changes nothing, so the write-time check accepts it.
                self.assertEqual(sanitize_filename(safe), safe)
                file_utils.check_portable_filename(safe)


class SaveDownloadFileNameTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.directory, ignore_errors=True)

    def test_names_that_were_not_sanitized_are_never_written(self):
        for name in ('a<b.txt', 'q?.txt', 'star*.txt', 'pipe|x', 'quote".txt', "CONIN$",
                     "CONOUT$.txt", "COM0", "LPT0.txt", "x" * 256, "report‮txt.exe",
                     "10:12 notes.txt", "trailing.", " lead.txt", "", "..", "a/b"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                file_utils.save_download_file(self.directory, name, b"data")
        self.assertEqual(os.listdir(self.directory), [])

    def test_every_sanitized_vector_can_be_written(self):
        for name, expected in VECTORS:
            path = file_utils.save_download_file(self.directory, sanitize_filename(name), b"data")
            self.assertTrue(os.path.isfile(path), expected)

    def test_numbered_copy_of_a_long_name_still_fits(self):
        name = "a" * 251 + ".txt"
        first = file_utils.save_download_file(self.directory, name, b"one")
        second = file_utils.save_download_file(self.directory, name, b"two")
        self.assertNotEqual(first, second)
        copy = os.path.basename(second)
        self.assertLessEqual(len(copy.encode("utf-8")), 255)
        self.assertTrue(copy.endswith(" (1).txt"))
        with open(first, "rb") as stream:
            self.assertEqual(stream.read(), b"one")


class ReceivedBatchTests(unittest.TestCase):
    """The receive path: every name is rewritten before any file can be written."""

    def _sanitize_batch(self, names):
        used, suffixes = set(), {}
        return [file_utils.unique_received_filename(name, used, suffixes) for name in names]

    def test_one_odd_name_no_longer_drops_the_batch(self):
        names = self._sanitize_batch(["report.txt", "10:12 notes.txt", "CON", "trailing."])
        self.assertEqual(names, ["report.txt", "10_12 notes.txt", "_CON", "trailing"])

    def test_names_that_collide_after_sanitizing_stay_distinct(self):
        names = self._sanitize_batch(["a:b.txt", "a_b.txt", "a?b.txt", "A_B.TXT", "x/..", "x_"])
        self.assertEqual(names, ["a_b.txt", "a_b_1.txt", "a_b_2.txt", "A_B_3.TXT", "x_", "x__1"])
        self.assertEqual(len({name.casefold() for name in names}), len(names))

    def test_colliding_long_names_stay_within_the_limit(self):
        names = self._sanitize_batch(["a" * 300 + ".txt"] * 3)
        self.assertEqual(len(set(names)), 3)
        for name in names:
            self.assertLessEqual(len(name.encode("utf-8")), 255)
            self.assertTrue(name.endswith(".txt"))

    def test_whole_batch_can_be_saved(self):
        directory = tempfile.mkdtemp()
        try:
            names = self._sanitize_batch([name for name, _ in VECTORS])
            for name in names:
                file_utils.save_download_file(directory, name, b"data", names)
            self.assertEqual(len(os.listdir(directory)), len(VECTORS))
        finally:
            shutil.rmtree(directory, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
