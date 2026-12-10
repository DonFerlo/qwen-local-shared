"""The agent's file tools: glob, grep, ranged reads and read-before-edit."""
import tempfile
import unittest
from pathlib import Path

from agent_tools import Files


class FilesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "src").mkdir()
        (self.root / "src" / "app.py").write_text("def main():\n    total = compute(1)\n    return total\n")
        (self.root / "src" / "util.py").write_text("def compute(x):\n    return x * 2\n")
        (self.root / "node_modules").mkdir()
        (self.root / "node_modules" / "dep.py").write_text("def compute(): pass\n")
        (self.root / "notes.txt").write_text("line\n" * 1200)
        self.files = Files(self.root)

    def test_glob(self):
        self.assertEqual(sorted(self.files.glob("**/*.py").splitlines()), ["src/app.py", "src/util.py"])
        self.assertEqual(self.files.glob("util.py"), "src/util.py")
        self.assertEqual(self.files.glob("*.rs"), "No files match.")

    def test_grep(self):
        self.assertEqual(self.files.grep(r"def compute").splitlines(), ["src/util.py:1: def compute(x):"])
        self.assertEqual(self.files.grep("compute", output="files").splitlines(), ["src/app.py", "src/util.py"])
        with_context = self.files.grep("total = ", context=1)
        self.assertIn("src/app.py-1- def main():", with_context)
        self.assertIn("src/app.py:2:     total = compute(1)", with_context)
        self.assertEqual(self.files.grep("COMPUTE", ignore_case=True, glob="util.py"), "src/util.py:1: def compute(x):")
        with self.assertRaisesRegex(ValueError, "Invalid regular expression"):
            self.files.grep("compute(")

    def test_reads_are_limited_and_ranged(self):
        first = self.files.read_file("notes.txt")
        self.assertIn("500: line", first)
        self.assertNotIn("501: line", first)
        self.assertIn("[showing lines 1-500 of 1200", first)
        self.assertTrue(self.files.read_file("notes.txt", offset=1190).startswith("1190: line"))
        self.assertNotIn("[showing", self.files.read_file("src/util.py"))

    def test_missing_files_suggest_similar_names(self):
        with self.assertRaisesRegex(ValueError, "Did you mean: src/util.py"):
            self.files.read_file("src/utils.py")
        with self.assertRaisesRegex(ValueError, "outside"):
            self.files.read_file("../x")

    def test_edits_need_a_read_and_report_the_region(self):
        with self.assertRaisesRegex(ValueError, "has not been read yet"):
            self.files.edit_file("src/util.py", "x * 2", "x * 3")
        self.files.read_file("src/util.py")
        result = self.files.edit_file("src/util.py", "x * 2", "x * 3")
        self.assertIn("2:     return x * 3", result)
        (self.root / "src" / "util.py").write_text("changed elsewhere\n")
        with self.assertRaisesRegex(ValueError, "has changed since you read it"):
            self.files.edit_file("src/util.py", "changed", "x")

    def test_edit_errors_show_the_closest_lines(self):
        self.files.read_file("src/app.py")
        with self.assertRaisesRegex(ValueError, "most similar lines are:\n(.|\n)*2:     total = compute\\(1\\)"):
            self.files.edit_file("src/app.py", "  total = compute(2)", "x")
        (self.root / "src" / "dup.py").write_text("a = 1\na = 1\n")
        self.files.read_file("src/dup.py")
        with self.assertRaisesRegex(ValueError, "appears 2 times"):
            self.files.edit_file("src/dup.py", "a = 1", "a = 2")
        self.assertIn("2 replacements", self.files.edit_file("src/dup.py", "a = 1", "a = 2", replace_all=True))

    def test_crlf_files_keep_their_line_endings(self):
        (self.root / "win.txt").write_bytes(b"one\r\ntwo\r\n")
        self.files.read_file("win.txt")
        self.files.edit_file("win.txt", "one\ntwo", "uno\ndos")
        self.assertEqual((self.root / "win.txt").read_bytes(), b"uno\r\ndos\r\n")

    def test_write_new_and_existing(self):
        self.assertIn("Created", self.files.write_file("new/file.txt", "hi\n"))
        self.assertIn("Replaced", self.files.write_file("new/file.txt", "again\n"))  # written by us counts as read
        with self.assertRaisesRegex(ValueError, "has not been read"):
            self.files.write_file("src/app.py", "x")


if __name__ == "__main__":
    unittest.main()
