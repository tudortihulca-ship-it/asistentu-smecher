"""Pin the format_bytes contract and the fs_list human_size field."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

_TEMP_DATA = tempfile.mkdtemp(prefix="ace-format-bytes-")
os.environ["ACE_DATA_DIR"] = _TEMP_DATA
os.environ["ACE_WORKSPACE_DIR"] = str(Path(_TEMP_DATA) / "workspace")
os.environ["ACE_SECRET_STORE"] = "memory"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import tools  # noqa: E402


class FormatBytesTests(unittest.TestCase):
    def test_format_bytes_table(self):
        cases = [
            (512, "512 B"),
            (1536, "1.5 KB"),
            (1048576, "1.0 MB"),
            (1023, "1023 B"),
            (1024, "1.0 KB"),
            (1048575, "1.0 MB"),
            (0, "0 B"),
            (-1, "0 B"),
            (None, None),
        ]
        for size, expected in cases:
            with self.subTest(size=size):
                self.assertEqual(tools.format_bytes(size), expected)

    def test_fs_list_human_size(self):
        with tempfile.TemporaryDirectory(prefix="ace-format-bytes-list-") as tmp:
            root = Path(tmp)
            payload = root / "payload.bin"
            payload.write_bytes(b"x" * 1536)
            folder = root / "folder"
            folder.mkdir()

            result = tools._fs_list(str(root))
            self.assertTrue(result.get("ok"), result)

            entries = {entry["name"]: entry for entry in result["entries"]}
            self.assertIn("payload.bin", entries)
            self.assertIn("folder", entries)

            for entry in result["entries"]:
                with self.subTest(entry=entry["name"]):
                    self.assertIn("human_size", entry)

            file_entry = entries["payload.bin"]
            self.assertEqual(file_entry["size"], 1536)
            self.assertEqual(file_entry["human_size"], "1.5 KB")

            folder_entry = entries["folder"]
            self.assertIsNone(folder_entry["size"])
            self.assertIsNone(folder_entry["human_size"])


if __name__ == "__main__":
    unittest.main()
