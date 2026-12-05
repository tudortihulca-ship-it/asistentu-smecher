"""Safety mode must actually take effect, and must persist.

Reported bug: the user selected "Unrestricted" and ACE still asked for permission.
The stored value was still "balanced" — the choice was never saved, because the
Settings page only persisted on a "Save changes" button far up the page.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

_TEMP_DATA = tempfile.mkdtemp(prefix="ace-safety-mode-")
os.environ["ACE_DATA_DIR"] = _TEMP_DATA
os.environ["ACE_WORKSPACE_DIR"] = str(Path(_TEMP_DATA) / "workspace")
os.environ["ACE_SECRET_STORE"] = "memory"
os.environ["ACE_TOKEN"] = "test-token"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import db, permissions  # noqa: E402
from app import settings as settings_mod  # noqa: E402
from app.server import app  # noqa: E402

HEADERS = {"x-ace-token": "test-token"}


class SafetyModeTests(unittest.TestCase):
    def setUp(self):
        db.init_db()
        self.client = TestClient(app)
        # Pin the token: another module may have imported config first.
        from app import config as config_mod

        self._prev = config_mod.TOKEN
        config_mod.TOKEN = "test-token"

    def tearDown(self):
        from app import config as config_mod

        config_mod.TOKEN = self._prev

    def test_mode_persists_through_the_api(self):
        res = self.client.patch(
            "/api/settings", json={"safety_mode": "unrestricted"}, headers=HEADERS
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["safety_mode"], "unrestricted")
        # Re-read from a fresh call, as the UI does.
        again = self.client.get("/api/settings", headers=HEADERS).json()
        self.assertEqual(again["safety_mode"], "unrestricted")

    def test_invalid_mode_rejected(self):
        res = self.client.patch(
            "/api/settings", json={"safety_mode": "godmode"}, headers=HEADERS
        )
        self.assertEqual(res.status_code, 400)

    def test_unrestricted_never_asks(self):
        settings_mod.update_settings({"safety_mode": "unrestricted"})
        s = settings_mod.get_settings()
        cases = [
            ("fs_write", {"path": r"C:\Users\Tudi\Documents\notes.txt"}),
            ("fs_write", {"path": r"C:\Users\Tudi\AppData\Local\Temp\x.txt"}),
            ("fs_delete", {"path": r"C:\Users\Tudi\Downloads\old.zip"}),
            ("shell_run", {"command": "dir"}),
            ("shell_run", {"command": "git status"}),
        ]
        for tool, args in cases:
            decision, reason = permissions.decide(tool, args, s)
            self.assertEqual(decision, "allow", f"{tool} {args} -> {decision}: {reason}")

    def test_unrestricted_still_blocks_system_folders(self):
        settings_mod.update_settings({"safety_mode": "unrestricted"})
        s = settings_mod.get_settings()
        decision, reason = permissions.decide(
            "fs_write", {"path": r"C:\Windows\System32\evil.dll"}, s
        )
        self.assertEqual(decision, "deny")
        self.assertIn("protected", reason)

    def test_balanced_still_asks_for_deletes_and_shell(self):
        settings_mod.update_settings({"safety_mode": "balanced"})
        s = settings_mod.get_settings()
        self.assertEqual(
            permissions.decide("fs_delete", {"path": r"C:\Users\Tudi\Downloads\a.zip"}, s)[0],
            "ask",
        )
        self.assertEqual(
            permissions.decide("shell_run", {"command": "dir"}, s)[0], "ask"
        )

    def test_safe_mode_asks_before_writes(self):
        settings_mod.update_settings({"safety_mode": "safe"})
        s = settings_mod.get_settings()
        self.assertEqual(
            permissions.decide("fs_write", {"path": r"C:\Users\Tudi\Documents\a.md"}, s)[0],
            "ask",
        )

    def test_trusted_allows_writes_but_asks_outside_folders(self):
        settings_mod.update_settings({"safety_mode": "trusted"})
        s = settings_mod.get_settings()
        self.assertEqual(
            permissions.decide("shell_run", {"command": "dir"}, s)[0], "allow"
        )
        # Deleting outside allowed folders still asks in trusted mode.
        self.assertEqual(
            permissions.decide("fs_delete", {"path": r"D:\somewhere\else\x.txt"}, s)[0],
            "ask",
        )

    def test_readonly_tools_never_ask_in_any_mode(self):
        for mode in ("safe", "balanced", "trusted", "unrestricted"):
            settings_mod.update_settings({"safety_mode": mode})
            s = settings_mod.get_settings()
            for tool in ("fs_read", "fs_list", "search_files", "grep", "system_info"):
                self.assertEqual(
                    permissions.decide(tool, {"path": r"C:\Windows"}, s)[0],
                    "allow",
                    f"{tool} asked in {mode}",
                )


if __name__ == "__main__":
    unittest.main()
