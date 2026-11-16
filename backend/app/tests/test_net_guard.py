import os
import socket
import unittest
from unittest.mock import patch

from app.net_guard import assert_host_allowed, assert_rtsp_url_allowed


class TestNetGuard(unittest.TestCase):

    def test_private_host_blocked_by_default(self):
        with patch.dict(os.environ, {"ALLOW_PRIVATE_RTSP_HOSTS": "false"}):
            with patch("app.net_guard.resolve_host", return_value={"10.0.0.5"}):
                with self.assertRaises(ValueError):
                    assert_host_allowed("camera.lan")

    def test_private_host_allowed_with_flag(self):
        with patch.dict(os.environ, {"ALLOW_PRIVATE_RTSP_HOSTS": "true"}):
            with patch("app.net_guard.resolve_host", return_value={"10.0.0.5"}):
                assert_host_allowed("camera.lan")

    def test_public_host_allowed(self):
        with patch.dict(os.environ, {"ALLOW_PRIVATE_RTSP_HOSTS": "false"}):
            with patch("app.net_guard.resolve_host", return_value={"93.184.216.34"}):
                assert_host_allowed("camera.example.com")

    def test_loopback_link_local_and_metadata_blocked(self):
        for address in ("127.0.0.1", "169.254.169.254", "::1"):
            with patch.dict(os.environ, {"ALLOW_PRIVATE_RTSP_HOSTS": "false"}):
                with patch("app.net_guard.resolve_host", return_value={address}):
                    with self.assertRaises(ValueError):
                        assert_host_allowed("evil.example")

    def test_credentials_in_url_are_rejected(self):
        with patch("app.net_guard.assert_host_allowed") as guard:
            with self.assertRaises(ValueError):
                assert_rtsp_url_allowed("rtsp://user:pass@camera.example.com/live")
            guard.assert_not_called()

    def test_unresolvable_host_is_rejected(self):
        with patch.dict(os.environ, {"ALLOW_PRIVATE_RTSP_HOSTS": "false"}):
            with patch(
                "app.net_guard.socket.getaddrinfo",
                side_effect=socket.gaierror("not found"),
            ):
                with self.assertRaises(ValueError):
                    assert_host_allowed("missing.example")


if __name__ == "__main__":
    unittest.main()
