"""Locating a file and searching inside files are different questions.

They used to share one tool, which answered both badly: `**/*.py` went to a
substring matcher and returned nothing, `grep` stopped at the first hit in each
file, and any filename match silently cancelled the content search. The two
tools are now separate, and `grep` is backed by ripgrep.

These tests pin the contracts and the cost rule that locating a file must never
read a file body.
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import tools  # noqa: E402


def _make_tree(root: str, dirs: int = 20, files: int = 40) -> None:
    for d in range(dirs):
        sub = os.path.join(root, f"dir{d:02d}")
        os.makedirs(sub, exist_ok=True)
        for f in range(files):
            with open(os.path.join(sub, f"file{f:03d}.txt"), "w", encoding="utf-8") as fh:
                fh.write("ordinary text content for search testing\n" * 5)


class SearchFilesTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ace-search-")
        _make_tree(self.root)

    def test_reads_no_file_contents(self):
        result = tools._search_files("file007", root=self.root)
        self.assertTrue(result["ok"])
        self.assertGreater(len(result["matches"]), 0)
        # Locating a file must never open a file body.
        self.assertNotIn("content_scanned", result)
        self.assertNotIn("engine", result)

    def test_is_fast(self):
        started = time.monotonic()
        tools._search_files("file007", root=self.root)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1.0, f"filename search took {elapsed:.2f}s")

    def test_glob_matches_extension(self):
        # The old implementation compared "**/*.py" as a substring and returned
        # nothing, which made a model's glob call look like "no files exist".
        result = tools._search_files("*.txt", root=self.root)
        self.assertTrue(result["ok"])
        self.assertGreater(len(result["matches"]), 0)

    def test_recursive_glob_matches_root_and_nested(self):
        self.assertTrue(tools._glob_match("a.txt", "**/*.txt"))
        self.assertTrue(tools._glob_match("sub/a.txt", "**/*.txt"))
        self.assertTrue(tools._glob_match("a.txt", "*.txt"))
        self.assertFalse(tools._glob_match("a.py", "*.txt"))

    def test_results_are_newest_first(self):
        newest = os.path.join(self.root, "dir00", "newest.txt")
        Path(newest).write_text("x", encoding="utf-8")
        future = time.time() + 60
        os.utime(newest, (future, future))
        result = tools._search_files("*.txt", root=self.root, max_results=5)
        self.assertEqual(result["matches"][0]["path"], str(Path(newest)))

    def test_missing_name_suggests_grep(self):
        result = tools._search_files("parse_config", root=self.root)
        self.assertEqual(result["matches"], [])
        self.assertIn("grep", result.get("hint", ""))

    def test_explicit_glob_does_not_get_the_hint(self):
        result = tools._search_files("*.nomatch", root=self.root)
        self.assertNotIn("hint", result)

    def test_empty_query_is_rejected(self):
        result = tools._search_files("   ", root=self.root)
        self.assertFalse(result["ok"])

    def test_result_cap_is_reported(self):
        result = tools._search_files("*.txt", root=self.root, max_results=5)
        self.assertEqual(len(result["matches"]), 5)
        self.assertTrue(result["truncated"])
        self.assertGreater(result["total_matches"], 5)


class GrepTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ace-grep-")
        _make_tree(self.root)
        Path(self.root, "multi.txt").write_text(
            "alpha\nbeta\nalpha\nalpha\n", encoding="utf-8"
        )

    def test_returns_every_hit_in_a_file(self):
        # The old grep stopped at the first hit, so 20 files returned 20 hits.
        result = tools._grep("alpha", root=self.root, max_results=200)
        hits = [
            match
            for match in result["matches"]
            if match["path"].endswith("multi.txt")
        ]
        self.assertEqual(len(hits), 3)

    def test_hits_carry_a_line_number_and_text(self):
        result = tools._grep("beta", root=self.root)
        self.assertTrue(result["matches"])
        match = result["matches"][0]
        self.assertEqual(match["line"], 2)
        self.assertEqual(match["text"], "beta")

    def test_filename_match_does_not_cancel_content_search(self):
        Path(self.root, "needle.txt").write_text("nothing\n", encoding="utf-8")
        Path(self.root, "body.txt").write_text("the needle is here\n", encoding="utf-8")
        result = tools._grep("needle", root=self.root)
        paths = {match["path"] for match in result["matches"]}
        self.assertTrue(any(path.endswith("body.txt") for path in paths), paths)

    def test_count_mode(self):
        result = tools._grep("alpha", root=self.root, output_mode="count")
        self.assertEqual(result["mode"], "count")
        self.assertTrue(result["counts"])
        self.assertEqual(result["counts"][0]["hits"], 3)

    def test_files_mode_returns_only_paths(self):
        result = tools._grep("alpha", root=self.root, output_mode="files")
        self.assertTrue(result["files"])
        self.assertNotIn("matches", result)

    def test_glob_filter_narrows_the_search(self):
        Path(self.root, "script.py").write_text("alpha\n", encoding="utf-8")
        result = tools._grep("alpha", root=self.root, glob="*.py")
        self.assertEqual(len(result["matches"]), 1)
        self.assertTrue(result["matches"][0]["path"].endswith("script.py"))

    def test_regex_mode(self):
        Path(self.root, "code.py").write_text(
            "def alpha():\n    pass\n", encoding="utf-8"
        )
        result = tools._grep(r"def \w+\(\)", root=self.root, regex=True)
        self.assertTrue(result["matches"])
        self.assertTrue(all("def " in m["text"] for m in result["matches"]))

    def test_invalid_regex_is_explained(self):
        result = tools._grep("[unclosed", root=self.root, regex=True)
        self.assertFalse(result["ok"])
        self.assertIn("regular expression", result["error"])

    def test_no_match_is_an_answer_not_an_error(self):
        result = tools._grep("zzz-not-here", root=self.root)
        self.assertTrue(result["ok"])
        self.assertEqual(result["matches"], [])
        self.assertIn("search_files", result.get("note", ""))

    def test_per_file_hit_cap(self):
        big = os.path.join(self.root, "dir02", "many.txt")
        Path(big).write_text("repeated token\n" * 500, encoding="utf-8")
        result = tools._grep("repeated token", root=self.root, max_results=200)
        hits = [m for m in result["matches"] if m["path"] == big]
        self.assertLessEqual(len(hits), tools.GREP_MAX_PER_FILE)

    def test_binary_and_oversized_files_are_not_read_by_the_fallback(self):
        Path(self.root, "dir00", "photo.png").write_bytes(
            b"\x89PNG\r\n\x1a\n" + os.urandom(4096)
        )
        Path(self.root, "dir01", "huge.txt").write_bytes(
            b"A" * (tools.MAX_SEARCH_BYTES + 1024)
        )
        result = tools._grep_python(
            "ordinary text content", Path(self.root), 50, "content", False, False, ""
        )
        paths = {match["path"] for match in result["matches"]}
        self.assertFalse(any(path.endswith("photo.png") for path in paths))
        self.assertFalse(any(path.endswith("huge.txt") for path in paths))

    def test_ripgrep_is_used_when_available(self):
        if tools._rg_path() is None:
            self.skipTest("ripgrep not installed")
        result = tools._grep("alpha", root=self.root)
        self.assertEqual(result["engine"], "ripgrep")

    def test_fallback_agrees_with_ripgrep(self):
        if tools._rg_path() is None:
            self.skipTest("ripgrep not installed")
        via_rg = tools._grep("alpha", root=self.root, max_results=200)
        via_py = tools._grep_python(
            "alpha", Path(self.root), 200, "content", False, False, ""
        )
        rg_pairs = {(m["path"], m["line"]) for m in via_rg["matches"]}
        py_pairs = {(m["path"], m["line"]) for m in via_py["matches"]}
        self.assertEqual(rg_pairs, py_pairs)


class SchemaTests(unittest.TestCase):
    def test_both_tools_are_advertised(self):
        names = {entry["function"]["name"] for entry in tools.TOOLS_SCHEMA}
        self.assertIn("search_files", names)
        self.assertIn("grep", names)
        self.assertNotIn("fs_search", names)

    def test_grep_exposes_output_modes(self):
        schema = next(
            entry
            for entry in tools.TOOLS_SCHEMA
            if entry["function"]["name"] == "grep"
        )
        props = schema["function"]["parameters"]["properties"]
        self.assertEqual(sorted(props["output_mode"]["enum"]), ["content", "count", "files"])


if __name__ == "__main__":
    unittest.main()
