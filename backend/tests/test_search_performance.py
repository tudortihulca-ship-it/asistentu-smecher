"""Search must stay fast because the model uses it to locate files.

The original implementation read the contents of every file just to find a
filename match, so "where is this file?" walked and read thousands of files.
These tests pin the ordering and the skip rules that keep it fast.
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


class SearchPerformanceTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ace-search-")
        _make_tree(self.root)

    def test_filename_search_reads_no_file_contents(self):
        result = tools._fs_search("file007", root=self.root)
        self.assertTrue(result["ok"])
        self.assertGreater(len(result["matches"]), 0)
        # The whole point: locating a file must not read file bodies.
        self.assertEqual(result["content_scanned"], 0)
        self.assertTrue(all(m["match"] == "filename" for m in result["matches"]))

    def test_filename_search_is_fast(self):
        started = time.monotonic()
        tools._fs_search("file007", root=self.root)
        elapsed = time.monotonic() - started
        # 800 files; name-only must stay well inside interactive latency.
        self.assertLess(elapsed, 1.0, f"filename search took {elapsed:.2f}s")

    def test_search_content_false_never_reads_files(self):
        result = tools._fs_search("file007", root=self.root, search_content=False)
        self.assertTrue(result["ok"])
        self.assertEqual(result["content_scanned"], 0)

    def test_content_search_still_works(self):
        result = tools._fs_search("ordinary text content", root=self.root)
        self.assertTrue(result["ok"])
        self.assertGreater(len(result["matches"]), 0)
        self.assertTrue(all(m["match"] == "content" for m in result["matches"]))
        self.assertGreater(result["content_scanned"], 0)

    def test_binary_files_are_skipped_not_read(self):
        blob = os.path.join(self.root, "dir00", "photo.png")
        with open(blob, "wb") as fh:
            fh.write(b"\x89PNG\r\n\x1a\n" + os.urandom(4096))

        result = tools._fs_search("ordinary text content", root=self.root)
        self.assertTrue(result["ok"])
        # The PNG has a searchable-looking extension that must be skipped.
        self.assertGreaterEqual(result["content_skipped"], 1)

    def test_oversized_files_are_skipped(self):
        big = os.path.join(self.root, "dir01", "huge.txt")
        with open(big, "wb") as fh:
            fh.write(b"A" * (tools.MAX_SEARCH_BYTES + 1024))

        result = tools._fs_search("no-such-needle-anywhere", root=self.root)
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(result["content_skipped"], 1)

    def test_truncated_is_false_when_results_are_complete(self):
        result = tools._fs_search("file007", root=self.root)
        self.assertFalse(result["truncated"])

    def test_name_match_does_not_appear_twice(self):
        result = tools._fs_search("file007", root=self.root)
        paths = [m["path"] for m in result["matches"]]
        self.assertEqual(len(paths), len(set(paths)))

    def test_empty_query_is_rejected(self):
        result = tools._fs_search("   ", root=self.root)
        self.assertFalse(result["ok"])

    def test_schema_exposes_content_toggle(self):
        schema = next(
            t for t in tools.TOOLS_SCHEMA
            if t.get("function", {}).get("name") == "fs_search"
        )
        props = schema["function"]["parameters"]["properties"]
        self.assertIn("search_content", props)
        self.assertEqual(props["search_content"]["type"], "boolean")


if __name__ == "__main__":
    unittest.main()
