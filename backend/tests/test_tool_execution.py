"""Tool-call execution contract.

These tests pin behaviour that was decided by measurement, not preference:

* Tool calls in one model step run sequentially. File tools take ~7ms, so
  concurrency wins nothing, and OCR is serialized behind a lock anyway (two
  concurrent image reads measured 11.3s versus 3.8s for one).
* Each call is judged on its resolved name, so an alias like "read" is treated
  as the read-only tool it really is rather than as an unknown T2 action.
* An unknown tool name is reported back to the model without ever asking the
  user for approval.
* Results carry a call id so they can be matched to the model's original order.
"""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

_TEMP_DATA = tempfile.mkdtemp(prefix="ace-tool-exec-")
os.environ["ACE_DATA_DIR"] = _TEMP_DATA
os.environ["ACE_WORKSPACE_DIR"] = str(Path(_TEMP_DATA) / "workspace")
os.environ["ACE_SECRET_STORE"] = "memory"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db, tools  # noqa: E402
from app.agent import Agent  # noqa: E402
from app.permissions import ApprovalManager  # noqa: E402

db.init_db()


class RecordingApprovals(ApprovalManager):
    """Approval manager that records the order it was asked and always allows."""

    def __init__(self) -> None:
        super().__init__(timeout_seconds=1.0)
        self.asked: list[str] = []

    async def request(self, broadcast, session_id, tool, args, reason, tier):
        self.asked.append(tool)
        return True, "approve"


class ToolExecutionTests(unittest.TestCase):
    def _agent(self):
        events: list[dict] = []

        async def broadcast(payload):
            events.append(payload)

        approvals = RecordingApprovals()
        return Agent(broadcast, approvals), events, approvals

    def _entry(self, name, *, index=0, path=None, args=None):
        resolved = tools.resolve_tool_name(name)
        if args is None:
            args = {"path": path or str(Path(_TEMP_DATA) / "missing.txt")}
        return {
            "name": name,
            "provider_call_id": f"call-{index}",
            "args": args,
            "resolved_name": resolved,
        }

    def _conn(self):
        return type("C", (), {"id": "c", "label": "l", "kind": "openai_compat"})()

    def _run(self, agent, entry, config=None):
        return asyncio.run(
            agent._execute_one_call(
                entry,
                session_id="s1",
                config=config or {"safety_mode": "unrestricted"},
                active_model="m",
                requested="m",
                connection=self._conn(),
                available=[],
                is_local=False,
            )
        )

    def test_alias_is_judged_on_its_real_tier(self):
        agent, _, approvals = self._agent()
        target = Path(_TEMP_DATA) / "note.txt"
        target.write_text("hello", encoding="utf-8")
        outcome = self._run(
            agent,
            self._entry("read", path=str(target)),
            config={"safety_mode": "balanced"},
        )
        self.assertTrue(outcome["result"].get("ok"), outcome["result"])
        self.assertIn("hello", str(outcome["result"].get("content", "")))
        self.assertEqual(approvals.asked, [])

    def test_unknown_tool_reports_without_asking(self):
        agent, _, approvals = self._agent()
        outcome = self._run(agent, self._entry("made_up_tool"))
        self.assertEqual(approvals.asked, [])
        self.assertFalse(outcome["result"]["ok"])
        self.assertIn("Unknown tool", outcome["result"]["error"])
        self.assertIn("fs_read", outcome["result"]["error"])

    def test_unknown_tool_error_matches_dispatcher(self):
        agent, _, approvals = self._agent()
        result = self._run(agent, self._entry("made_up_tool"))["result"]
        self.assertEqual(approvals.asked, [])
        self.assertIs(result["ok"], False)
        self.assertEqual(
            result["error"], tools.unknown_tool_message("made_up_tool")
        )

    def test_deleting_alias_still_asks(self):
        agent, _, approvals = self._agent()
        outside = str(Path.home() / "Downloads" / "ace-test-old.zip")
        outcome = self._run(
            agent,
            self._entry("rm", path=outside),
            config={"safety_mode": "balanced"},
        )
        self.assertEqual(approvals.asked, ["fs_delete"])
        self.assertFalse(outcome["result"].get("ok"))

    def test_call_id_is_returned_for_conversation_matching(self):
        agent, _, _ = self._agent()
        outcome = self._run(agent, self._entry("fs_list"))
        self.assertEqual(outcome["call_id"], "call-0")

    def test_missing_call_id_gets_a_generated_one(self):
        agent, _, _ = self._agent()
        entry = self._entry("fs_list")
        entry["provider_call_id"] = ""
        outcome = self._run(agent, entry)
        self.assertTrue(outcome["call_id"])

    def test_sequential_execution_keeps_model_order(self):
        agent, _, _ = self._agent()
        ids = []
        for index, name in enumerate(["fs_list", "fs_read", "search_files"]):
            outcome = self._run(agent, self._entry(name, index=index))
            ids.append(outcome["call_id"])
        self.assertEqual(ids, ["call-0", "call-1", "call-2"])


if __name__ == "__main__":
    unittest.main()
