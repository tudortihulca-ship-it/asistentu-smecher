"""Vision requests must degrade to extracted text, never kill the turn.

Real failure seen in testing: a relay answered an image request with a 429
"service is busy" error. ACE surfaced a hard error even though it already had
the extracted text for the same image. These tests pin the recovery path.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

# Keep this module from freezing app.config paths/token for other test modules.
_TEMP_DATA = tempfile.mkdtemp(prefix="ace-vision-fallback-")
os.environ.setdefault("ACE_DATA_DIR", _TEMP_DATA)
os.environ.setdefault("ACE_SECRET_STORE", "memory")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import Agent  # noqa: E402
from app.providers.base import ChatChunk, ProviderError  # noqa: E402


class FakeApprovals:
    async def request(self, *args: Any, **kwargs: Any):
        return True, "approved"


def _agent() -> Agent:
    async def emit(_payload: dict) -> None:
        return None

    return Agent(emit, FakeApprovals())  # type: ignore[arg-type]


class StripDirectPayloadsTests(unittest.TestCase):
    def test_removes_image_parts_keeps_text(self):
        conversation = [
            {"role": "system", "content": "sys"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "what is this"},
                    {"type": "text", "text": "OCR: hello"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}},
                ],
            },
        ]
        out = _agent()._strip_direct_payloads(conversation)
        self.assertEqual(out[0], {"role": "system", "content": "sys"})
        self.assertIsInstance(out[1]["content"], str)
        self.assertIn("what is this", out[1]["content"])
        self.assertIn("OCR: hello", out[1]["content"])
        self.assertNotIn("image_url", str(out))

    def test_plain_string_messages_untouched(self):
        conversation = [{"role": "user", "content": "plain text"}]
        out = _agent()._strip_direct_payloads(conversation)
        self.assertEqual(out, conversation)

    def test_appends_extract_context_when_missing(self):
        conversation = [
            {"role": "user", "content": [{"type": "text", "text": "read this"}]}
        ]
        out = _agent()._strip_direct_payloads(conversation, extract_context="OCR: 42")
        self.assertIn("read this", out[0]["content"])
        self.assertIn("OCR: 42", out[0]["content"])

    def test_does_not_duplicate_existing_context(self):
        conversation = [
            {"role": "user", "content": [{"type": "text", "text": "x OCR: 42"}]}
        ]
        out = _agent()._strip_direct_payloads(conversation, extract_context="OCR: 42")
        self.assertEqual(out[0]["content"].count("OCR: 42"), 1)

    def test_no_user_message_is_safe(self):
        conversation = [{"role": "system", "content": "sys"}]
        out = _agent()._strip_direct_payloads(conversation, extract_context="OCR: 1")
        self.assertEqual(out, conversation)


class _FlakyProvider:
    """Fails the first request with a 429, then answers with text."""

    def __init__(self) -> None:
        self.calls: list[list[dict]] = []

    async def chat_stream(self, connection, secret, model, messages, tools, temperature):
        self.calls.append(messages)
        if len(self.calls) == 1:
            raise ProviderError("The service is busy right now.", code="rate_limit", status=429, retryable=True)
        has_image = any(
            isinstance(m.get("content"), list)
            and any(p.get("type") == "image_url" for p in m["content"])
            for m in messages
        )
        if has_image:
            raise AssertionError("retry must not resend image payloads")
        yield ChatChunk(content="Recovered from text.")


class VisionFallbackTests(unittest.TestCase):
    def test_conversation_rebuilt_without_images(self):
        agent = _agent()
        conversation = [
            {"role": "system", "content": "sys"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "describe"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}},
                ],
            },
        ]
        out = agent._strip_direct_payloads(conversation)
        self.assertFalse(
            any(isinstance(m["content"], list) for m in out),
            "no message should still carry image parts",
        )


if __name__ == "__main__":
    unittest.main()
