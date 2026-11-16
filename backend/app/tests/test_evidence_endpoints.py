import unittest
from unittest.mock import patch, MagicMock
from fastapi.testclient import TestClient
from app.main import app
from app.auth import get_current_user

class TestEvidenceEndpoints(unittest.TestCase):

    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"id": "user_123", "email": "user@test.com", "role": "conductor", "organization_id": None}

    def tearDown(self):
        app.dependency_overrides.clear()

    @patch("app.events.has_camera_access")
    @patch("app.events.create_client")
    def test_get_event_evidence_available(self, mock_create_client, mock_has_access):
        mock_has_access.return_value = True
        mock_client = MagicMock()
        mock_create_client.return_value = mock_client

        mock_t = MagicMock()
        mock_t.select.return_value.eq.return_value.execute.return_value.data = [
            {"id": "ev_1", "camera_id": "cam_1", "evidence_path": "user_123/cam_1/ev_1.jpg"}
        ]
        mock_client.table.return_value = mock_t
        mock_client.storage.from_.return_value.create_signed_url.return_value = "https://supabase.co/signed-url.jpg"

        res = self.client.get("/events/ev_1/evidence", headers={"Authorization": "Bearer mock_token"})
        self.assertEqual(res.status_code, 200)
        json_data = res.json()
        self.assertTrue(json_data["has_evidence"])
        self.assertEqual(json_data["signed_url"], "https://supabase.co/signed-url.jpg")

    @patch("app.events.create_client")
    def test_get_event_evidence_not_found(self, mock_create_client):
        mock_client = MagicMock()
        mock_create_client.return_value = mock_client

        mock_client.table.return_value.select.return_value.eq.return_value.execute.return_value.data = []

        res = self.client.get("/events/non_existent_ev/evidence", headers={"Authorization": "Bearer mock_token"})
        self.assertEqual(res.status_code, 404)

    @patch("app.events.create_client")
    @patch("app.events.get_authorized_camera_ids")
    def test_list_events_exposes_media_and_review_fields(self, mock_auth_ids, mock_create_client):
        mock_auth_ids.return_value = ["cam_1"]
        client = MagicMock()
        mock_create_client.return_value = client

        cameras_table = MagicMock()
        cameras_table.select.return_value.in_.return_value.execute.return_value.data = [
            {"id": "cam_1", "name": "Entrada"}
        ]
        events_table = MagicMock()
        events_table.select.return_value.in_.return_value.order.return_value.limit.return_value.execute.return_value.data = [{
            "id": "ev_1",
            "camera_id": "cam_1",
            "event_type": "motion_detected",
            "detected_at": "2026-11-06T10:00:00+00:00",
            "description": "Movimiento detectado",
            "evidence_path": "user_123/cam_1/ev_1.jpg",
            "clip_path": "user_123/cam_1/ev_1.mp4",
            "is_protected": True,
            "review_status": "reviewed_ok",
            "reviewed_at": "2026-11-06T10:05:00+00:00",
        }]
        client.table.side_effect = lambda name: cameras_table if name == "cameras" else events_table

        res = self.client.get("/events", headers={"Authorization": "Bearer mock_token"})

        self.assertEqual(res.status_code, 200)
        event = res.json()["events"][0]
        self.assertTrue(event["has_evidence"])
        self.assertTrue(event["has_clip"])
        self.assertTrue(event["is_protected"])
        self.assertEqual(event["review_status"], "reviewed_ok")

        selected_columns = events_table.select.call_args.args[0]
        for column in ("evidence_path", "clip_path", "is_protected", "review_status", "reviewed_at"):
            self.assertIn(column, selected_columns)

if __name__ == "__main__":
    unittest.main()
