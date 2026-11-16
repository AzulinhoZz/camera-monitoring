import logging
import os
import threading
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

import cv2
import numpy as np

logger = logging.getLogger("gun_detector")

DEFAULT_INPUT_SIZE = 640
DEFAULT_CONFIDENCE = 0.35
DEFAULT_NMS_IOU = 0.45

# YOLO class names (usually English) mapped to the Spanish label shown to users.
_CLASS_LABELS = {
    "pistol": "pistola",
    "handgun": "pistola",
    "gun": "arma",
    "rifle": "rifle",
    "firearm": "arma",
    "weapon": "arma",
    "knife": "cuchillo",
    "grenade": "granada",
    "explosive": "explosivo",
}

_DEFAULT_MODEL_CLASS_NAMES = "pistol,knife"
_DEFAULT_ALERT_CLASS_NAMES = "pistol,gun,rifle,firearm,weapon"


@dataclass(frozen=True)
class WeaponDetection:
    class_name: str
    label: str
    confidence: float
    box: Tuple[int, int, int, int]  # x1, y1, x2, y2 in original frame pixels


def _split_csv(raw: Optional[str], default: str) -> List[str]:
    value = raw if raw else default
    return [item.strip().lower() for item in value.split(",") if item.strip()]


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _env_enabled(name: str, default: bool = True) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _default_model_path() -> str:
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "models",
        "gun_detector.onnx",
    )


def _letterbox(frame: np.ndarray, size: int) -> Tuple[np.ndarray, float, int, int]:
    height, width = frame.shape[:2]
    ratio = min(size / height, size / width)
    new_w, new_h = int(round(width * ratio)), int(round(height * ratio))
    resized = cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_LINEAR)

    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    pad_x, pad_y = (size - new_w) // 2, (size - new_h) // 2
    canvas[pad_y:pad_y + new_h, pad_x:pad_x + new_w] = resized
    return canvas, ratio, pad_x, pad_y


def annotate_frame(frame: np.ndarray, detections: Sequence[WeaponDetection]) -> np.ndarray:
    annotated = frame.copy()
    for detection in detections:
        x1, y1, x2, y2 = detection.box
        cv2.rectangle(annotated, (x1, y1), (x2, y2), (0, 0, 255), 2)

        label = f"{detection.label.upper()} {int(detection.confidence * 100)}%"
        (text_w, text_h), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
        top = max(y1 - text_h - 8, 0)
        cv2.rectangle(annotated, (x1, top), (x1 + text_w + 8, top + text_h + 8), (0, 0, 255), -1)
        cv2.putText(
            annotated,
            label,
            (x1 + 4, top + text_h + 3),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )
    return annotated


class GunDetector:
    """YOLOv8n-style ONNX weapon detector with lazy loading.

    The model is expected to be an Ultralytics YOLOv8 detection export whose
    output is (1, 4 + num_classes, num_predictions). Inference is intentionally
    decoupled from the motion loop: callers throttle it to keep CPU usage low.
    """

    def __init__(
        self,
        model_path: Optional[str] = None,
        class_names: Optional[Sequence[str]] = None,
        alert_class_names: Optional[Sequence[str]] = None,
        confidence: float = DEFAULT_CONFIDENCE,
        nms_iou: float = DEFAULT_NMS_IOU,
        input_size: int = DEFAULT_INPUT_SIZE,
        enabled: bool = True,
    ):
        self.model_path = model_path or os.getenv("GUN_DETECTION_MODEL_PATH") or _default_model_path()
        self.class_names = [name.lower() for name in (
            class_names or _split_csv(os.getenv("GUN_DETECTION_CLASS_NAMES"), _DEFAULT_MODEL_CLASS_NAMES)
        )]
        self.alert_class_names = set(
            alert_class_names or _split_csv(os.getenv("GUN_DETECTION_ALERT_CLASSES"), _DEFAULT_ALERT_CLASS_NAMES)
        )
        self.confidence = confidence
        self.nms_iou = nms_iou
        self.input_size = input_size
        self.enabled = enabled

        self._net = None
        self._load_failed = False
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return self.enabled and not self._load_failed and os.path.isfile(self.model_path)

    def _ensure_net(self) -> bool:
        if self._net is not None:
            return True
        if not self.available:
            return False
        try:
            self._net = cv2.dnn.readNetFromONNX(self.model_path)
            logger.info("Gun detection model loaded from %s", self.model_path)
            return True
        except Exception:
            self._load_failed = True
            logger.exception("Failed to load gun detection model from %s", self.model_path)
            return False

    def _should_alert(self, class_name: str) -> bool:
        normalized = class_name.strip().lower()
        return normalized in self.alert_class_names or _CLASS_LABELS.get(normalized) in self.alert_class_names

    def is_alert_class(self, class_name: str) -> bool:
        return self._should_alert(class_name)

    def _postprocess(
        self,
        output: np.ndarray,
        ratio: float,
        pad_x: int,
        pad_y: int,
        frame_width: int,
        frame_height: int,
        alert_only: bool = True,
    ) -> List[WeaponDetection]:
        predictions = output[0] if output.ndim == 3 else output
        expected_channels = 4 + len(self.class_names)
        if predictions.shape[0] == expected_channels:
            # Standard export layout: (channels, predictions).
            predictions = predictions.T
        elif predictions.shape[1] != expected_channels and predictions.shape[0] < predictions.shape[1]:
            # Unknown class count; assume the longer axis holds predictions.
            predictions = predictions.T

        boxes: List[List[int]] = []
        scores: List[float] = []
        detections: List[WeaponDetection] = []

        for row in predictions:
            class_scores = row[4:]
            if class_scores.size == 0:
                continue
            class_id = int(np.argmax(class_scores))
            score = float(class_scores[class_id])
            if score < self.confidence:
                continue

            class_name = self.class_names[class_id] if class_id < len(self.class_names) else f"class_{class_id}"
            if alert_only and not self._should_alert(class_name):
                continue

            cx, cy, box_w, box_h = (float(value) for value in row[:4])
            x1 = int(round((cx - box_w / 2 - pad_x) / ratio))
            y1 = int(round((cy - box_h / 2 - pad_y) / ratio))
            x2 = int(round((cx + box_w / 2 - pad_x) / ratio))
            y2 = int(round((cy + box_h / 2 - pad_y) / ratio))

            x1 = max(0, min(x1, frame_width - 1))
            y1 = max(0, min(y1, frame_height - 1))
            x2 = max(0, min(x2, frame_width - 1))
            y2 = max(0, min(y2, frame_height - 1))
            if x2 - x1 < 4 or y2 - y1 < 4:
                continue

            boxes.append([x1, y1, x2 - x1, y2 - y1])
            scores.append(score)
            detections.append(WeaponDetection(
                class_name=class_name,
                label=_CLASS_LABELS.get(class_name, class_name),
                confidence=score,
                box=(x1, y1, x2, y2),
            ))

        if not boxes:
            return []

        indices = cv2.dnn.NMSBoxes(boxes, scores, self.confidence, self.nms_iou)
        if len(indices) == 0:
            return []

        return sorted(
            (detections[int(index)] for index in np.array(indices).flatten()),
            key=lambda detection: detection.confidence,
            reverse=True,
        )

    def detect(self, frame: np.ndarray, alert_only: bool = True) -> List[WeaponDetection]:
        if frame is None or frame.size == 0:
            return []
        if not self._ensure_net():
            return []

        frame_height, frame_width = frame.shape[:2]
        letterboxed, ratio, pad_x, pad_y = _letterbox(frame, self.input_size)
        blob = cv2.dnn.blobFromImage(
            letterboxed,
            scalefactor=1 / 255.0,
            size=(self.input_size, self.input_size),
            swapRB=True,
            crop=False,
        )

        try:
            with self._lock:
                self._net.setInput(blob)
                output = self._net.forward()
        except Exception:
            logger.exception("Gun detection inference failed")
            return []

        return self._postprocess(
            output, ratio, pad_x, pad_y, frame_width, frame_height, alert_only=alert_only
        )

    def detect_all(self, frame: np.ndarray) -> List[WeaponDetection]:
        """Runs inference without the alert-class filter, for the live overlay."""
        return self.detect(frame, alert_only=False)


def create_gun_detector_from_env() -> GunDetector:
    enabled = _env_enabled("GUN_DETECTION_ENABLED", True)
    detector = GunDetector(
        confidence=_env_float("GUN_DETECTION_CONFIDENCE", DEFAULT_CONFIDENCE),
        nms_iou=_env_float("GUN_DETECTION_NMS_IOU", DEFAULT_NMS_IOU),
        input_size=_env_int("GUN_DETECTION_INPUT_SIZE", DEFAULT_INPUT_SIZE),
        enabled=enabled,
    )

    if not enabled:
        logger.info("Gun detection disabled by GUN_DETECTION_ENABLED")
    elif not os.path.isfile(detector.model_path):
        logger.warning(
            "Gun detection model not found at %s. Weapon alerts stay disabled.",
            detector.model_path,
        )

    return detector
