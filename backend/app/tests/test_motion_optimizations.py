import unittest

import cv2
import numpy as np

from app.clip_recorder import FrameRingBuffer
from app.motion_detector import MotionDetectorWorker


def blank(width, height, color=128):
    return np.full((height, width, 3), color, dtype=np.uint8)


class TestMotionOptimizations(unittest.TestCase):

    def test_analysis_downscales_and_reports_source_boxes(self):
        worker = MotionDetectorWorker(camera_id="cam_hd", rtsp_url="rtsp://fake", min_area=1500)

        frame1 = blank(1280, 720)
        frame2 = blank(1280, 720)
        cv2.rectangle(frame2, (900, 400), (1100, 600), (255, 255, 255), -1)

        _, _, background = worker.process_frame(frame1, None)
        detected, area, _ = worker.process_frame(frame2, background)

        self.assertTrue(detected)
        self.assertGreaterEqual(area, 1500)
        self.assertEqual(background.shape, (360, 640))
        self.assertTrue(worker.last_motion_boxes)
        x, y, w, h = worker.last_motion_boxes[0]
        self.assertGreater(x, 800)
        self.assertGreater(w, 150)

    def test_shape_change_resets_background_instead_of_crashing(self):
        worker = MotionDetectorWorker(camera_id="cam_shape", rtsp_url="rtsp://fake")
        stale_background = np.zeros((100, 100), dtype=np.uint8)

        detected, area, new_background = worker.process_frame(blank(640, 480), stale_background)

        self.assertFalse(detected)
        self.assertEqual(area, 0)
        self.assertEqual(new_background.shape, (480, 640))

    def test_zone_mask_is_cached_between_frames(self):
        zone = {
            "id": "z1",
            "polygon": [
                {"x": 0.0, "y": 0.0},
                {"x": 0.5, "y": 0.0},
                {"x": 0.5, "y": 0.5},
                {"x": 0.0, "y": 0.5},
            ],
        }
        worker = MotionDetectorWorker(
            camera_id="cam_cache", rtsp_url="rtsp://fake", min_area=500, zones=[zone]
        )

        _, _, background = worker.process_frame(blank(640, 480), None)
        worker.process_frame(blank(640, 480), background)
        first_mask = worker._zone_mask_cache

        worker.process_frame(blank(640, 480), background)

        self.assertIs(worker._zone_mask_cache, first_mask)

    def test_ring_buffer_downscales_stored_frames(self):
        buffer = FrameRingBuffer(maxlen=2, max_width=320)
        buffer.append(blank(1280, 720))

        stored = buffer.get_frames_copy()[0]

        self.assertEqual(stored.shape, (180, 320, 3))


if __name__ == "__main__":
    unittest.main()
