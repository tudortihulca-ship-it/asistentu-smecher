"""The file-editing and file-reading contracts.

Two behaviours are pinned here because both were real defects:

* ``edit_file`` used to resolve to ``fs_write``. A model asking to replace one
  line was told "File already exists. Set overwrite=true" and, following that
  advice, wrote an empty file over the original — silent data loss. ``fs_edit``
  replaces one exact block and touches nothing else.
* ``fs_read`` used to return a file with no line numbers and no way to page, so
  a model handed a clipped 200 KB chunk had no way to know it was clipped.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import tools  # noqa: E402


class EditTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ace-edit-")
        self.path = os.path.join(self.dir, "notes.txt")
        Path(self.path).write_text("alpha\nbeta\ngamma\n", encoding="utf-8")

    def read(self) -> str:
        return Path(self.path).read_text(encoding="utf-8")

    def test_replaces_one_block_and_keeps_the_rest(self):
        result = tools._fs_edit(self.path, "beta", "BETA")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.read(), "alpha\nBETA\ngamma\n")

    def test_editing_never_truncates_the_file(self):
        # The exact bug: a model that asks to remove one line must not be able
        # to empty the file, whatever arguments it passes.
        result = tools._fs_edit(self.path, "gamma", "")
        self.assertTrue(result["ok"], result)
        self.assertIn("alpha", self.read())
        self.assertNotIn("gamma", self.read())

    def test_ambiguous_match_is_refused_untouched(self):
        before = self.read()
        result = tools._fs_edit(self.path, "a", "z")
        self.assertFalse(result["ok"])
        self.assertIn("appears", result["error"])
        self.assertEqual(self.read(), before)

    def test_missing_match_is_refused_untouched(self):
        before = self.read()
        result = tools._fs_edit(self.path, "not in the file", "x")
        self.assertFalse(result["ok"])
        self.assertEqual(self.read(), before)

    def test_replace_all_changes_every_occurrence(self):
        Path(self.path).write_text("a\nb\na\nc\na\n", encoding="utf-8")
        result = tools._fs_edit(self.path, "a", "X", replace_all=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["replacements"], 3)
        self.assertEqual(self.read(), "X\nb\nX\nc\nX\n")

    def test_empty_old_string_points_at_fs_write(self):
        result = tools._fs_edit(self.path, "", "x")
        self.assertFalse(result["ok"])
        self.assertIn("fs_write", result["error"])

    def test_pasted_line_numbers_are_diagnosed(self):
        # A model that copies fs_read output including its numbers gets a
        # specific hint instead of an unexplained no-match.
        result = tools._fs_edit(self.path, "2\tbeta", "BETA")
        self.assertFalse(result["ok"])
        self.assertIn("line numbers", result["error"])

    def test_edit_file_alias_reaches_fs_edit(self):
        self.assertEqual(tools.resolve_tool_name("edit_file"), "fs_edit")

    def test_edit_is_a_write_tier(self):
        from app import permissions

        self.assertEqual(permissions.TIERS["fs_edit"], "T1")


class ReadTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ace-read-")
        self.path = os.path.join(self.dir, "big.txt")
        Path(self.path).write_text(
            "\n".join(f"row {i}" for i in range(1, 1001)), encoding="utf-8"
        )

    def test_lines_are_numbered(self):
        result = tools._fs_read(self.path)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["content"].startswith("1\trow 1"))

    def test_long_file_is_paged_with_a_continue_note(self):
        result = tools._fs_read(self.path)
        self.assertTrue(result["has_more"])
        self.assertIn("offset=", result["content"])
        self.assertIn("of 1000", result["content"])

    def test_offset_continues_where_the_note_said(self):
        first = tools._fs_read(self.path)
        nxt = int(first["content"].rsplit("offset=", 1)[1].split(" ")[0].rstrip("]"))
        second = tools._fs_read(self.path, offset=nxt)
        self.assertTrue(second["content"].startswith(f"{nxt}\trow {nxt}"))

    def test_crlf_files_read_without_stray_carriage_returns(self):
        crlf = os.path.join(self.dir, "win.txt")
        Path(crlf).write_bytes(b"one\r\ntwo\r\n")
        result = tools._fs_read(crlf)
        self.assertNotIn("\r", result["content"])

    def test_offset_past_the_end_explains_itself(self):
        result = tools._fs_read(self.path, offset=5000)
        self.assertFalse(result["ok"])
        self.assertIn("1000 lines", result["error"])

    def test_binary_file_is_refused_with_advice(self):
        blob = os.path.join(self.dir, "photo.png")
        Path(blob).write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
        result = tools._fs_read(blob)
        self.assertFalse(result["ok"])
        self.assertIn("image_read", result["error"])

    def test_reading_a_folder_lists_it_instead_of_failing(self):
        # Failing here cost a whole model round trip to learn nothing.
        result = tools._fs_read(self.dir)
        self.assertTrue(result["ok"], result)
        self.assertIn("note", result)
        self.assertIn("big.txt", [e["name"] for e in result["entries"]])

    def test_line_numbers_are_not_in_the_file(self):
        before = Path(self.path).read_text(encoding="utf-8")
        tools._fs_read(self.path)
        self.assertEqual(Path(self.path).read_text(encoding="utf-8"), before)


class ReadBeforeWriteTests(unittest.TestCase):
    """Modifying a file the model has not read must be refused.

    This is the guard that closes the original data-loss path. `edit_file` was
    once aliased to `fs_write`, and a model that had never opened the file wrote
    an empty string over it after being told to "set overwrite=true".
    """

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ace-ledger-")
        self.path = os.path.join(self.dir, "important.txt")
        Path(self.path).write_text("real work one\nreal work two\n", encoding="utf-8")
        self.ledger = tools.ReadLedger()

    def test_overwrite_without_reading_is_refused(self):
        before = Path(self.path).read_text(encoding="utf-8")
        result = tools._fs_write(self.path, "oops", overwrite=True, ledger=self.ledger)
        self.assertFalse(result["ok"])
        self.assertTrue(result.get("needs_read"))
        self.assertEqual(Path(self.path).read_text(encoding="utf-8"), before)

    def test_edit_without_reading_is_refused(self):
        before = Path(self.path).read_text(encoding="utf-8")
        result = tools._fs_edit(self.path, "real work one", "fake", ledger=self.ledger)
        self.assertFalse(result["ok"])
        self.assertTrue(result.get("needs_read"))
        self.assertEqual(Path(self.path).read_text(encoding="utf-8"), before)

    def test_reading_unlocks_the_edit(self):
        tools._fs_read(self.path, ledger=self.ledger)
        result = tools._fs_edit(
            self.path, "real work one", "REAL WORK", ledger=self.ledger
        )
        self.assertTrue(result["ok"], result)

    def test_reading_unlocks_a_full_overwrite(self):
        tools._fs_read(self.path, ledger=self.ledger)
        result = tools._fs_write(self.path, "replaced", overwrite=True, ledger=self.ledger)
        self.assertTrue(result["ok"], result)

    def test_changed_on_disk_after_read_is_refused(self):
        tools._fs_read(self.path, ledger=self.ledger)
        # Something else edits the file between the read and the write.
        Path(self.path).write_text("changed elsewhere\n", encoding="utf-8")
        os.utime(self.path, None)
        result = tools._fs_edit(self.path, "changed", "x", ledger=self.ledger)
        self.assertFalse(result["ok"])
        self.assertIn("changed on disk", result["error"])

    def test_a_write_authorises_the_next_edit_without_a_reread(self):
        tools._fs_read(self.path, ledger=self.ledger)
        self.assertTrue(
            tools._fs_edit(self.path, "real work one", "one", ledger=self.ledger)["ok"]
        )
        second = tools._fs_edit(self.path, "real work two", "two", ledger=self.ledger)
        self.assertTrue(second["ok"], second)

    def test_creating_a_new_file_needs_no_read(self):
        fresh = os.path.join(self.dir, "brand-new.txt")
        result = tools._fs_write(fresh, "hello", ledger=self.ledger)
        self.assertTrue(result["ok"], result)

    def test_ledgers_do_not_share_state(self):
        tools._fs_read(self.path, ledger=self.ledger)
        other = tools.ReadLedger()
        result = tools._fs_edit(self.path, "real work one", "x", ledger=other)
        self.assertFalse(result["ok"])

    def test_ledger_keeps_a_refusal_clean(self):
        result = tools._fs_edit(self.path, "real work one", "x", ledger=self.ledger)
        self.assertFalse(result["ok"])
        # Nothing was recorded by a failed edit, so the refusal repeats.
        self.assertFalse(
            tools._fs_edit(self.path, "real work one", "x", ledger=self.ledger)["ok"]
        )


class EditDiagnosticsTests(unittest.TestCase):
    """A failed match must say what to do, or the model guesses at 20s a guess."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ace-diag-")
        self.path = os.path.join(self.dir, "code.py")
        Path(self.path).write_text(
            "def parse_config(path):\n    return load(path)\n", encoding="utf-8"
        )
        self.ledger = tools.ReadLedger()
        tools._fs_read(self.path, ledger=self.ledger)

    def test_windows_line_endings_survive_an_edit(self):
        # fs_read shows LF, so text copied back out of a read arrives with LF.
        # The edit must be applied to the file's own convention, and must not
        # rewrite every other line: reading with universal newlines and writing
        # back turned a CRLF file into an LF file while reporting success.
        Path(self.path).write_bytes(b"alpha\r\nbeta\r\ngamma\r\n")
        tools._fs_read(self.path, ledger=self.ledger)
        result = tools._fs_edit(self.path, "alpha\nbeta", "ALPHA\nBETA", ledger=self.ledger)
        self.assertTrue(result["ok"], result)
        self.assertEqual(
            Path(self.path).read_bytes(), b"ALPHA\r\nBETA\r\ngamma\r\n"
        )

    def test_lf_files_stay_lf(self):
        Path(self.path).write_bytes(b"alpha\nbeta\n")
        tools._fs_read(self.path, ledger=self.ledger)
        self.assertTrue(
            tools._fs_edit(self.path, "beta", "BETA", ledger=self.ledger)["ok"]
        )
        self.assertEqual(Path(self.path).read_bytes(), b"alpha\nBETA\n")

    def test_pasted_line_numbers_are_named(self):
        result = tools._fs_edit(
            self.path, "1\tdef parse_config(path):", "x", ledger=self.ledger
        )
        self.assertFalse(result["ok"])
        self.assertIn("line numbers", result["error"])

    def test_a_typo_shows_the_closest_real_line(self):
        result = tools._fs_edit(
            self.path, "def parse_confg(path):", "x", ledger=self.ledger
        )
        self.assertFalse(result["ok"])
        self.assertIn("parse_config", result["error"])

    def test_a_completely_unrelated_string_gets_no_false_lead(self):
        result = tools._fs_edit(self.path, "zzzzzzzzzzzzzz", "x", ledger=self.ledger)
        self.assertFalse(result["ok"])
        self.assertNotIn("closest line", result["error"])


if __name__ == "__main__":
    unittest.main()
