import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.auth import _resolve_camera_id
from app.main import app
from app.auth import get_current_user

AUTH_HEADERS = {"Authorization": "Bearer mock_token"}
CAMERA = {
    "id": "cam_1",
    "name": "Entrada",
    "rtsp_url": "rtsp://host/live",
    "user_id": "user_123",
}


class TestDetectionPermissions(unittest.TestCase):

    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {
            "id": "user_123",
            "email": "user@test.com",
            "role": "conductor",
            "organization_id": None,
        }

    def tearDown(self):
        app.dependency_overrides.clear()

    def _camera_client(self, mock_create_client):
        client = MagicMock()
        cam_table = MagicMock()
        cam_table.select.return_value.eq.return_value.execute.return_value.data = [CAMERA]
        client.table.return_value = cam_table
        mock_create_client.return_value = client
        return client

    @patch("app.main.motion_manager")
    @patch("app.main.create_client")
    @patch("app.main.can_manage_camera", return_value=True)
    def test_update_action_saves_config_without_starting(
        self, mock_manage, mock_create_client, mock_motion_manager
    ):
        self._camera_client(mock_create_client)
        mock_motion_manager.update_detector_config.return_value = {
            "is_active": False,
            "camera_id": "cam_1",
        }

        res = self.client.post(
            "/cameras/cam_1/detect-motion",
            json={"action": "update", "sensitivity_preset": "medium"},
            headers=AUTH_HEADERS,
        )

        self.assertEqual(res.status_code, 200)
        mock_motion_manager.update_detector_config.assert_called_once()
        mock_motion_manager.start_detector.assert_not_called()

    @patch("app.main.motion_manager")
    @patch("app.main.can_manage_camera", return_value=False)
    def test_start_requires_manage_permission(self, mock_manage, mock_motion_manager):
        res = self.client.post(
            "/cameras/cam_1/detect-motion",
            json={"action": "start"},
            headers=AUTH_HEADERS,
        )

        self.assertEqual(res.status_code, 404)
        mock_motion_manager.start_detector.assert_not_called()

    @patch("app.main.zone_store")
    @patch("app.main.has_camera_access", return_value=True)
    def test_list_zones_allows_read_access(self, mock_access, mock_zone_store):
        mock_zone_store.get_zones.return_value = []

        res = self.client.get("/cameras/cam_1/zones", headers=AUTH_HEADERS)

        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["total"], 0)

    @patch("app.main.has_camera_access", return_value=False)
    def test_list_zones_rejects_missing_access(self, mock_access):
        res = self.client.get("/cameras/cam_1/zones", headers=AUTH_HEADERS)

        self.assertEqual(res.status_code, 404)

    @patch("app.main.zone_store")
    @patch("app.main.can_manage_camera", return_value=False)
    def test_create_zone_requires_manage_permission(self, mock_manage, mock_zone_store):
        res = self.client.post(
            "/cameras/cam_1/zones",
            json={
                "name": "Zona",
                "polygon": [
                    {"x": 0.1, "y": 0.1},
                    {"x": 0.8, "y": 0.1},
                    {"x": 0.5, "y": 0.8},
                ],
            },
            headers=AUTH_HEADERS,
        )

        self.assertEqual(res.status_code, 404)
        mock_zone_store.add_zone.assert_not_called()


class TestEventCreationPermissions(unittest.TestCase):

    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {
            "id": "user_123",
            "email": "user@test.com",
            "role": "conductor",
            "organization_id": None,
        }

    def tearDown(self):
        app.dependency_overrides.clear()

    @patch("app.events.create_client")
    @patch("app.events.can_manage_camera", return_value=False)
    def test_read_only_grant_cannot_create_event(self, mock_manage, mock_create_client):
        res = self.client.post(
            "/events",
            json={"camera_id": "cam_1", "description": "inyectado"},
            headers=AUTH_HEADERS,
        )

        self.assertEqual(res.status_code, 403)
        mock_create_client.assert_not_called()

    @patch("app.events.create_client")
    @patch("app.events.can_manage_camera", return_value=True)
    def test_insert_failure_returns_500_without_name_error(self, mock_manage, mock_create_client):
        client = MagicMock()
        client.table.return_value.insert.return_value.execute.side_effect = RuntimeError("db down")
        mock_create_client.return_value = client

        res = self.client.post(
            "/events",
            json={"camera_id": "cam_1", "description": "Movimiento"},
            headers=AUTH_HEADERS,
        )

        self.assertEqual(res.status_code, 500)
        self.assertEqual(res.json()["detail"], "Error al crear el evento")


class TestStreamPathResolution(unittest.TestCase):

    def test_ambiguous_rtsp_path_is_rejected(self):
        cameras = [
            {"id": "abcdef123", "rtsp_url": "rtsp://host/live"},
            {"id": "abcdef456", "rtsp_url": "rtsp://other/live"},
        ]

        self.assertIsNone(_resolve_camera_id(cameras, "live"))

    def test_identity_paths_are_unique(self):
        cameras = [
            {"id": "abcdef123", "rtsp_url": "rtsp://host/live"},
            {"id": "abcdef456", "rtsp_url": "rtsp://other/live"},
        ]

        self.assertEqual(_resolve_camera_id(cameras, "abcdef123"), "abcdef123")
        self.assertEqual(_resolve_camera_id(cameras, "cam_abcdef12"), "abcdef123")

    def test_single_rtsp_path_match_is_accepted(self):
        cameras = [
            {"id": "abcdef123", "rtsp_url": "rtsp://host/camara1"},
            {"id": "abcdef456", "rtsp_url": "rtsp://other/live"},
        ]

        self.assertEqual(_resolve_camera_id(cameras, "camara1"), "abcdef123")


if __name__ == "__main__":
    unittest.main()
