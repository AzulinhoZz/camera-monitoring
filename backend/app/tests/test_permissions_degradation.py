import unittest
from unittest.mock import MagicMock, patch

from app.permissions import has_camera_access

ORG_COLUMN_ERROR = Exception(
    "{'message': 'column cameras.organization_id does not exist', 'code': '42703'}"
)


def _client(
    owner_id: str,
    exists: bool = True,
    ownership_raises: bool = False,
    org_camera_id=None,
    org_raises: bool = False,
    granted: bool = False,
):
    """Mock Supabase client matching the queries issued by has_camera_access."""
    client = MagicMock()
    cameras = MagicMock()

    def select(columns):
        chain = MagicMock()
        execute = chain.eq.return_value.execute
        if columns == "id, user_id":
            if ownership_raises:
                execute.side_effect = Exception("boom")
            else:
                execute.return_value.data = (
                    [{"id": "cam_1", "user_id": owner_id}] if exists else []
                )
        elif org_raises:
            execute.side_effect = ORG_COLUMN_ERROR
        else:
            execute.return_value.data = [{"organization_id": org_camera_id}]
        return chain

    cameras.select.side_effect = select

    grants = MagicMock()
    grants.select.return_value.eq.return_value.eq.return_value.execute.return_value.data = (
        [{"id": "grant_1"}] if granted else []
    )

    client.table.side_effect = lambda name: cameras if name == "cameras" else grants
    return client


def _user(role: str = "conductor", org_id=None):
    return {"id": "user_1", "role": role, "organization_id": org_id}


class TestPermissionsWithoutOrgSchema(unittest.TestCase):
    """Migration 009 may not be applied yet; ownership checks must keep working."""

    @patch("app.permissions.get_supabase_client")
    def test_owner_has_access_without_org_columns(self, mock_get_client):
        mock_get_client.return_value = _client(owner_id="user_1", org_raises=True)

        self.assertTrue(has_camera_access(_user(), "cam_1"))

    @patch("app.permissions.get_supabase_client")
    def test_non_owner_denied_when_org_query_fails(self, mock_get_client):
        mock_get_client.return_value = _client(owner_id="someone_else", org_raises=True)

        self.assertFalse(
            has_camera_access(_user(role="administrador_flota", org_id="org_1"), "cam_1")
        )

    @patch("app.permissions.get_supabase_client")
    def test_missing_camera_is_denied(self, mock_get_client):
        mock_get_client.return_value = _client(owner_id="user_1", exists=False)

        self.assertFalse(has_camera_access(_user(), "cam_1"))

    @patch("app.permissions.get_supabase_client")
    def test_ownership_query_error_denies_access(self, mock_get_client):
        mock_get_client.return_value = _client(owner_id="user_1", ownership_raises=True)

        self.assertFalse(has_camera_access(_user(), "cam_1"))

    @patch("app.permissions.get_supabase_client")
    def test_fleet_admin_access_with_org_columns(self, mock_get_client):
        mock_get_client.return_value = _client(owner_id="someone_else", org_camera_id="org_1")

        self.assertTrue(
            has_camera_access(_user(role="administrador_flota", org_id="org_1"), "cam_1")
        )

    @patch("app.permissions.get_supabase_client")
    def test_grant_gives_access_to_non_owner(self, mock_get_client):
        mock_get_client.return_value = _client(owner_id="someone_else", granted=True)

        self.assertTrue(has_camera_access(_user(), "cam_1"))


if __name__ == "__main__":
    unittest.main()
