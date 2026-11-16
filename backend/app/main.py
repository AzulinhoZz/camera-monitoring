import os
import threading
import time
from typing import Optional, List, Dict, Any
from fastapi import FastAPI, HTTPException, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from supabase import create_client

from app.auth import get_current_user, router as auth_router
from app.permissions import can_manage_camera, has_camera_access
from app.cameras import router as cameras_router
from app.events import router as events_router
from app.storage import router as storage_router
from app.admin import router as admin_router
from app.motion_detector import motion_manager
from app.connectivity_checker import health_checker
from app.schedule_evaluator import SENSITIVITY_PRESETS
from app.zone_store import zone_store, validate_polygon

def _sanitize_no_proxy():
    # httpx 0.28 rejects bracketed IPv6 hosts such as [::1] in NO_PROXY with
    # "Invalid port", which breaks every Supabase client created by the app.
    for name in ("NO_PROXY", "no_proxy"):
        raw = os.getenv(name)
        if not raw:
            continue
        entries = [
            entry.strip()
            for entry in raw.split(",")
            if entry.strip() and not (entry.strip().startswith("[") and entry.strip().endswith("]"))
        ]
        os.environ[name] = ",".join(entries)


_sanitize_no_proxy()

_docs_enabled = os.getenv("DISABLE_API_DOCS", "false").strip().lower() not in {"1", "true", "yes"}
app = FastAPI(
    title="Camera Monitoring API",
    version="1.0.0",
    docs_url="/docs" if _docs_enabled else None,
    redoc_url="/redoc" if _docs_enabled else None,
    openapi_url="/openapi.json" if _docs_enabled else None,
)

_RATE_LIMITED_PATHS = {"/auth/login", "/auth/register", "/auth/forgot-password", "/auth/refresh"}
_RATE_LIMIT = max(1, int(os.getenv("AUTH_RATE_LIMIT", "10")))
_RATE_WINDOW_SECONDS = max(1, int(os.getenv("AUTH_RATE_WINDOW_SECONDS", "60")))
_rate_buckets: Dict[str, List[float]] = {}
_rate_lock = threading.Lock()


@app.middleware("http")
async def rate_limit_auth_requests(request: Request, call_next):
    if request.method == "POST" and request.url.path in _RATE_LIMITED_PATHS:
        client_ip = request.client.host if request.client else "unknown"
        bucket_key = f"{client_ip}:{request.url.path}"
        now = time.monotonic()
        with _rate_lock:
            recent = [t for t in _rate_buckets.get(bucket_key, []) if now - t < _RATE_WINDOW_SECONDS]
            if len(recent) >= _RATE_LIMIT:
                retry_after = str(int(_RATE_WINDOW_SECONDS - (now - recent[0])) + 1)
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Demasiados intentos. Inténtalo de nuevo más tarde."},
                    headers={"Retry-After": retry_after},
                )
            recent.append(now)
            _rate_buckets[bucket_key] = recent
            if len(_rate_buckets) > 10000:
                for key in [k for k, v in _rate_buckets.items() if not v or now - v[-1] >= _RATE_WINDOW_SECONDS]:
                    _rate_buckets.pop(key, None)
    return await call_next(request)


_MAX_REQUEST_BYTES = max(1024, int(os.getenv("MAX_REQUEST_BYTES", "262144")))


@app.middleware("http")
async def enforce_request_size_limit(request: Request, call_next):
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            declared = int(content_length)
        except ValueError:
            return JSONResponse(status_code=400, content={"detail": "Content-Length inválido"})
        if declared > _MAX_REQUEST_BYTES:
            return JSONResponse(
                status_code=413,
                content={"detail": "La solicitud excede el tamaño máximo permitido"},
            )
    return await call_next(request)


app.include_router(auth_router)
app.include_router(cameras_router)
app.include_router(events_router)
app.include_router(storage_router)
app.include_router(admin_router)


_TIME_FIELD_PATTERN = r"^([01]\d|2[0-3]):[0-5]\d(:[0-5]\d)?$"
_VALID_SCHEDULE_DAYS = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}


class MotionConfigPayload(BaseModel):
    action: str = Field(default="start", pattern="^(start|stop|update)$")
    sensitivity_preset: Optional[str] = Field(default="medium", pattern="^(low|medium|high|custom)$")
    min_area: Optional[int] = Field(default=1500, ge=100, le=100000)
    threshold: Optional[int] = Field(default=25, ge=5, le=255)
    cooldown_seconds: Optional[float] = Field(default=5.0, ge=1.0, le=300.0)
    schedule_type: Optional[str] = Field(default="24/7", pattern="^(24/7|scheduled)$")
    schedule_days: Optional[List[str]] = Field(
        default_factory=lambda: ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
        max_length=7,
    )
    start_time: Optional[str] = Field(default="00:00:00", pattern=_TIME_FIELD_PATTERN)
    end_time: Optional[str] = Field(default="23:59:59", pattern=_TIME_FIELD_PATTERN)
    timezone: Optional[str] = Field(default="America/Mexico_City", max_length=64)

    @field_validator("schedule_days")
    @classmethod
    def _validate_schedule_days(cls, days: Optional[List[str]]) -> Optional[List[str]]:
        if days is None:
            return days
        normalized = [day.strip().lower() for day in days]
        invalid = [day for day in normalized if day not in _VALID_SCHEDULE_DAYS]
        if invalid:
            raise ValueError(f"Días de la semana inválidos: {', '.join(invalid)}")
        return normalized


class PointModel(BaseModel):
    x: float = Field(ge=0.0, le=1.0)
    y: float = Field(ge=0.0, le=1.0)


class ZoneCreatePayload(BaseModel):
    name: str = Field(default="Zona de Detección", min_length=1, max_length=100)
    polygon: List[PointModel] = Field(min_length=3, max_length=50)


class ZoneUpdatePayload(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    polygon: Optional[List[PointModel]] = Field(None, min_length=3, max_length=50)


@app.get("/health")
def health():
    return {"status": "ok", "service": "camera-monitoring-api"}


@app.get("/health/db")
def database_health():
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_SECRET_KEY")
    if not url or not key:
        raise HTTPException(status_code=503, detail="Supabase is not configured")
    try:
        client = create_client(url, key)
        client.table("cameras").select("id").limit(1).execute()
        return {"status": "ok", "database": "supabase"}
    except Exception:
        raise HTTPException(status_code=503, detail="Supabase connection failed")


@app.get("/auth/me")
def current_user(user: dict = Depends(get_current_user)):
    return user


@app.get("/cameras/{camera_id}/detect-motion")
def get_motion_detection_status(
    camera_id: str,
    user: dict = Depends(get_current_user),
):
    if not has_camera_access(user, camera_id):
        raise HTTPException(status_code=404, detail="Cámara no encontrada o no tiene permisos")

    return motion_manager.get_status(camera_id)


@app.post("/cameras/{camera_id}/detect-motion")
def trigger_motion_detection(
    camera_id: str,
    payload: MotionConfigPayload = MotionConfigPayload(),
    user: dict = Depends(get_current_user),
):
    if not can_manage_camera(user, camera_id):
        raise HTTPException(status_code=404, detail="Cámara no encontrada o no tiene permisos")

    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_SECRET_KEY")
    client = create_client(url, key)

    cam_res = (
        client.table("cameras")
        .select("id, name, rtsp_url, user_id")
        .eq("id", camera_id)
        .execute()
    )

    if not cam_res.data:
        raise HTTPException(status_code=404, detail="Cámara no encontrada o no tiene permisos")

    camera = cam_res.data[0]

    if payload.action == "stop":
        return motion_manager.stop_detector(camera_id)

    preset = payload.sensitivity_preset or "medium"
    if preset in SENSITIVITY_PRESETS:
        p = SENSITIVITY_PRESETS[preset]
        min_area = p["min_area"]
        threshold = p["threshold"]
        cooldown_seconds = p["cooldown_seconds"]
    else:
        min_area = payload.min_area or 1500
        threshold = payload.threshold or 25
        cooldown_seconds = payload.cooldown_seconds or 5.0

    if payload.action == "update":
        # Save settings without silently resuming a paused detector.
        return motion_manager.update_detector_config(
            camera_id=camera["id"],
            min_area=min_area,
            threshold=threshold,
            cooldown_seconds=cooldown_seconds,
            sensitivity_preset=preset,
            schedule_type=payload.schedule_type or "24/7",
            schedule_days=payload.schedule_days,
            start_time=payload.start_time or "00:00:00",
            end_time=payload.end_time or "23:59:59",
            timezone=payload.timezone or "America/Mexico_City",
        )

    return motion_manager.start_detector(
        camera_id=camera["id"],
        rtsp_url=camera["rtsp_url"],
        min_area=min_area,
        threshold=threshold,
        cooldown_seconds=cooldown_seconds,
        sensitivity_preset=preset,
        schedule_type=payload.schedule_type or "24/7",
        schedule_days=payload.schedule_days,
        start_time=payload.start_time or "00:00:00",
        end_time=payload.end_time or "23:59:59",
        timezone=payload.timezone or "America/Mexico_City",
    )


# Zone Management Endpoints
def _require_camera_access(camera_id: str, user: dict, manage: bool = False):
    allowed = can_manage_camera(user, camera_id) if manage else has_camera_access(user, camera_id)
    if not allowed:
        raise HTTPException(status_code=404, detail="Cámara no encontrada o no tiene permisos")


@app.get("/cameras/{camera_id}/zones")
def list_zones(
    camera_id: str,
    user: dict = Depends(get_current_user),
):
    _require_camera_access(camera_id, user)
    zones = zone_store.get_zones(camera_id)
    return {"total": len(zones), "zones": zones}


@app.post("/cameras/{camera_id}/zones", status_code=201)
def create_zone(
    camera_id: str,
    payload: ZoneCreatePayload,
    user: dict = Depends(get_current_user),
):
    _require_camera_access(camera_id, user, manage=True)
    poly_dicts = [{"x": p.x, "y": p.y} for p in payload.polygon]

    try:
        new_zone = zone_store.add_zone(camera_id, payload.name, poly_dicts)
        motion_manager.refresh_zones(camera_id)
        return new_zone
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.put("/cameras/{camera_id}/zones/{zone_id}")
def update_zone(
    camera_id: str,
    zone_id: str,
    payload: ZoneUpdatePayload,
    user: dict = Depends(get_current_user),
):
    _require_camera_access(camera_id, user, manage=True)
    poly_dicts = [{"x": p.x, "y": p.y} for p in payload.polygon] if payload.polygon else None

    try:
        updated = zone_store.update_zone(camera_id, zone_id, payload.name, poly_dicts)
        motion_manager.refresh_zones(camera_id)
        return updated
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.delete("/cameras/{camera_id}/zones/{zone_id}")
def delete_zone(
    camera_id: str,
    zone_id: str,
    user: dict = Depends(get_current_user),
):
    _require_camera_access(camera_id, user, manage=True)
    zone_store.delete_zone(camera_id, zone_id)
    motion_manager.refresh_zones(camera_id)
    return {"message": "Zona de detección eliminada correctamente"}


@app.delete("/cameras/{camera_id}/zones")
def clear_all_zones(
    camera_id: str,
    user: dict = Depends(get_current_user),
):
    _require_camera_access(camera_id, user, manage=True)
    zone_store.clear_all_zones(camera_id)
    motion_manager.refresh_zones(camera_id)
    return {"message": "Modo de detección en toda la imagen activado"}


@app.on_event("startup")
def startup_event():
    motion_manager.restore_active_cameras()
    if not health_checker.is_alive():
        health_checker.start()


@app.on_event("shutdown")
def shutdown_event():
    health_checker.stop()
    motion_manager.stop_all()
