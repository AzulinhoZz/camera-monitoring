import logging
import os
from typing import Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from supabase import create_client

from app.auth import get_current_user
from app.camera_config import config_store
from app.connectivity_checker import check_and_update_camera
from app.motion_detector import motion_manager
from app.net_guard import assert_rtsp_url_allowed
from app.permissions import can_manage_camera, has_camera_access, get_authorized_camera_ids

logger = logging.getLogger("cameras")

router = APIRouter(prefix="/cameras", tags=["Cameras"])

MAX_CAMERAS_PER_USER = max(1, int(os.getenv("MAX_CAMERAS_PER_USER", "10")))
_STORAGE_BUCKETS = ("motion-evidence", "motion-clips")


def _validate_rtsp_url(rtsp_url: str) -> None:
    try:
        assert_rtsp_url_allowed(rtsp_url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


class CameraCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    rtsp_url: str = Field(min_length=10, max_length=2048)


class CameraUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    rtsp_url: Optional[str] = Field(None, min_length=1, max_length=2048)


def _hls_base_url() -> str:
    return os.getenv("HLS_BASE_URL", "http://10.0.2.2:8888").rstrip("/")


def _format_camera(record: dict) -> dict:
    rtsp_url = record.get("rtsp_url", "")
    parsed = urlsplit(rtsp_url)
    path = parsed.path.lstrip('/') if parsed and parsed.path else ""
    if not path:
        path = f"cam_{record['id'][:8]}"

    cfg = config_store.get_config(record["id"])
    stream_path = motion_manager.active_overlay_path(record["id"], path) or path

    return {
        "id": record["id"],
        "user_id": record.get("user_id"),
        "name": record["name"],
        "rtsp_url": rtsp_url,
        "status": record.get("status", "online"),
        "last_seen_at": record.get("last_seen_at") or record.get("created_at"),
        "created_at": record.get("created_at"),
        "stream_path": stream_path,
        "hls_url": f"{_hls_base_url()}/{stream_path}/index.m3u8",
        "motion_enabled": cfg.get("motion_enabled", True)
    }


@router.post("", status_code=201)
def create_camera(
    camera: CameraCreate,
    user: dict = Depends(get_current_user),
):
    _validate_rtsp_url(camera.rtsp_url)

    client = create_client(
        os.environ["SUPABASE_URL"],
        os.environ["SUPABASE_SECRET_KEY"],
    )

    owned = (
        client.table("cameras")
        .select("id")
        .eq("user_id", user["id"])
        .execute()
        .data
    ) or []
    if len(owned) >= MAX_CAMERAS_PER_USER:
        raise HTTPException(
            status_code=429,
            detail=f"Alcanzaste el límite de {MAX_CAMERAS_PER_USER} cámaras por cuenta",
        )

    insert_data = {
        "user_id": user["id"],
        "name": camera.name.strip(),
        "rtsp_url": camera.rtsp_url,
        "status": "online",
    }
    if user.get("organization_id"):
        insert_data["organization_id"] = user.get("organization_id")

    result = client.table("cameras").insert(insert_data).execute()

    if not result.data:
        raise HTTPException(status_code=500, detail="Error al crear la cámara")

    rec = result.data[0]

    # Automatically start motion detector worker for new camera by default
    motion_manager.start_detector(
        camera_id=rec["id"],
        rtsp_url=rec["rtsp_url"],
        min_area=1500,
        threshold=25,
        cooldown_seconds=5.0
    )

    return _format_camera(rec)


@router.get("")
def list_cameras(user: dict = Depends(get_current_user)):
    try:
        client = create_client(
            os.environ["SUPABASE_URL"],
            os.environ["SUPABASE_SECRET_KEY"],
        )

        auth_ids = get_authorized_camera_ids(user)
        if not auth_ids:
            return {"total": 0, "cameras": []}

        result = (
            client.table("cameras")
            .select("id,user_id,name,rtsp_url,status,created_at,last_seen_at")
            .in_("id", auth_ids)
            .order("created_at", desc=True)
            .execute()
        )

        formatted = [_format_camera(rec) for rec in result.data]

        return {
            "total": len(formatted),
            "cameras": formatted,
        }

    except Exception:
        logger.exception("Failed to list cameras for user %s", user.get("id"))
        raise HTTPException(
            status_code=503,
            detail="No se pudieron consultar las cámaras",
        )


@router.get("/{camera_id}")
def get_camera(camera_id: str, user: dict = Depends(get_current_user)):
    try:
        if not has_camera_access(user, camera_id):
            raise HTTPException(status_code=404, detail="Cámara no encontrada o no tiene permisos")

        client = create_client(
            os.environ["SUPABASE_URL"],
            os.environ["SUPABASE_SECRET_KEY"],
        )

        result = (
            client.table("cameras")
            .select("id,user_id,name,rtsp_url,status,created_at,last_seen_at")
            .eq("id", camera_id)
            .execute()
        )

        if not result.data:
            raise HTTPException(status_code=404, detail="Cámara no encontrada o no tiene permisos")

        return _format_camera(result.data[0])

    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to fetch camera %s", camera_id)
        raise HTTPException(
            status_code=500,
            detail="Error al obtener la cámara",
        )


@router.get("/{camera_id}/stream-url")
def get_camera_stream_url(camera_id: str, user: dict = Depends(get_current_user)):
    if not has_camera_access(user, camera_id):
        raise HTTPException(status_code=403, detail="No tiene permisos para acceder a la transmisión de esta cámara")

    client = create_client(
        os.environ["SUPABASE_URL"],
        os.environ["SUPABASE_SECRET_KEY"],
    )

    result = client.table("cameras").select("id, rtsp_url").eq("id", camera_id).execute()
    if not result.data:
        raise HTTPException(status_code=404, detail="Cámara no encontrada")

    formatted = _format_camera(result.data[0])
    return {
        "camera_id": camera_id,
        "hls_url": formatted["hls_url"],
        "stream_path": formatted["stream_path"]
    }


@router.post("/{camera_id}/check-connection")
def check_camera_connection_endpoint(camera_id: str, user: dict = Depends(get_current_user)):
    try:
        # Probing opens outbound connections and may start the detector, so a
        # read-only grant is not enough.
        if not can_manage_camera(user, camera_id):
            raise HTTPException(status_code=404, detail="Cámara no encontrada o no tiene permisos")

        client = create_client(
            os.environ["SUPABASE_URL"],
            os.environ["SUPABASE_SECRET_KEY"],
        )

        result = (
            client.table("cameras")
            .select("id,user_id,name,rtsp_url")
            .eq("id", camera_id)
            .execute()
        )

        if not result.data:
            raise HTTPException(status_code=404, detail="Cámara no encontrada o no tiene permisos")

        cam = result.data[0]
        check_and_update_camera(cam["id"], cam["rtsp_url"])

        fresh_res = client.table("cameras").select("*").eq("id", camera_id).execute()
        return _format_camera(fresh_res.data[0])

    except HTTPException:
        raise
    except Exception:
        logger.exception("Connection check failed for camera %s", camera_id)
        raise HTTPException(
            status_code=500,
            detail="Error al verificar la conexión",
        )


@router.put("/{camera_id}")
def update_camera(
    camera_id: str,
    camera_update: CameraUpdate,
    user: dict = Depends(get_current_user),
):
    try:
        if not can_manage_camera(user, camera_id):
            raise HTTPException(status_code=404, detail="Cámara no encontrada o no tiene permisos")

        client = create_client(
            os.environ["SUPABASE_URL"],
            os.environ["SUPABASE_SECRET_KEY"],
        )

        existing_res = (
            client.table("cameras")
            .select("id, name, rtsp_url, user_id")
            .eq("id", camera_id)
            .execute()
        )

        if not existing_res.data:
            raise HTTPException(status_code=404, detail="Cámara no encontrada o no tiene permisos")

        existing_cam = existing_res.data[0]
        update_data = {}

        if camera_update.name is not None and camera_update.name.strip():
            update_data["name"] = camera_update.name.strip()

        if camera_update.rtsp_url is not None and camera_update.rtsp_url.strip():
            _validate_rtsp_url(camera_update.rtsp_url.strip())
            update_data["rtsp_url"] = camera_update.rtsp_url.strip()

        if not update_data:
            return _format_camera(existing_cam)

        res = (
            client.table("cameras")
            .update(update_data)
            .eq("id", camera_id)
            .execute()
        )

        if not res.data:
            raise HTTPException(status_code=500, detail="Error al actualizar la cámara")

        updated_record = res.data[0]

        if "rtsp_url" in update_data and update_data["rtsp_url"] != existing_cam["rtsp_url"]:
            cfg = config_store.get_config(camera_id)
            if cfg.get("motion_enabled", True):
                motion_manager.stop_detector(camera_id)
                motion_manager.start_detector(
                    camera_id=camera_id,
                    rtsp_url=updated_record["rtsp_url"],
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

        return _format_camera(updated_record)

    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to update camera %s", camera_id)
        raise HTTPException(
            status_code=500,
            detail="Error al actualizar la cámara",
        )


def _iter_storage_entries(client, bucket: str, prefix: str, depth: int = 0):
    if depth > 3:
        return
    try:
        entries = client.storage.from_(bucket).list(prefix) or []
    except Exception as exc:
        logger.warning(f"No se pudo listar {bucket}/{prefix}: {exc}")
        return
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not name:
            continue
        child = f"{prefix}/{name}"
        if entry.get("id") is None and entry.get("metadata") is None:
            yield from _iter_storage_entries(client, bucket, child, depth + 1)
        else:
            yield child


def _purge_camera_storage(client, owner_id: str, camera_id: str) -> None:
    prefix = f"{owner_id}/{camera_id}"
    for bucket in _STORAGE_BUCKETS:
        paths = list(_iter_storage_entries(client, bucket, prefix))
        for start in range(0, len(paths), 100):
            try:
                client.storage.from_(bucket).remove(paths[start:start + 100])
            except Exception as exc:
                logger.warning(f"No se pudieron borrar objetos de {bucket}: {exc}")


@router.delete("/{camera_id}")
def delete_camera(camera_id: str, user: dict = Depends(get_current_user)):
    try:
        if not can_manage_camera(user, camera_id):
            raise HTTPException(status_code=404, detail="Cámara no encontrada o no tiene permisos")

        client = create_client(
            os.environ["SUPABASE_URL"],
            os.environ["SUPABASE_SECRET_KEY"],
        )

        existing = (
            client.table("cameras")
            .select("id, user_id")
            .eq("id", camera_id)
            .execute()
            .data
        ) or []

        motion_manager.stop_detector(camera_id)
        config_store.delete_config(camera_id)

        if existing:
            _purge_camera_storage(client, existing[0]["user_id"], camera_id)

        client.table("cameras").delete().eq("id", camera_id).execute()

        return {"message": "Cámara eliminada correctamente"}

    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to delete camera %s", camera_id)
        raise HTTPException(
            status_code=500,
            detail="Error al eliminar la cámara",
        )
