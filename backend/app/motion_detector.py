import os
import time
import logging
import threading
from typing import Dict, List, Optional, Tuple, Any
import cv2
import numpy as np
from supabase import create_client

from app.camera_config import config_store
from app.clip_recorder import FrameRingBuffer, dispatch_clip_recording
from app.evidence_uploader import dispatch_evidence_upload
from app.gun_detector import GunDetector, WeaponDetection, annotate_frame, create_gun_detector_from_env
from app.live_overlay import (
    AnnotatedStreamPublisher,
    enabled as overlay_enabled,
    overlay_path as live_overlay_path,
    path_from_rtsp,
)
from app.notifications import send_gun_push_notification, send_motion_push_notification
from app.schedule_evaluator import is_schedule_active
from app.zone_store import zone_store

logger = logging.getLogger("motion_detector")
logging.basicConfig(level=logging.INFO)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


# Keep OpenCV's FFmpeg reader from buffering frames: the annotated overlay is
# republished live, so accumulated frames would show up as playback delay.
_CAPTURE_OPTIONS = "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay|max_delay;0"


def _open_capture(rtsp_url: str) -> "cv2.VideoCapture":
    os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", _CAPTURE_OPTIONS)
    cap = cv2.VideoCapture(rtsp_url)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap


class MotionDetectorWorker(threading.Thread):
    def __init__(
        self,
        camera_id: str,
        rtsp_url: str,
        min_area: int = 1500,
        threshold: int = 25,
        cooldown_seconds: float = 5.0,
        sensitivity_preset: str = "medium",
        schedule_type: str = "24/7",
        schedule_days: Optional[List[str]] = None,
        start_time: str = "00:00:00",
        end_time: str = "23:59:59",
        timezone: str = "America/Mexico_City",
        frame_interval: float = 0.1,
        zones: Optional[List[Dict[str, Any]]] = None,
        gun_detector: Optional[GunDetector] = None,
        gun_alert_cooldown_seconds: Optional[float] = None,
        gun_scan_interval: Optional[float] = None,
    ):
        super().__init__(daemon=True)
        self.camera_id = camera_id
        self.rtsp_url = rtsp_url
        self.min_area = min_area
        self.threshold = threshold
        self.cooldown_seconds = cooldown_seconds
        self.sensitivity_preset = sensitivity_preset
        self.schedule_type = schedule_type
        self.schedule_days = schedule_days or ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        self.start_time = start_time
        self.end_time = end_time
        self.timezone = timezone
        self.frame_interval = frame_interval
        self.zones = zones or []
        self.analysis_max_width = max(160, int(_env_float("MOTION_PROCESS_MAX_WIDTH", 640)))
        self.ring_buffer = FrameRingBuffer(
            maxlen=75,
            max_width=max(160, int(_env_float("CLIP_FRAME_MAX_WIDTH", 640))),
        )
        self.latest_frame: Optional[np.ndarray] = None
        self.running = True
        self.last_event_time = 0.0
        self._zone_mask_cache_key: Optional[tuple] = None
        self._zone_mask_cache: Optional[np.ndarray] = None
        self._schedule_cache_key: Optional[tuple] = None
        self._schedule_cache_value = True
        self._schedule_cache_at = 0.0
        self._motion_dispatch_lock = threading.Lock()

        self.gun_detector = gun_detector if gun_detector is not None else create_gun_detector_from_env()
        self.gun_alert_cooldown_seconds = (
            gun_alert_cooldown_seconds
            if gun_alert_cooldown_seconds is not None
            else _env_float("GUN_ALERT_COOLDOWN_SECONDS", 15.0)
        )
        self.gun_scan_interval = (
            gun_scan_interval
            if gun_scan_interval is not None
            else _env_float("GUN_DETECTION_SCAN_INTERVAL_SECONDS", 1.0)
        )
        self.last_gun_event_time = 0.0
        self._last_gun_scan = 0.0

        self.overlay_publisher: Optional[AnnotatedStreamPublisher] = None
        if overlay_enabled():
            self.overlay_publisher = AnnotatedStreamPublisher(
                stream_path=live_overlay_path(path_from_rtsp(rtsp_url, camera_id)),
            )
        self.overlay_scan_interval = _env_float("LIVE_OVERLAY_INFERENCE_INTERVAL", 0.3)
        self.overlay_detection_ttl = _env_float("LIVE_OVERLAY_DETECTION_TTL", 1.0)
        self._live_detections: List[WeaponDetection] = []
        self._live_detections_at = 0.0
        self._last_overlay_scan = 0.0
        self._last_overlay_publish = 0.0
        self.last_motion_boxes: List[Tuple[int, int, int, int]] = []

    @property
    def overlay_ready(self) -> bool:
        return self.overlay_publisher is not None and self.overlay_publisher.ready

    def stop(self):
        self.running = False

    def update_params(
        self,
        min_area: Optional[int] = None,
        threshold: Optional[int] = None,
        cooldown_seconds: Optional[float] = None,
        sensitivity_preset: Optional[str] = None,
        schedule_type: Optional[str] = None,
        schedule_days: Optional[List[str]] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        timezone: Optional[str] = None,
        zones: Optional[List[Dict[str, Any]]] = None,
    ):
        if min_area is not None:
            self.min_area = min_area
        if threshold is not None:
            self.threshold = threshold
        if cooldown_seconds is not None:
            self.cooldown_seconds = cooldown_seconds
        if sensitivity_preset is not None:
            self.sensitivity_preset = sensitivity_preset
        if schedule_type is not None:
            self.schedule_type = schedule_type
        if schedule_days is not None:
            self.schedule_days = schedule_days
        if start_time is not None:
            self.start_time = start_time
        if end_time is not None:
            self.end_time = end_time
        if timezone is not None:
            self.timezone = timezone
        if zones is not None:
            self.zones = zones

    def log_event_to_db(
        self,
        description: str,
        frame: Optional[np.ndarray] = None,
        event_type: str = "motion_detected",
    ):
        url = os.getenv("SUPABASE_URL")
        key = os.getenv("SUPABASE_SECRET_KEY")
        if not url or not key:
            logger.error("Supabase environment variables not set")
            return

        try:
            client = create_client(url, key)

            # Fetch camera user_id and name
            cam_res = client.table("cameras").select("id, name, user_id").eq("id", self.camera_id).execute()
            user_id = None
            camera_name = "Cámara IP"
            if cam_res.data:
                user_id = cam_res.data[0].get("user_id")
                camera_name = cam_res.data[0].get("name", "Cámara IP")

            insert_res = client.table("camera_events").insert({
                "camera_id": self.camera_id,
                "event_type": event_type,
                "description": description,
            }).execute()

            event_id = None
            if insert_res.data and len(insert_res.data) > 0:
                event_id = insert_res.data[0].get("id")

            logger.info(f"Event recorded for camera {self.camera_id} ({event_type}): {description}")

            # Dispatch async evidence frame upload if frame and user_id exist
            if event_id and user_id and frame is not None:
                dispatch_evidence_upload(event_id, user_id, self.camera_id, frame)

            # Dispatch async short video clip recording (~5s pre-event + ~10s post-event)
            if event_id and user_id:
                pre_frames = self.ring_buffer.get_frames_copy()
                dispatch_clip_recording(
                    event_id=event_id,
                    user_id=user_id,
                    camera_id=self.camera_id,
                    pre_event_frames=pre_frames,
                    latest_frame_provider=lambda: self.latest_frame
                )

            # Send FCM Push Notification if user_id is present
            if user_id:
                push_sender = (
                    send_gun_push_notification
                    if event_type == "gun_detected"
                    else send_motion_push_notification
                )
                push_sender(
                    user_id=user_id,
                    camera_id=self.camera_id,
                    camera_name=camera_name,
                    description=description,
                    event_id=event_id,
                )

        except Exception as e:
            logger.error(f"Failed to insert motion event: {e}")

    def _schedule_active_cached(self, now: float) -> bool:
        key = (
            self.schedule_type,
            tuple(self.schedule_days),
            self.start_time,
            self.end_time,
            self.timezone,
        )
        if self._schedule_cache_key == key and now - self._schedule_cache_at < 2.0:
            return self._schedule_cache_value

        value = is_schedule_active(
            schedule_type=self.schedule_type,
            schedule_days=self.schedule_days,
            start_time_str=self.start_time,
            end_time_str=self.end_time,
            tz_name=self.timezone,
        )
        self._schedule_cache_key = key
        self._schedule_cache_value = value
        self._schedule_cache_at = now
        return value

    def _zone_mask(self, width: int, height: int) -> Optional[np.ndarray]:
        signature = tuple(
            tuple(
                (round(float(pt["x"]), 4), round(float(pt["y"]), 4))
                for pt in (zone.get("polygon") or [])
            )
            for zone in self.zones
        )
        key = (width, height, signature)
        if self._zone_mask_cache_key == key:
            return self._zone_mask_cache

        mask = np.zeros((height, width), dtype=np.uint8)
        has_valid_mask = False
        for polygon in signature:
            if len(polygon) < 3:
                continue
            pts = np.array(
                [[int(x * width), int(y * height)] for x, y in polygon],
                dtype=np.int32,
            )
            cv2.fillPoly(mask, [pts], 255)
            has_valid_mask = True

        cached = mask if has_valid_mask else None
        self._zone_mask_cache_key = key
        self._zone_mask_cache = cached
        return cached

    def process_frame(self, frame: np.ndarray, first_frame: Optional[np.ndarray]) -> Tuple[bool, int, Optional[np.ndarray]]:
        """
        Process a single image frame for motion detection with polygon zone masking and schedule evaluation.
        Returns: (motion_detected, max_contour_area, updated_first_frame)
        """
        if frame is None or frame.size == 0:
            return False, 0, first_frame

        # Check if camera schedule is active right now
        if not self._schedule_active_cached(time.time()):
            # Drop the reference frame so reactivation does not compare against hours-old lighting.
            self.last_motion_boxes = []
            return False, 0, None

        height, width = frame.shape[:2]

        # Analyze a downscaled copy: frame differencing cost scales with pixel
        # count, and 640px is enough to detect the same events reliably.
        analysis = frame
        scale = 1.0
        if width > self.analysis_max_width:
            scale = self.analysis_max_width / float(width)
            analysis = cv2.resize(
                frame,
                (self.analysis_max_width, max(1, int(round(height * scale)))),
                interpolation=cv2.INTER_AREA,
            )
        analysis_height, analysis_width = analysis.shape[:2]

        # Convert to grayscale and apply Gaussian blur to smooth high-frequency noise
        gray = cv2.cvtColor(analysis, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (21, 21), 0)

        if first_frame is None or first_frame.shape != gray.shape:
            self.last_motion_boxes = []
            return False, 0, gray

        # Compute frame delta between background reference and current frame
        frame_delta = cv2.absdiff(first_frame, gray)
        thresh = cv2.threshold(frame_delta, self.threshold, 255, cv2.THRESH_BINARY)[1]
        thresh = cv2.dilate(thresh, None, iterations=2)

        # Polygon Zone Masking Engine
        if self.zones and len(self.zones) > 0:
            mask = self._zone_mask(analysis_width, analysis_height)
            if mask is not None:
                thresh = cv2.bitwise_and(thresh, thresh, mask=mask)

        # Find contours
        contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        to_source = width / float(analysis_width) if analysis_width else 1.0
        effective_min_area = self.min_area * (scale * scale)

        motion_detected = False
        max_area = 0
        boxes: List[Tuple[int, int, int, int]] = []
        for c in contours:
            area = cv2.contourArea(c)
            if area > max_area:
                max_area = int(area)
            if area >= effective_min_area:
                motion_detected = True
                x, y, box_w, box_h = cv2.boundingRect(c)
                boxes.append((
                    int(x * to_source),
                    int(y * to_source),
                    int(box_w * to_source),
                    int(box_h * to_source),
                ))

        # Keep the biggest contours only; the overlay stays readable and the
        # encode cost of drawing dozens of tiny noise boxes is avoided.
        boxes.sort(key=lambda box: box[2] * box[3], reverse=True)
        self.last_motion_boxes = boxes[:10]

        # Slowly blend current frame into background reference to adapt to lighting changes
        cv2.addWeighted(gray, 0.05, first_frame, 0.95, 0, first_frame)

        source_area = int(max_area * to_source * to_source) if to_source != 1.0 else max_area
        return motion_detected, source_area, first_frame

    def _handle_motion(
        self,
        frame: np.ndarray,
        motion_detected: bool,
        max_area: int,
        detections: Optional[List[WeaponDetection]] = None,
    ):
        if not motion_detected:
            return

        now = time.time()

        # Weapon inference is heavier than frame differencing, so it runs only
        # on motion and at a throttled rate. Each worker owns its own model.
        # When the live overlay already scanned this frame, reuse its results.
        if detections is None:
            detections = []
            if self.gun_detector.available and now - self._last_gun_scan >= self.gun_scan_interval:
                self._last_gun_scan = now
                detections = self.gun_detector.detect(frame)
        else:
            # The overlay scans every model class; alerts keep their own filter.
            is_alert_class = getattr(self.gun_detector, "is_alert_class", None)
            if callable(is_alert_class):
                detections = [item for item in detections if is_alert_class(item.class_name)]

        if detections:
            # While a weapon is visible, suppress plain motion alerts to avoid
            # flooding the user with duplicate notifications.
            if now - self.last_gun_event_time >= self.gun_alert_cooldown_seconds:
                self.last_gun_event_time = now
                self.last_event_time = now
                top = detections[0]
                description = (
                    f"Posible arma detectada ({top.label}, "
                    f"{int(round(top.confidence * 100))}% de confianza)"
                )
                logger.warning(
                    f"Weapon detected for camera {self.camera_id}: "
                    f"{top.class_name} {top.confidence:.2f}"
                )
                self.log_event_to_db(
                    description,
                    frame=annotate_frame(frame, detections),
                    event_type="gun_detected",
                )
            return

        if now - self.last_event_time >= self.cooldown_seconds:
            self.last_event_time = now
            logger.info(
                f"Motion detected for camera {self.camera_id}: "
                f"area={max_area}px (min={self.min_area}px, threshold={self.threshold})"
            )
            self.log_event_to_db("Movimiento detectado", frame=frame)

    def _dispatch_motion(
        self,
        frame: np.ndarray,
        max_area: int,
        detections: Optional[List[WeaponDetection]] = None,
    ) -> None:
        # Database writes, weapon inference and notification fan-out can take
        # seconds; running them off the capture loop keeps the RTSP socket
        # drained so the live overlay does not accumulate latency.
        if not self._motion_dispatch_lock.acquire(blocking=False):
            return

        def _work():
            try:
                self._handle_motion(frame, True, max_area, detections=detections)
            except Exception as exc:
                logger.error(
                    f"Failed to dispatch motion event for camera {self.camera_id}: {exc}"
                )
            finally:
                self._motion_dispatch_lock.release()

        threading.Thread(target=_work, daemon=True).start()

    def _scan_overlay_detections(self, frame: np.ndarray, now: float) -> Optional[List[WeaponDetection]]:
        if self.overlay_publisher is None or not self.overlay_publisher.active:
            return None

        if now - self._last_overlay_scan >= self.overlay_scan_interval:
            self._last_overlay_scan = now
            if self.gun_detector.available:
                detect_all = getattr(self.gun_detector, "detect_all", None)
                self._live_detections = detect_all(frame) if callable(detect_all) else self.gun_detector.detect(frame)
            else:
                self._live_detections = []
            self._live_detections_at = now

        return self._live_detections

    def _publish_overlay_frame(self, frame: np.ndarray, now: float) -> None:
        publisher = self.overlay_publisher
        if publisher is None or not publisher.active:
            return

        if now - self._last_overlay_publish < 1.0 / publisher.fps:
            return
        self._last_overlay_publish = now

        if now - self._live_detections_at <= self.overlay_detection_ttl and self._live_detections:
            annotated = annotate_frame(frame, self._live_detections)
        else:
            annotated = None

        if self.last_motion_boxes:
            if annotated is None:
                annotated = frame.copy()
            for x, y, width, height in self.last_motion_boxes:
                cv2.rectangle(annotated, (x, y), (x + width, y + height), (0, 255, 0), 2)

        publisher.publish(annotated if annotated is not None else frame)

    def run(self):
        logger.info(f"Starting motion detector worker for camera {self.camera_id}")

        cap = None
        first_frame = None
        read_failures = 0
        last_processed_at = 0.0

        if self.overlay_publisher is not None:
            self.overlay_publisher.start()

        try:
            cap = _open_capture(self.rtsp_url)
            if not cap.isOpened():
                logger.warning(f"Initial attempt to open RTSP stream failed: {self.rtsp_url}")

            while self.running:
                if cap is None or not cap.isOpened():
                    time.sleep(1.0)
                    if cap is not None:
                        cap.release()
                    cap = _open_capture(self.rtsp_url)
                    first_frame = None
                    continue

                try:
                    ret, frame = cap.read()
                    if not ret or frame is None:
                        # A hung RTSP socket often keeps isOpened() true forever, so
                        # force a reconnect after repeated read failures.
                        read_failures += 1
                        if read_failures >= 10:
                            logger.warning(
                                f"Reconnecting camera {self.camera_id} after {read_failures} failed reads"
                            )
                            cap.release()
                            cap = None
                            read_failures = 0
                        time.sleep(0.5)
                        first_frame = None
                        continue

                    read_failures = 0
                    self.latest_frame = frame

                    now = time.time()
                    # Always drain the source; only process at frame_interval so the
                    # RTSP buffer never grows and playback stays close to real time.
                    if now - last_processed_at < self.frame_interval:
                        continue
                    last_processed_at = now
                    self.ring_buffer.append(frame)

                    motion_detected, max_area, first_frame = self.process_frame(frame, first_frame)
                    live_detections = self._scan_overlay_detections(frame, now)
                    self._publish_overlay_frame(frame, now)
                    if motion_detected:
                        self._dispatch_motion(frame, max_area, live_detections)

                except Exception as frame_error:
                    # A single bad frame must not kill the worker thread.
                    logger.error(
                        f"Frame processing error for camera {self.camera_id}: {frame_error}"
                    )
                    first_frame = None
                    time.sleep(0.2)

        except Exception as e:
            logger.error(f"Error in MotionDetectorWorker loop for camera {self.camera_id}: {e}")
        finally:
            if cap is not None:
                cap.release()
            if self.overlay_publisher is not None:
                self.overlay_publisher.stop()
            logger.info(f"Motion detector worker stopped cleanly for camera {self.camera_id}")


class MotionDetectorManager:
    def __init__(self):
        self.workers: Dict[str, MotionDetectorWorker] = {}

    def is_running(self, camera_id: str) -> bool:
        worker = self.workers.get(camera_id)
        return worker is not None and worker.is_alive()

    def start_detector(
        self,
        camera_id: str,
        rtsp_url: str,
        min_area: int = 1500,
        threshold: int = 25,
        cooldown_seconds: float = 5.0,
        sensitivity_preset: str = "medium",
        schedule_type: str = "24/7",
        schedule_days: Optional[List[str]] = None,
        start_time: str = "00:00:00",
        end_time: str = "23:59:59",
        timezone: str = "America/Mexico_City",
    ) -> Dict:
        cfg = config_store.set_config(
            camera_id=camera_id,
            motion_enabled=True,
            min_area=min_area,
            threshold=threshold,
            cooldown_seconds=cooldown_seconds,
            sensitivity_preset=sensitivity_preset,
            schedule_type=schedule_type,
            schedule_days=schedule_days,
            start_time=start_time,
            end_time=end_time,
            timezone=timezone,
        )

        zones = zone_store.get_zones(camera_id)

        if camera_id in self.workers and self.workers[camera_id].is_alive():
            worker = self.workers[camera_id]
            worker.update_params(
                min_area=min_area,
                threshold=threshold,
                cooldown_seconds=cooldown_seconds,
                sensitivity_preset=sensitivity_preset,
                schedule_type=schedule_type,
                schedule_days=schedule_days,
                start_time=start_time,
                end_time=end_time,
                timezone=timezone,
                zones=zones
            )
            logger.info(f"Worker for camera {camera_id} is already active. Updated params, schedule and zones.")
            return self.get_status(camera_id)

        worker = MotionDetectorWorker(
            camera_id=camera_id,
            rtsp_url=rtsp_url,
            min_area=cfg["min_area"],
            threshold=cfg["threshold"],
            cooldown_seconds=cfg["cooldown_seconds"],
            sensitivity_preset=cfg["sensitivity_preset"],
            schedule_type=cfg["schedule_type"],
            schedule_days=cfg["schedule_days"],
            start_time=cfg["start_time"],
            end_time=cfg["end_time"],
            timezone=cfg["timezone"],
            zones=zones,
        )
        self.workers[camera_id] = worker
        worker.start()
        return self.get_status(camera_id)

    def active_overlay_path(self, camera_id: str, base_path: str) -> Optional[str]:
        worker = self.workers.get(camera_id)
        if worker is None or not worker.is_alive() or not worker.overlay_ready:
            return None
        return live_overlay_path(base_path)

    def refresh_zones(self, camera_id: str):
        if camera_id in self.workers and self.workers[camera_id].is_alive():
            zones = zone_store.get_zones(camera_id)
            self.workers[camera_id].update_params(zones=zones)
            logger.info(f"Refreshed detection zones for camera {camera_id}: {len(zones)} zones")

    def update_detector_config(
        self,
        camera_id: str,
        min_area: int,
        threshold: int,
        cooldown_seconds: float,
        sensitivity_preset: str,
        schedule_type: str,
        schedule_days: Optional[List[str]],
        start_time: str,
        end_time: str,
        timezone: str,
    ) -> Dict:
        current = config_store.get_config(camera_id)
        updated = config_store.set_config(
            camera_id=camera_id,
            motion_enabled=current.get("motion_enabled", True),
            min_area=min_area,
            threshold=threshold,
            cooldown_seconds=cooldown_seconds,
            sensitivity_preset=sensitivity_preset,
            schedule_type=schedule_type,
            schedule_days=schedule_days,
            start_time=start_time,
            end_time=end_time,
            timezone=timezone,
        )

        worker = self.workers.get(camera_id)
        if worker is not None and worker.is_alive():
            worker.update_params(
                min_area=updated["min_area"],
                threshold=updated["threshold"],
                cooldown_seconds=updated["cooldown_seconds"],
                sensitivity_preset=updated["sensitivity_preset"],
                schedule_type=updated["schedule_type"],
                schedule_days=updated["schedule_days"],
                start_time=updated["start_time"],
                end_time=updated["end_time"],
                timezone=updated["timezone"],
                zones=zone_store.get_zones(camera_id),
            )

        return self.get_status(camera_id)

    def stop_detector(self, camera_id: str) -> Dict:
        cfg = config_store.get_config(camera_id)
        config_store.set_config(
            camera_id=camera_id,
            motion_enabled=False,
            min_area=cfg["min_area"],
            threshold=cfg["threshold"],
            cooldown_seconds=cfg["cooldown_seconds"],
            sensitivity_preset=cfg.get("sensitivity_preset", "medium"),
            schedule_type=cfg.get("schedule_type", "24/7"),
            schedule_days=cfg.get("schedule_days"),
            start_time=cfg.get("start_time", "00:00:00"),
            end_time=cfg.get("end_time", "23:59:59"),
            timezone=cfg.get("timezone", "America/Mexico_City"),
        )

        if camera_id in self.workers:
            self.workers[camera_id].stop()
            del self.workers[camera_id]
            logger.info(f"Stopped detector worker for camera {camera_id}")
        return self.get_status(camera_id)

    def get_status(self, camera_id: str) -> Dict:
        cfg = config_store.get_config(camera_id)
        is_active = camera_id in self.workers and self.workers[camera_id].is_alive()
        sched_active = is_schedule_active(
            schedule_type=cfg.get("schedule_type", "24/7"),
            schedule_days=cfg.get("schedule_days"),
            start_time_str=cfg.get("start_time", "00:00:00"),
            end_time_str=cfg.get("end_time", "23:59:59"),
            tz_name=cfg.get("timezone", "America/Mexico_City")
        )
        zones = zone_store.get_zones(camera_id)
        return {
            "is_active": is_active and sched_active,
            "motion_enabled": cfg["motion_enabled"],
            "is_schedule_active": sched_active,
            "camera_id": camera_id,
            "min_area": cfg["min_area"],
            "threshold": cfg["threshold"],
            "cooldown_seconds": cfg["cooldown_seconds"],
            "sensitivity_preset": cfg.get("sensitivity_preset", "medium"),
            "schedule_type": cfg.get("schedule_type", "24/7"),
            "schedule_days": cfg.get("schedule_days", ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]),
            "start_time": cfg.get("start_time", "00:00:00"),
            "end_time": cfg.get("end_time", "23:59:59"),
            "timezone": cfg.get("timezone", "America/Mexico_City"),
            "active_zones_count": len(zones),
            "zones": zones,
        }

    def restore_active_cameras(self):
        def _do_restore():
            url = os.getenv("SUPABASE_URL")
            key = os.getenv("SUPABASE_SECRET_KEY")
            if not url or not key:
                logger.warning("Supabase credentials not available for restoring active cameras")
                return

            try:
                client = create_client(url, key)
                res = client.table("cameras").select("id, name, rtsp_url, status").execute()
                cameras = res.data or []

                restored_count = 0
                for cam in cameras:
                    cam_id = cam["id"]
                    rtsp_url = cam.get("rtsp_url")
                    if not rtsp_url:
                        continue

                    # Skip cameras known to be offline; the health checker starts
                    # their detector once they become reachable.
                    if cam.get("status") == "offline":
                        continue

                    cfg = config_store.get_config(cam_id)
                    if cfg.get("motion_enabled", True):
                        self.start_detector(
                            camera_id=cam_id,
                            rtsp_url=rtsp_url,
                            min_area=cfg.get("min_area", 1500),
                            threshold=cfg.get("threshold", 25),
                            cooldown_seconds=cfg.get("cooldown_seconds", 5.0),
                            sensitivity_preset=cfg.get("sensitivity_preset", "medium"),
                            schedule_type=cfg.get("schedule_type", "24/7"),
                            schedule_days=cfg.get("schedule_days"),
                            start_time=cfg.get("start_time", "00:00:00"),
                            end_time=cfg.get("end_time", "23:59:59"),
                            timezone=cfg.get("timezone", "America/Mexico_City"),
                        )
                        restored_count += 1

                logger.info(f"Restored {restored_count} motion detector workers on server startup.")
            except Exception as e:
                logger.error(f"Error during restore_active_cameras: {e}")

        # Execute restoration in background thread so FastAPI startup is non-blocking
        threading.Thread(target=_do_restore, daemon=True).start()

    def stop_all(self):
        for camera_id, worker in self.workers.items():
            worker.stop()
        self.workers.clear()


motion_manager = MotionDetectorManager()
