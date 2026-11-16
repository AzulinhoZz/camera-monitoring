import logging
import os
import queue
import shutil
import subprocess
import threading
import time
from collections import deque
from typing import Deque, Optional, Tuple
from urllib.parse import quote, urlsplit, urlunsplit

import cv2
import numpy as np

logger = logging.getLogger("live_overlay")

# IPv6 loopback avoids the Android emulator's 127.0.0.1:8554 forward, which
# otherwise steals RTSP publishes away from MediaMTX.
DEFAULT_PUBLISH_BASE = "rtsp://[::1]:8554"


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def enabled() -> bool:
    return _env_bool("LIVE_OVERLAY_ENABLED", True)


def path_suffix() -> str:
    return os.getenv("LIVE_OVERLAY_SUFFIX", "_live")


def overlay_path(base_path: str) -> str:
    return f"{base_path}{path_suffix()}"


def path_from_rtsp(rtsp_url: str, camera_id: str) -> str:
    parsed = urlsplit(rtsp_url or "")
    path = parsed.path.lstrip("/") if parsed and parsed.path else ""
    return path or f"cam_{camera_id[:8]}"


def build_publish_url(base: str, stream_path: str) -> str:
    """Adds the MediaMTX publisher credentials required by the HTTP auth gateway."""
    url = f"{base}/{stream_path}"
    secret = os.getenv("MEDIAMTX_PUBLISH_SECRET", "").strip()
    if not secret:
        logger.warning(
            "MEDIAMTX_PUBLISH_SECRET is not set; MediaMTX may reject the overlay publish"
        )
        return url

    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"publisher:{quote(secret, safe='')}@{host}"
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


class AnnotatedStreamPublisher:
    """Re-encodes annotated frames and publishes them as an RTSP stream.

    Frames are handed over through a tiny bounded queue so a slow ffmpeg never
    stalls the detection loop; stale frames are dropped instead.
    """

    def __init__(
        self,
        stream_path: str,
        fps: Optional[int] = None,
        max_width: Optional[int] = None,
    ):
        base = os.getenv("MEDIAMTX_RTSP_PUBLISH_URL", DEFAULT_PUBLISH_BASE).rstrip("/")
        self.stream_path = stream_path
        self.publish_url = build_publish_url(base, stream_path)
        self.fps = max(1, _env_int("LIVE_OVERLAY_FPS", fps or 15))
        self.max_width = max(160, _env_int("LIVE_OVERLAY_MAX_WIDTH", max_width or 960))

        self._queue: "queue.Queue[np.ndarray]" = queue.Queue(maxsize=2)
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._proc: Optional[subprocess.Popen] = None
        self._size: Optional[Tuple[int, int]] = None
        self._last_frame: Optional[np.ndarray] = None
        self._warned_no_ffmpeg = False
        self._stderr_tail: Deque[str] = deque(maxlen=20)
        self._retry_after = 0.0

    @property
    def active(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def ready(self) -> bool:
        return self._ready.is_set()

    def start(self) -> None:
        if not enabled() or self.active:
            return
        self._thread = threading.Thread(
            target=self._run,
            name=f"overlay-{self.stream_path}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._ready.clear()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        self._stop_proc()

    def publish(self, frame: np.ndarray) -> None:
        if frame is None or frame.size == 0 or self._stop.is_set():
            return

        resized = self._resize(frame)
        for _ in range(2):
            try:
                self._queue.put_nowait(resized)
                return
            except queue.Full:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    pass

    def _resize(self, frame: np.ndarray) -> np.ndarray:
        height, width = frame.shape[:2]
        if width <= self.max_width:
            return frame

        ratio = self.max_width / float(width)
        new_size = (self.max_width, max(2, int(round(height * ratio))))
        return cv2.resize(frame, new_size, interpolation=cv2.INTER_AREA)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                frame = self._queue.get(timeout=0.5)
            except queue.Empty:
                # Keep the RTSP session alive while the source is between
                # frames; MediaMTX drops publishers that go silent.
                frame = self._last_frame
                if frame is None:
                    continue

            if self._stop.is_set() or frame is None:
                break

            self._last_frame = frame
            height, width = frame.shape[:2]
            proc = self._proc
            if self._size is not None and self._size != (width, height):
                self._handle_dead_proc(proc)
                proc = None

            if proc is None or proc.poll() is not None:
                if proc is not None:
                    self._handle_dead_proc(proc)
                if time.monotonic() < self._retry_after:
                    continue
                self._start_proc(width, height)
                proc = self._proc
                if proc is None or proc.stdin is None:
                    continue

            try:
                proc.stdin.write(frame.tobytes())
                proc.stdin.flush()
                self._ready.set()
            except (BrokenPipeError, OSError, ValueError):
                logger.warning("Overlay publisher %s lost ffmpeg; restarting", self.stream_path)
                self._handle_dead_proc(proc)

        self._stop_proc()

    def _handle_dead_proc(self, proc: Optional[subprocess.Popen]) -> None:
        if proc is not None:
            code = proc.poll()
            tail = " | ".join(self._stderr_tail)
            logger.warning(
                "ffmpeg publisher for %s exited (code %s)%s",
                self.stream_path, code, f": {tail}" if tail else "",
            )
            self._stderr_tail.clear()
        self._ready.clear()
        self._stop_proc()
        self._retry_after = time.monotonic() + 5.0

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        stream = proc.stderr
        if stream is None:
            return
        try:
            for raw_line in stream:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if line:
                    self._stderr_tail.append(line)
        except (OSError, ValueError):
            pass

    def _start_proc(self, width: int, height: int) -> None:
        self._stop_proc()
        self._size = (width, height)
        self._ready.clear()

        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            if not self._warned_no_ffmpeg:
                logger.warning("ffmpeg not found; live overlay stays disabled")
                self._warned_no_ffmpeg = True
            self._stop.set()
            return

        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel", "error",
            "-f", "rawvideo",
            "-pix_fmt", "bgr24",
            "-s", f"{width}x{height}",
            "-r", str(self.fps),
            "-i", "pipe:0",
            "-an",
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-tune", "zerolatency",
            "-bf", "0",
            "-pix_fmt", "yuv420p",
            "-g", str(self.fps),
            "-f", "rtsp",
            "-rtsp_transport", "tcp",
            self.publish_url,
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            self._proc = proc
            self._retry_after = 0.0
            if proc.stderr is not None:
                threading.Thread(
                    target=self._read_stderr,
                    args=(proc,),
                    name=f"overlay-stderr-{self.stream_path}",
                    daemon=True,
                ).start()
            logger.info(
                "Publishing annotated stream to path %s (%dx%d @ %dfps)",
                self.stream_path, width, height, self.fps,
            )
        except OSError:
            logger.exception("Could not start ffmpeg publisher for %s", self.stream_path)
            self._proc = None
            self._retry_after = time.monotonic() + 5.0

    def _stop_proc(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return

        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass

        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            proc.kill()
        except OSError:
            pass
