"""Server endpoint smoke tests for image attachments."""
from __future__ import annotations

import base64
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

_TEMP_DATA = tempfile.mkdtemp(prefix="ace-image-endpoints-")
os.environ["ACE_DATA_DIR"] = _TEMP_DATA
os.environ["ACE_WORKSPACE_DIR"] = str(Path(_TEMP_DATA) / "workspace")
os.environ["ACE_SECRET_STORE"] = "memory"
os.environ["ACE_TOKEN"] = "test-token"

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from app import db  # noqa: E402
from app.server import app  # noqa: E402


def _png_data_url() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (32, 16), (255, 0, 0)).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class ImageEndpointTests(unittest.TestCase):
    def setUp(self):
        # Other test modules may import app.config before this module sets
        # ACE_TOKEN, freezing config.TOKEN as "". Force it so auth assertions are
        # testing the guard rather than test import order.
        from app import config as config_mod

        self._previous_token = config_mod.TOKEN
        config_mod.TOKEN = "test-token"
        db.init_db()
        self.client = TestClient(app)
        self.headers = {"x-ace-token": "test-token"}

    def tearDown(self):
        from app import config as config_mod

        config_mod.TOKEN = self._previous_token

    def test_upload_and_file_read_with_header(self):
        res = self.client.post(
            "/api/attachments/image",
            json={"filename": "shot.png", "data_url": _png_data_url()},
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertTrue(body.get("ok"))
        path = body["attachment"]["path"]

        # Header auth works.
        got = self.client.get("/api/attachments/file", params={"path": path}, headers=self.headers)
        self.assertEqual(got.status_code, 200)
        self.assertTrue(got.headers.get("content-type"))

    def test_file_read_allows_query_token_only_for_attachment_endpoint(self):
        res = self.client.post(
            "/api/attachments/image",
            json={"filename": "shot.png", "data_url": _png_data_url()},
            headers=self.headers,
        )
        path = res.json()["attachment"]["path"]

        ok = self.client.get("/api/attachments/file", params={"path": path, "token": "test-token"})
        self.assertEqual(ok.status_code, 200)

        denied = self.client.get("/api/settings", params={"token": "test-token"})
        self.assertEqual(denied.status_code, 401)

    def test_upload_rejects_bad_payload(self):
        res = self.client.post(
            "/api/attachments/image",
            json={"filename": "bad.png", "data_url": "data:image/png;base64,not-base64"},
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 400)

    def test_upload_rejects_corrupt_image(self):
        bad = "data:image/png;base64," + base64.b64encode(b"not an image").decode("ascii")
        res = self.client.post(
            "/api/attachments/image",
            json={"filename": "bad.png", "data_url": bad},
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 400)

    def test_upload_detects_real_mime_not_filename(self):
        buf = io.BytesIO()
        Image.new("RGB", (20, 20), (1, 2, 3)).save(buf, format="JPEG")
        data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        res = self.client.post(
            "/api/attachments/image",
            json={"filename": "fake.png", "data_url": data_url},
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 200)
        att = res.json()["attachment"]
        self.assertEqual(att["mime"], "image/jpeg")
        self.assertTrue(att["path"].lower().endswith(".jpg"))

    def test_file_read_rejects_outside_uploads(self):
        res = self.client.get(
            "/api/attachments/file",
            params={"path": "C:/Windows/win.ini"},
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 404)


if __name__ == "__main__":
    unittest.main()
