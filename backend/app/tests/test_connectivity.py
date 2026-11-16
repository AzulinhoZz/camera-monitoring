import unittest
from unittest.mock import patch, MagicMock
import numpy as np
from app.connectivity_checker import check_rtsp_connection

class TestConnectivityChecker(unittest.TestCase):

    @patch("app.connectivity_checker._host_port_reachable", return_value=True)
    @patch("cv2.VideoCapture")
    def test_check_rtsp_connection_success(self, mock_cap, mock_reachable):
        mock_instance = MagicMock()
        mock_instance.isOpened.return_value = True
        mock_instance.read.return_value = (True, np.full((100, 100, 3), 128, dtype=np.uint8))
        mock_cap.return_value = mock_instance

        res = check_rtsp_connection("rtsp://10.0.2.2:8554/camara1")
        self.assertTrue(res)

    @patch("app.connectivity_checker._host_port_reachable", return_value=True)
    @patch("cv2.VideoCapture")
    def test_check_rtsp_connection_failure(self, mock_cap, mock_reachable):
        mock_instance = MagicMock()
        mock_instance.isOpened.return_value = False
        mock_cap.return_value = mock_instance

        res = check_rtsp_connection("rtsp://invalid_ip:8554/camara1")
        self.assertFalse(res)

    @patch("app.connectivity_checker._host_port_reachable", return_value=False)
    @patch("cv2.VideoCapture")
    def test_unreachable_host_fails_fast_without_opening_stream(self, mock_cap, mock_reachable):
        """Unreachable hosts must not fall through to OpenCV's blocking 30s open."""
        res = check_rtsp_connection("rtsp://invalid_ip:8554/camara1", timeout_sec=0.5)

        self.assertFalse(res)
        mock_cap.assert_not_called()

if __name__ == "__main__":
    unittest.main()
