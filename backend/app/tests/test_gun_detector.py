import os
import unittest
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

from app.gun_detector import GunDetector, WeaponDetection, annotate_frame
from app.motion_detector import MotionDetectorWorker

MODEL_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "models",
    "gun_detector.onnx",
)


def make_worker(**kwargs):
    defaults = {
        "camera_id": "cam_test",
        "rtsp_url": "rtsp://fake",
        "gun_detector": FakeGunDetector([]),
        "gun_scan_interval": 0.0,
        "gun_alert_cooldown_seconds": 10.0,
        "cooldown_seconds": 0.0,
    }
    defaults.update(kwargs)
    return RecordingWorker(**defaults)


class FakeGunDetector:
    def __init__(self, detections):
        self.detections = detections
        self.available = True

    def detect(self, frame):
        return self.detections


class RecordingWorker(MotionDetectorWorker):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.events = []

    def log_event_to_db(self, description, frame=None, event_type="motion_detected"):
        self.events.append((description, event_type, frame))


class TestGunDetectorPostprocess(unittest.TestCase):
    def build_detector(self):
        return GunDetector(
            model_path="/nonexistent/model.onnx",
            class_names=["pistol", "knife"],
            confidence=0.4,
        )

    def test_maps_box_and_keeps_firearm(self):
        detector = self.build_detector()
        predictions = np.zeros((1, 6, 2), dtype=np.float32)
        predictions[0, :, 0] = [320, 320, 100, 100, 0.9, 0.1]
        predictions[0, :, 1] = [100, 100, 50, 50, 0.2, 0.1]

        detections = detector._postprocess(predictions, 1.0, 0, 0, 640, 640)

        self.assertEqual(len(detections), 1)
        self.assertEqual(detections[0].class_name, "pistol")
        self.assertEqual(detections[0].label, "pistola")
        self.assertAlmostEqual(detections[0].confidence, 0.9, places=5)
        self.assertEqual(detections[0].box, (270, 270, 370, 370))

    def test_ignores_classes_not_in_alert_list(self):
        detector = self.build_detector()
        predictions = np.zeros((1, 6, 1), dtype=np.float32)
        predictions[0, :, 0] = [320, 320, 100, 100, 0.1, 0.9]

        self.assertEqual(detector._postprocess(predictions, 1.0, 0, 0, 640, 640), [])

    def test_accepts_transposed_output(self):
        detector = self.build_detector()
        predictions = np.zeros((1, 2, 6), dtype=np.float32)
        predictions[0, 0] = [320, 320, 100, 100, 0.9, 0.1]
        predictions[0, 1] = [100, 100, 50, 50, 0.2, 0.1]

        detections = detector._postprocess(predictions, 1.0, 0, 0, 640, 640)

        self.assertEqual(len(detections), 1)
        self.assertEqual(detections[0].box, (270, 270, 370, 370))

    def test_letterbox_padding_is_removed_from_boxes(self):
        detector = self.build_detector()
        predictions = np.zeros((1, 6, 1), dtype=np.float32)
        # 320x320 content centered in 640x640 (pad 160, ratio 2.0)
        predictions[0, :, 0] = [320, 320, 100, 100, 0.9, 0.1]

        detections = detector._postprocess(predictions, 2.0, 160, 160, 320, 320)

        self.assertEqual(len(detections), 1)
        self.assertEqual(detections[0].box, (55, 55, 105, 105))

    def test_missing_model_returns_no_detections(self):
        detector = self.build_detector()

        self.assertFalse(detector.available)
        self.assertEqual(detector.detect(np.zeros((480, 640, 3), dtype=np.uint8)), [])


class TestGunDetectorBundle(unittest.TestCase):
    def test_bundled_model_loads_and_scores_blank_frame(self):
        if not os.path.isfile(MODEL_PATH):
            self.skipTest("bundled gun model not present")

        detector = GunDetector(model_path=MODEL_PATH)

        self.assertTrue(detector._ensure_net())
        self.assertEqual(detector.detect(np.zeros((480, 640, 3), dtype=np.uint8)), [])


class TestAnnotateFrame(unittest.TestCase):
    def test_draws_red_box_and_label(self):
        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        detection = WeaponDetection("pistol", "pistola", 0.87, (50, 60, 150, 160))

        annotated = annotate_frame(frame, [detection])

        self.assertGreater(int(annotated.sum()), int(frame.sum()))
        red_pixels = np.count_nonzero((annotated[:, :, 2] > 200) & (annotated[:, :, 0] < 50))
        self.assertGreater(red_pixels, 0)


class TestMotionWorkerWithWeapons(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((480, 640, 3), dtype=np.uint8)

    def test_weapon_logs_gun_event_with_annotated_frame(self):
        weapon = WeaponDetection("pistol", "pistola", 0.87, (100, 100, 200, 200))
        worker = make_worker(gun_detector=FakeGunDetector([weapon]))

        worker._handle_motion(self.frame, motion_detected=True, max_area=9000)

        self.assertEqual(len(worker.events), 1)
        description, event_type, frame = worker.events[0]
        self.assertEqual(event_type, "gun_detected")
        self.assertIn("Posible arma detectada", description)
        self.assertIn("87%", description)
        self.assertEqual(frame.shape, self.frame.shape)
        self.assertGreater(int(frame.sum()), 0)

    def test_weapon_cooldown_suppresses_motion_alerts(self):
        weapon = WeaponDetection("pistol", "pistola", 0.87, (100, 100, 200, 200))
        worker = make_worker(gun_detector=FakeGunDetector([weapon]))

        worker._handle_motion(self.frame, motion_detected=True, max_area=9000)
        worker._handle_motion(self.frame, motion_detected=True, max_area=9000)

        self.assertEqual(len(worker.events), 1)
        self.assertEqual(worker.events[0][1], "gun_detected")

    def test_motion_event_when_no_weapon(self):
        worker = make_worker()

        worker._handle_motion(self.frame, motion_detected=True, max_area=9000)

        self.assertEqual(len(worker.events), 1)
        self.assertEqual(worker.events[0][1], "motion_detected")

    def test_no_event_without_motion(self):
        weapon = WeaponDetection("pistol", "pistola", 0.87, (100, 100, 200, 200))
        worker = make_worker(gun_detector=FakeGunDetector([weapon]))

        worker._handle_motion(self.frame, motion_detected=False, max_area=0)

        self.assertEqual(worker.events, [])

    def test_gun_event_uses_gun_push_and_event_type(self):
        worker = MotionDetectorWorker(
            camera_id="cam_test",
            rtsp_url="rtsp://fake",
            gun_detector=FakeGunDetector([]),
        )
        client = MagicMock()
        cameras_table = MagicMock()
        cameras_table.select.return_value.eq.return_value.execute.return_value.data = [
            {"id": "cam_test", "name": "Entrada", "user_id": "user_1"}
        ]
        events_table = MagicMock()
        events_table.insert.return_value.execute.return_value.data = [{"id": "ev_gun"}]
        client.table.side_effect = lambda name: cameras_table if name == "cameras" else events_table

        with patch("app.motion_detector.create_client", return_value=client), \
             patch("app.motion_detector.dispatch_evidence_upload"), \
             patch("app.motion_detector.dispatch_clip_recording"), \
             patch("app.motion_detector.send_motion_push_notification") as motion_push, \
             patch("app.motion_detector.send_gun_push_notification") as gun_push:
            worker.log_event_to_db(
                "Posible arma detectada (pistola, 87% de confianza)",
                frame=self.frame,
                event_type="gun_detected",
            )

        events_table.insert.assert_called_once_with({
            "camera_id": "cam_test",
            "event_type": "gun_detected",
            "description": "Posible arma detectada (pistola, 87% de confianza)",
        })
        gun_push.assert_called_once()
        motion_push.assert_not_called()


if __name__ == "__main__":
    unittest.main()
