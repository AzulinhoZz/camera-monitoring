import os
import unittest
from unittest.mock import patch

from app.cameras import _format_camera


class TestCameraFormatting(unittest.TestCase):

    @patch("app.cameras.config_store.get_config")
    def test_hls_url_is_configurable_for_physical_devices(self, mock_get_config):
        mock_get_config.return_value = {"motion_enabled": True}

        with patch.dict(os.environ, {"HLS_BASE_URL": "http://192.168.1.50:8888/"}):
            camera = _format_camera({
                "id": "abcdef123456",
                "name": "Entrada",
                "rtsp_url": "rtsp://camera.local:554/live",
            })

        self.assertEqual(camera["stream_path"], "live")
        self.assertEqual(camera["hls_url"], "http://192.168.1.50:8888/live/index.m3u8")

    @patch("app.cameras.config_store.get_config")
    def test_camera_without_path_falls_back_to_stable_id(self, mock_get_config):
        mock_get_config.return_value = {"motion_enabled": True}

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HLS_BASE_URL", None)
            camera = _format_camera({
                "id": "abcdef123456",
                "name": "Patio",
                "rtsp_url": "rtsp://camera.local:554",
            })

        self.assertEqual(camera["stream_path"], "cam_abcdef12")
        self.assertEqual(camera["hls_url"], "http://10.0.2.2:8888/cam_abcdef12/index.m3u8")


if __name__ == "__main__":
    unittest.main()
