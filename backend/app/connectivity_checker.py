import os
import socket
import time
import logging
import threading
from datetime import datetime, timezone
from typing import Dict, Any, Optional
from urllib.parse import urlsplit
import cv2
from supabase import create_client

from app.camera_config import config_store
from app.motion_detector import motion_manager
from app.net_guard import assert_host_allowed

logger = logging.getLogger("connectivity_checker")


def _host_port_reachable(rtsp_url: str, timeout_sec: float) -> bool:
    parsed = urlsplit(rtsp_url)
    host = parsed.hostname
    if not host:
        return False
    try:
        assert_host_allowed(host)
    except ValueError as exc:
        logger.warning(f"RTSP host rejected for {host}: {exc}")
        return False
    try:
        port = parsed.port or (443 if parsed.scheme == "rtsps" else 554)
        with socket.create_connection((host, port), timeout=timeout_sec):
            return True
    except OSError:
        return False


def check_rtsp_connection(rtsp_url: str, timeout_sec: float = 3.0) -> bool:
    """
    Non-blocking RTSP connection check with timeout.
    A fast TCP pre-check fails unreachable hosts in `timeout_sec` instead of
    waiting on OpenCV's internal 30s stream timeout.
    """
    if not rtsp_url:
        return False

    if not _host_port_reachable(rtsp_url, timeout_sec):
        return False

    cap = None
    try:
        cap = cv2.VideoCapture(rtsp_url)
        # Check if stream opened successfully
        if cap.isOpened():
            ret, frame = cap.read()
            return ret and frame is not None
        return False
    except Exception as e:
        logger.warning(f"Error checking RTSP stream {rtsp_url}: {e}")
        return False
    finally:
        if cap is not None:
            cap.release()


def update_camera_status_db(camera_id: str, status: str, last_seen_at: Optional[str] = None):
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_SECRET_KEY")
    if not url or not key:
        return

    try:
        client = create_client(url, key)
        update_data = {"status": status}
        if last_seen_at:
            update_data["last_seen_at"] = last_seen_at

        # Attempt update, ignoring missing column errors gracefully
        client.table("cameras").update(update_data).eq("id", camera_id).execute()
    except Exception as e:
        logger.warning(f"Failed to update camera status in Supabase for {camera_id}: {e}")


def check_and_update_camera(camera_id: str, rtsp_url: str) -> Dict[str, Any]:
    is_online = check_rtsp_connection(rtsp_url)
    now_iso = datetime.now(timezone.utc).isoformat()

    if is_online:
        status = "online"
        update_camera_status_db(camera_id, status="online", last_seen_at=now_iso)

        # Ensure motion detector is active if enabled, preserving the stored
        # detection configuration instead of resetting it to defaults.
        cfg = config_store.get_config(camera_id)
        if cfg.get("motion_enabled", True) and not motion_manager.is_running(camera_id):
            motion_manager.start_detector(
                camera_id=camera_id,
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

        return {"camera_id": camera_id, "status": "online", "last_seen_at": now_iso}
    else:
        status = "offline"
        update_camera_status_db(camera_id, status="offline")
        return {"camera_id": camera_id, "status": "offline", "last_seen_at": None}


class CameraHealthChecker(threading.Thread):
    def __init__(self, check_interval_sec: Optional[float] = None):
        super().__init__(daemon=True)
        if check_interval_sec is None:
            check_interval_sec = float(os.getenv("CAMERA_HEALTH_CHECK_INTERVAL_SECONDS", "30"))
        self.check_interval_sec = max(5.0, check_interval_sec)
        self.running = True

    def stop(self):
        self.running = False

    def run(self):
        logger.info("Starting background CameraHealthChecker loop")
        while self.running:
            url = os.getenv("SUPABASE_URL")
            key = os.getenv("SUPABASE_SECRET_KEY")
            if url and key:
                try:
                    client = create_client(url, key)
                    res = client.table("cameras").select("id, rtsp_url").execute()
                    cameras = res.data or []

                    for cam in cameras:
                        if not self.running:
                            break
                        cam_id = cam["id"]
                        rtsp_url = cam.get("rtsp_url")
                        if rtsp_url:
                            check_and_update_camera(cam_id, rtsp_url)

                except Exception as e:
                    logger.error(f"Error in CameraHealthChecker loop: {e}")

            time.sleep(self.check_interval_sec)


health_checker = CameraHealthChecker()
