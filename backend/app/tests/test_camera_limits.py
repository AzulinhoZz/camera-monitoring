import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.auth import get_current_user
from app.cameras import _purge_camera_storage
from app.main import app
from app.zone_store import zone_store


class TestCameraLimits(unittest.TestCase):

    def setUp(self):
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()

    @patch("app.cameras.assert_rtsp_url_allowed")
    @patch("app.cameras.create_client")
    def test_camera_quota_returns_429(self, mock_create_client, _guard):
        app.dependency_overrides[get_current_user] = lambda: {
            "id": "user-1",
            "email": "user@test.com",
            "role": "conductor",
            "organization_id": None,
        }
        owned = [{"id": f"cam-{index}"} for index in range(10)]
        mock_create_client.return_value.table.return_value.select.return_value.eq.return_value.execute.return_value.data = owned

        res = self.client.post(
            "/cameras",
            json={"name": "Nueva", "rtsp_url": "rtsp://camera.example.com/live"},
            headers={"Authorization": "Bearer token"},
        )

        self.assertEqual(res.status_code, 429)
        mock_create_client.return_value.table.return_value.insert.assert_not_called()

    def test_delete_purges_nested_storage_objects(self):
        client = MagicMock()
        storage = client.storage.from_.return_value
        evidence = [{"name": "ev-1.jpg", "id": "1", "metadata": {"mimetype": "image/jpeg"}}]
        folder = [{"name": "2026-11-15", "id": None, "metadata": None}]
        nested = [{"name": "clip-1.mp4", "id": "2", "metadata": {"mimetype": "video/mp4"}}]

        def list_entries(prefix):
            if prefix.endswith("/2026-11-15"):
                return nested
            if prefix == "user-1/cam-1":
                return evidence + folder
            return []

        storage.list.side_effect = list_entries

        _purge_camera_storage(client, "user-1", "cam-1")

        removed = [path for call in storage.remove.call_args_list for path in call.args[0]]
        self.assertIn("user-1/cam-1/ev-1.jpg", removed)
        self.assertIn("user-1/cam-1/2026-11-15/clip-1.mp4", removed)

    @patch("app.zone_store.MAX_ZONES_PER_CAMERA", 1)
    def test_zone_limit_enforced(self):
        polygon = [
            {"x": 0.0, "y": 0.0},
            {"x": 0.5, "y": 0.0},
            {"x": 0.5, "y": 0.5},
        ]
        zone_store._local_zones.clear()
        try:
            with patch.object(zone_store, "_get_supabase_client", return_value=None):
                zone_store.add_zone("cam-limit", "Zona 1", polygon)
                with self.assertRaises(ValueError):
                    zone_store.add_zone("cam-limit", "Zona 2", polygon)
        finally:
            zone_store._local_zones.clear()


if __name__ == "__main__":
    unittest.main()
