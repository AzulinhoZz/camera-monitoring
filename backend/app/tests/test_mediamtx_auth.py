import os
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

import app.auth as auth_module
from app.auth import _camera_paths, _resolve_camera_id
from app.main import app


class TestMediaMTXAuth(unittest.TestCase):

    def setUp(self):
        auth_module._mediamtx_auth_cache.clear()
        self.client = TestClient(app)

    def _user(self):
        user = MagicMock()
        user.id = "user-1"
        user.email = "user@test.com"
        user.user_metadata = {"full_name": "Usuario"}
        return user

    def _profile(self):
        return {
            "id": "user-1",
            "email": "user@test.com",
            "full_name": "Usuario",
            "role": "conductor",
            "organization_id": None,
        }

    def test_camera_paths_include_overlay_suffix(self):
        camera = {"id": "abcdef123456", "rtsp_url": "rtsp://host/live"}
        paths = _camera_paths(camera)

        self.assertIn("abcdef123456_live", paths)
        self.assertIn("live_live", paths)
        self.assertIn("live", paths)

    def test_live_path_resolves_to_camera(self):
        cameras = [{"id": "abcdef123456", "rtsp_url": "rtsp://host/live"}]

        self.assertEqual(_resolve_camera_id(cameras, "abcdef123456_live"), "abcdef123456")
        self.assertEqual(_resolve_camera_id(cameras, "live_live"), "abcdef123456")

    @patch("app.auth.has_camera_access", return_value=True)
    @patch("app.auth.get_user_profile")
    @patch("app.auth._auth_client")
    @patch("app.auth._service_client")
    def test_bearer_token_field_authorizes_overlay_path(
        self, service_client, auth_client, get_profile, _has_access
    ):
        auth_client.return_value.auth.get_user.return_value.user = self._user()
        get_profile.return_value = self._profile()
        service_client.return_value.table.return_value.select.return_value.execute.return_value.data = [
            {"id": "abcdef123456", "rtsp_url": "rtsp://host/live"}
        ]

        res = self.client.post(
            "/auth/mediamtx",
            json={"token": "supabase-token", "path": "abcdef123456_live", "action": "read"},
        )

        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "authorized")

    @patch("app.auth.has_camera_access", return_value=True)
    @patch("app.auth.get_user_profile")
    @patch("app.auth._auth_client")
    @patch("app.auth._service_client")
    def test_positive_authorization_is_cached(
        self, service_client, auth_client, get_profile, has_access
    ):
        auth_client.return_value.auth.get_user.return_value.user = self._user()
        get_profile.return_value = self._profile()
        service_client.return_value.table.return_value.select.return_value.execute.return_value.data = [
            {"id": "abcdef123456", "rtsp_url": "rtsp://host/live"}
        ]
        payload = {"token": "cached-token", "path": "abcdef123456", "action": "read"}

        first = self.client.post("/auth/mediamtx", json=payload)
        self.assertEqual(first.status_code, 200)

        has_access.return_value = False
        second = self.client.post("/auth/mediamtx", json=payload)

        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["status"], "authorized")

    def test_publish_to_overlay_path_requires_secret(self):
        secret = "p" * 40
        with patch.dict(os.environ, {"MEDIAMTX_PUBLISH_SECRET": secret}):
            with patch("app.auth._service_client") as service_client:
                service_client.return_value.table.return_value.select.return_value.execute.return_value.data = [
                    {"id": "abcdef123456", "rtsp_url": "rtsp://host/live"}
                ]

                res = self.client.post(
                    "/auth/mediamtx",
                    json={
                        "action": "publish",
                        "path": "abcdef123456_live",
                        "password": secret,
                    },
                )

        self.assertEqual(res.status_code, 200)

    @patch("app.auth.has_camera_access", return_value=True)
    @patch("app.auth.get_user_profile")
    @patch("app.auth._auth_client")
    @patch("app.auth._service_client")
    def test_unauthorized_path_returns_404(
        self, service_client, auth_client, get_profile, _has_access
    ):
        auth_client.return_value.auth.get_user.return_value.user = self._user()
        get_profile.return_value = self._profile()
        service_client.return_value.table.return_value.select.return_value.execute.return_value.data = [
            {"id": "other-camera", "rtsp_url": "rtsp://host/other"}
        ]

        res = self.client.post(
            "/auth/mediamtx",
            json={"token": "token", "path": "unknown-camera", "action": "read"},
        )

        self.assertEqual(res.status_code, 404)


if __name__ == "__main__":
    unittest.main()
