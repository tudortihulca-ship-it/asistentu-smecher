"""Unknown or aliased tool names must not cost the user time.

Two real defects from the audit log:

1. The model called ``read`` (a name it invented) 11 times. Every one landed in
   ``permissions.decide()``'s fallthrough, which returned ``ask`` at tier T2, so
   each produced an approval card for a *read-only* action. Nine of them timed
   out after the full 300-second approval wait.
2. ``tools.execute_tool`` then answered "Unknown tool: read" with no hint, so the
   model had nothing to correct itself with.

Both are fixed: common names are resolved to the real tool, and a genuinely
unknown name is denied immediately with the list of valid tools.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

_TEMP_DATA = tempfile.mkdtemp(prefix="ace-tool-names-")
os.environ["ACE_DATA_DIR"] = _TEMP_DATA
os.environ["ACE_WORKSPACE_DIR"] = str(Path(_TEMP_DATA) / "workspace")
os.environ["ACE_SECRET_STORE"] = "memory"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import permissions, tools  # noqa: E402


class ToolAliasTests(unittest.TestCase):
    def test_common_invented_names_resolve(self):
        cases = {
            "read": "fs_read",
            "read_file": "fs_read",
            "cat": "fs_read",
            "open": "fs_read",
            "write": "fs_write",
            "write_file": "fs_write",
            "create_file": "fs_write",
            "ls": "fs_list",
            "list": "fs_list",
            "list_dir": "fs_list",
            "dir": "fs_list",
            "search": "search_files",
            "grep": "grep",
            "find": "search_files",
            "glob": "search_files",
            "rg": "grep",
            "delete": "fs_delete",
            "rm": "fs_delete",
            "remove": "fs_delete",
            "shell": "shell_run",
            "bash": "shell_run",
            "powershell": "shell_run",
            "screenshot": "screen_capture",
            "read_image": "image_read",
            "ocr": "image_read",
            "system_info": "system_info",
        }
        for alias, expected in cases.items():
            with self.subTest(alias=alias):
                self.assertEqual(tools.resolve_tool_name(alias), expected)

    def test_real_names_pass_through(self):
        for name in tools.TOOL_NAMES:
            with self.subTest(name=name):
                self.assertEqual(tools.resolve_tool_name(name), name)

    def test_case_and_decoration_are_tolerated(self):
        self.assertEqual(tools.resolve_tool_name("FS_READ"), "fs_read")
        self.assertEqual(tools.resolve_tool_name("tools.fs_read"), "fs_read")
        self.assertEqual(tools.resolve_tool_name("fs_read:v2"), "fs_read")

    def test_unknown_names_stay_unknown(self):
        # Never guess: a fuzzy match on a deleting tool would be dangerous.
        for name in ("nonsense", "", "  ", "delete_everything", "format_disk"):
            with self.subTest(name=name):
                self.assertIsNone(tools.resolve_tool_name(name))

    def test_every_alias_target_is_a_real_tool(self):
        for alias, target in tools.TOOL_ALIASES.items():
            with self.subTest(alias=alias):
                self.assertIn(target, tools.TOOL_NAMES)


class UnknownToolPolicyTests(unittest.TestCase):
    def test_unknown_tool_is_denied_not_asked(self):
        # The old behaviour returned ("ask", "unknown tool policy") and blocked
        # for 300 seconds. Asking about a tool that does not exist is never
        # actionable for the user.
        for mode in ("safe", "balanced", "trusted", "unrestricted"):
            with self.subTest(mode=mode):
                decision, reason = permissions.decide(
                    "read", {"path": "x"}, {"safety_mode": mode}
                )
                self.assertEqual(decision, "deny")
                self.assertIn("unknown tool", reason)

    def test_aliased_read_is_allowed_in_every_mode(self):
        # A resolved alias must be judged on its real tier (T0 read-only).
        for mode in ("safe", "balanced", "trusted", "unrestricted"):
            with self.subTest(mode=mode):
                real = tools.resolve_tool_name("read")
                decision, _ = permissions.decide(
                    real, {"path": "x"}, {"safety_mode": mode}
                )
                self.assertEqual(decision, "allow")

    def test_aliased_delete_still_asks_in_balanced(self):
        real = tools.resolve_tool_name("rm")
        decision, _ = permissions.decide(
            real, {"path": r"C:\Users\Tudi\Downloads\a.zip"}, {"safety_mode": "balanced"}
        )
        self.assertEqual(decision, "ask")

    def test_unknown_tool_error_lists_valid_tools(self):
        import asyncio

        message = tools.unknown_tool_message("totally_made_up")
        result = asyncio.run(tools.execute_tool("totally_made_up", {}))
        self.assertFalse(result["ok"])
        self.assertTrue(result.get("unknown_tool"))
        self.assertEqual(result["error"], message)
        for name in tools.TOOL_NAMES:
            with self.subTest(name=name):
                self.assertIn(name, result["error"])

    def test_unknown_tool_message_lists_every_valid_name(self):
        message = tools.unknown_tool_message("totally_made_up")
        self.assertTrue(message.startswith("Unknown tool: totally_made_up."))
        self.assertTrue(message.endswith("."))
        self.assertEqual(
            message,
            "Unknown tool: totally_made_up. Valid tool names are: "
            + ", ".join(sorted(tools.TOOL_NAMES))
            + ".",
        )

    def test_known_alias_executes(self):
        import asyncio

        target = Path(_TEMP_DATA) / "alias-read.txt"
        target.write_text("hello from alias", encoding="utf-8")
        result = asyncio.run(tools.execute_tool("read", {"path": str(target)}))
        self.assertTrue(result.get("ok"), result)
        self.assertIn("hello from alias", str(result.get("content", "")))


if __name__ == "__main__":
    unittest.main()
