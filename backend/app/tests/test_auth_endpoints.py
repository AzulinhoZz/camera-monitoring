import os
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

import app.main as main_module
from app.main import app


class FakeAuthError(Exception):
    def __init__(self, message, status=None, code=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


class TestAuthEndpoints(unittest.TestCase):
    def setUp(self):
        main_module._rate_buckets.clear()
        self.client = TestClient(app)

    def _login(self, email="user@test.com", password="password123"):
        return self.client.post("/auth/login", json={"email": email, "password": password})

    @patch.dict(os.environ, {"SUPABASE_URL": "https://test.supabase.co", "SUPABASE_ANON_KEY": "test-anon-key"})
    @patch("app.auth.create_client")
    def test_login_invalid_credentials_returns_401(self, mock_create_client):
        mock_client = MagicMock()
        mock_client.auth.sign_in_with_password.side_effect = FakeAuthError(
            "Invalid login credentials", status=400, code="invalid_credentials"
        )
        mock_create_client.return_value = mock_client

        res = self._login()

        self.assertEqual(res.status_code, 401)
        self.assertEqual(res.json()["detail"], "Correo o contraseña incorrectos")

    @patch.dict(os.environ, {"SUPABASE_URL": "https://test.supabase.co", "SUPABASE_ANON_KEY": "test-anon-key"})
    @patch("app.auth.create_client")
    def test_login_infrastructure_failure_returns_503(self, mock_create_client):
        mock_client = MagicMock()
        mock_client.auth.sign_in_with_password.side_effect = FakeAuthError(
            "nodename nor servname provided, or not known", status=None
        )
        mock_create_client.return_value = mock_client

        res = self._login()

        self.assertEqual(res.status_code, 503)
        self.assertIn("no está disponible", res.json()["detail"])

    @patch.dict(os.environ, {"SUPABASE_URL": "https://test.supabase.co", "SUPABASE_ANON_KEY": "test-anon-key"})
    @patch("app.auth.create_client")
    def test_login_email_not_confirmed_returns_403(self, mock_create_client):
        mock_client = MagicMock()
        mock_client.auth.sign_in_with_password.side_effect = FakeAuthError(
            "Email not confirmed", status=400, code="email_not_confirmed"
        )
        mock_create_client.return_value = mock_client

        res = self._login()

        self.assertEqual(res.status_code, 403)
        self.assertIn("confirmar tu correo", res.json()["detail"])

    @patch.dict(os.environ, {"SUPABASE_URL": "https://test.supabase.co", "SUPABASE_ANON_KEY": "test-anon-key"})
    @patch("app.auth.create_client")
    def test_login_success_returns_tokens(self, mock_create_client):
        user = MagicMock()
        user.id = "user-1"
        user.email = "user@test.com"
        user.user_metadata = {"full_name": "Usuario"}
        session = MagicMock()
        session.access_token = "access-token"
        session.refresh_token = "refresh-token"
        result = MagicMock()
        result.user = user
        result.session = session

        mock_client = MagicMock()
        mock_client.auth.sign_in_with_password.return_value = result
        mock_create_client.return_value = mock_client

        with patch("app.auth.get_user_profile", return_value={
            "id": "user-1",
            "email": "user@test.com",
            "full_name": "Usuario",
            "role": "conductor",
            "organization_id": None,
        }):
            res = self._login()

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["access_token"], "access-token")
        self.assertEqual(body["refresh_token"], "refresh-token")
        self.assertEqual(body["user"]["role"], "conductor")

    @patch.dict(
        os.environ,
        {"SUPABASE_URL": "https://test.supabase.co", "SUPABASE_ANON_KEY": "", "SUPABASE_SECRET_KEY": ""},
    )
    def test_login_without_any_key_returns_503(self):
        res = self._login()

        self.assertEqual(res.status_code, 503)
        self.assertIn("no está configurado", res.json()["detail"])

    @patch.dict(
        os.environ,
        {"SUPABASE_URL": "https://test.supabase.co", "SUPABASE_ANON_KEY": "", "SUPABASE_SECRET_KEY": "test-secret-key"},
    )
    @patch("app.auth.create_client")
    def test_login_falls_back_to_secret_key(self, mock_create_client):
        user = MagicMock()
        user.id = "user-1"
        user.email = "user@test.com"
        user.user_metadata = None
        session = MagicMock()
        session.access_token = "access-token"
        session.refresh_token = "refresh-token"
        result = MagicMock()
        result.user = user
        result.session = session

        mock_client = MagicMock()
        mock_client.auth.sign_in_with_password.return_value = result
        mock_create_client.return_value = mock_client

        with patch("app.auth.get_user_profile", return_value={
            "id": "user-1",
            "email": "user@test.com",
            "full_name": "Conductor",
            "role": "conductor",
            "organization_id": None,
        }):
            res = self._login()

        self.assertEqual(res.status_code, 200)
        mock_create_client.assert_called_once_with("https://test.supabase.co", "test-secret-key")

    @patch.dict(os.environ, {"SUPABASE_URL": "https://test.supabase.co", "SUPABASE_ANON_KEY": "test-anon-key"})
    @patch("app.auth.create_client")
    def test_current_user_infrastructure_failure_returns_503(self, mock_create_client):
        mock_client = MagicMock()
        mock_client.auth.get_user.side_effect = FakeAuthError("connection error", status=None)
        mock_create_client.return_value = mock_client

        res = self.client.get("/auth/me", headers={"Authorization": "Bearer token"})

        self.assertEqual(res.status_code, 503)

    @patch.dict(os.environ, {"SUPABASE_URL": "https://test.supabase.co", "SUPABASE_ANON_KEY": "test-anon-key"})
    @patch("app.auth.create_client")
    def test_current_user_invalid_token_returns_401(self, mock_create_client):
        mock_client = MagicMock()
        mock_client.auth.get_user.side_effect = FakeAuthError(
            "invalid JWT", status=401, code="invalid_jwt"
        )
        mock_create_client.return_value = mock_client

        res = self.client.get("/auth/me", headers={"Authorization": "Bearer invalid"})

        self.assertEqual(res.status_code, 401)

    @patch.dict(os.environ, {"SUPABASE_URL": "https://test.supabase.co", "SUPABASE_ANON_KEY": "test-anon-key"})
    @patch("app.auth.create_client")
    def test_register_returns_nested_session(self, mock_create_client):
        user = MagicMock()
        user.id = "user-2"
        user.email = "new@test.com"
        user.user_metadata = {"full_name": "Nuevo"}
        session = MagicMock()
        session.access_token = "new-access"
        session.refresh_token = "new-refresh"
        result = MagicMock()
        result.user = user
        result.session = session

        mock_client = MagicMock()
        mock_client.auth.sign_up.return_value = result
        mock_create_client.return_value = mock_client

        with patch("app.auth.get_user_profile", return_value={
            "id": "user-2",
            "email": "new@test.com",
            "full_name": "Nuevo",
            "role": "conductor",
            "organization_id": None,
        }):
            res = self.client.post("/auth/register", json={
                "full_name": "Nuevo",
                "email": "new@test.com",
                "password": "password123",
            })

        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.json()["session"]["access_token"], "new-access")


if __name__ == "__main__":
    unittest.main()
