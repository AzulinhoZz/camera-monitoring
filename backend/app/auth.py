import hashlib
import hmac
import logging
import os
import threading
import time
from typing import Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from supabase import create_client

from app.permissions import get_user_profile, has_camera_access

logger = logging.getLogger("auth")

security = HTTPBearer(auto_error=False)
router = APIRouter(prefix="/auth", tags=["Auth"])

_INFRA_ERROR_MARKERS = (
    "invalid api key",
    "no api key",
    "api key",
    "project not found",
    "nodename nor servname",
    "name or service not known",
    "temporary failure in name resolution",
    "connection refused",
    "connection error",
    "connect timeout",
    "timed out",
    "timeout",
    "network is unreachable",
    "certificate",
)


def _auth_client():
    """Client for end-user auth operations.

    Prefers the publishable/anon key. A server-only secret key also works as the
    GoTrue apikey, so fall back to it while ``SUPABASE_ANON_KEY`` is unset; the
    key never leaves the backend.
    """
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_ANON_KEY")
    if not key:
        key = os.getenv("SUPABASE_SECRET_KEY")
        if key:
            logger.warning(
                "SUPABASE_ANON_KEY is not set; using the server-side secret key for auth operations"
            )
    if not url or not key:
        logger.error("SUPABASE_URL and SUPABASE_ANON_KEY (or SUPABASE_SECRET_KEY) are required for auth operations")
        raise HTTPException(
            status_code=503,
            detail="El servicio de autenticación no está configurado (falta SUPABASE_ANON_KEY)",
        )
    try:
        return create_client(url, key)
    except Exception:
        logger.exception("Could not create the Supabase auth client")
        raise HTTPException(
            status_code=503,
            detail="No se pudo conectar con el servicio de autenticación",
        )


def _service_client():
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_SECRET_KEY")
    if not url or not key:
        logger.error("SUPABASE_URL and SUPABASE_SECRET_KEY are required for database operations")
        raise HTTPException(status_code=503, detail="El servicio no está configurado")
    try:
        return create_client(url, key)
    except Exception:
        logger.exception("Could not create the Supabase service client")
        raise HTTPException(status_code=503, detail="No se pudo conectar con la base de datos")


def _error_fields(exc: Exception):
    status = getattr(exc, "status", None)
    code = str(getattr(exc, "code", "") or "").lower()
    message = str(getattr(exc, "message", "") or exc or "").strip()
    return status, code, message.lower()


def _is_infrastructure_failure(status, message: str) -> bool:
    if status is None:
        return True
    if isinstance(status, int) and status >= 500:
        return True
    return any(marker in message for marker in _INFRA_ERROR_MARKERS)


class LoginPayload(BaseModel):
    email: str
    password: str


class RegisterPayload(BaseModel):
    full_name: str = Field(min_length=1, max_length=100)
    email: str
    password: str = Field(min_length=8)


class ForgotPasswordPayload(BaseModel):
    email: str


class RefreshPayload(BaseModel):
    refresh_token: str


class FCMTokenPayload(BaseModel):
    fcm_token: str = Field(min_length=20, max_length=4096)
    device_type: str = Field(default="android", pattern="^(android|ios)$")


class MediaMTXAuthPayload(BaseModel):
    ip: Optional[str] = None
    user: Optional[str] = None
    password: Optional[str] = None
    token: Optional[str] = None
    path: str
    protocol: Optional[str] = "hls"
    action: Optional[str] = "read"


_MEDIAMTX_AUTH_CACHE_SECONDS = max(0, int(os.getenv("MEDIAMTX_AUTH_CACHE_SECONDS", "60")))
_mediamtx_auth_cache: dict = {}
_mediamtx_auth_lock = threading.Lock()


def _mediamtx_cache_key(action: str, path: str, token: str) -> tuple:
    return (action, path, hashlib.sha256(token.encode("utf-8", "ignore")).hexdigest())


def _mediamtx_cache_hit(key: tuple) -> bool:
    if _MEDIAMTX_AUTH_CACHE_SECONDS <= 0:
        return False
    now = time.monotonic()
    with _mediamtx_auth_lock:
        expires_at = _mediamtx_auth_cache.get(key)
        if expires_at is None:
            return False
        if expires_at <= now:
            _mediamtx_auth_cache.pop(key, None)
            return False
    return True


def _mediamtx_cache_store(key: tuple) -> None:
    if _MEDIAMTX_AUTH_CACHE_SECONDS <= 0:
        return
    now = time.monotonic()
    with _mediamtx_auth_lock:
        if len(_mediamtx_auth_cache) > 10000:
            for stale in [k for k, exp in _mediamtx_auth_cache.items() if exp <= now]:
                _mediamtx_auth_cache.pop(stale, None)
        _mediamtx_auth_cache[key] = now + _MEDIAMTX_AUTH_CACHE_SECONDS


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
):
    if credentials is None or not credentials.credentials.strip():
        raise HTTPException(
            status_code=401,
            detail="Token de autenticación requerido",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = credentials.credentials

    try:
        supabase = _auth_client()
        response = supabase.auth.get_user(token)

        if not response.user:
            raise HTTPException(
                status_code=401,
                detail="Sesión no válida",
            )

        full_name = response.user.user_metadata.get("full_name") if response.user.user_metadata else None
        profile = get_user_profile(str(response.user.id), response.user.email, full_name)

        return profile

    except HTTPException:
        raise
    except Exception as exc:
        status, _, message = _error_fields(exc)
        if _is_infrastructure_failure(status, message):
            logger.exception("Session verification failed because Supabase Auth is unavailable")
            raise HTTPException(
                status_code=503,
                detail="No se pudo verificar la sesión. Inténtalo más tarde.",
            )
        raise HTTPException(
            status_code=401,
            detail="Token inválido o expirado",
        )


def _publish_secret_matches(supplied: Optional[str]) -> bool:
    expected = os.getenv("MEDIAMTX_PUBLISH_SECRET", "")
    if len(expected) < 32 or not supplied:
        return False
    return hmac.compare_digest(supplied, expected)


def _base_camera_paths(camera: dict) -> set:
    paths = {camera["id"], f"cam_{camera['id'][:8]}"}
    rtsp_path = urlsplit(camera.get("rtsp_url", "")).path.lstrip("/")
    if rtsp_path:
        paths.add(rtsp_path)
    return paths


def _camera_paths(camera: dict) -> set:
    """All paths a camera may publish/read, including the annotated overlay."""
    base = _base_camera_paths(camera)
    return base | {f"{path}_live" for path in base}


def _strip_live_suffix(path: str) -> str:
    return path[:-5] if path.endswith("_live") else path


def _resolve_camera_id(cameras: list, path: str) -> Optional[str]:
    """Resolve a stream path to exactly one camera.

    Camera identity paths (id / cam_<id8>) are unique. A raw RTSP path is not:
    two cameras may share `/live`, so an ambiguous match must not authorize
    whichever row the database returned first.
    """
    normalized = _strip_live_suffix(path)

    for camera in cameras:
        if normalized in {camera["id"], f"cam_{camera['id'][:8]}"}:
            return camera["id"]

    matches = {camera["id"] for camera in cameras if normalized in _base_camera_paths(camera)}
    if len(matches) == 1:
        return matches.pop()
    return None


@router.post("/mediamtx")
def authenticate_mediamtx_stream(payload: MediaMTXAuthPayload):
    """
    HTTP External Auth endpoint for MediaMTX gateway.
    Validates client authorization for HLS playlists, TS segments, and RTSP streams.
    """
    try:
        supabase = _service_client()

        if payload.action == "publish":
            if not _publish_secret_matches(payload.password):
                logger.warning("Rejected MediaMTX publish for path %s", payload.path)
                raise HTTPException(status_code=403, detail="Publicación no autorizada")

            cam_res = supabase.table("cameras").select("id, rtsp_url").execute()
            if not any(payload.path in _camera_paths(cam) for cam in (cam_res.data or [])):
                raise HTTPException(status_code=404, detail="Cámara no encontrada")

            return {"status": "authorized"}

        token = (payload.token or payload.user or payload.password or "").strip()
        if not token:
            raise HTTPException(status_code=401, detail="Token de acceso a la transmisión requerido")

        cache_key = _mediamtx_cache_key("read", payload.path, token)
        if _mediamtx_cache_hit(cache_key):
            return {"status": "authorized"}

        response = _auth_client().auth.get_user(token)
        if not response.user:
            raise HTTPException(status_code=401, detail="Token de transmisión no válido")

        full_name = response.user.user_metadata.get("full_name") if response.user.user_metadata else None
        user_profile = get_user_profile(str(response.user.id), response.user.email, full_name)

        cam_res = supabase.table("cameras").select("id, rtsp_url").execute()
        target_camera_id = _resolve_camera_id(cam_res.data or [], payload.path)

        if not target_camera_id:
            raise HTTPException(status_code=404, detail="Cámara no encontrada")

        if not has_camera_access(user_profile, target_camera_id):
            raise HTTPException(status_code=403, detail="Sin permisos para acceder a esta transmisión HLS/RTSP")

        _mediamtx_cache_store(cache_key)
        return {"status": "authorized"}

    except HTTPException:
        raise
    except Exception as exc:
        status, _, message = _error_fields(exc)
        logger.exception("MediaMTX authorization failed for path %s", payload.path)
        if _is_infrastructure_failure(status, message):
            raise HTTPException(
                status_code=503,
                detail="No se pudo verificar la autorización de la transmisión. Inténtalo más tarde.",
            )
        raise HTTPException(status_code=401, detail="No se pudo verificar la autorización de la transmisión")


@router.post("/register", status_code=201)
def register(payload: RegisterPayload):
    try:
        # Sign up must use the anon key: with the service role GoTrue skips email
        # confirmation and treats the caller as an admin.
        supabase = _auth_client()
        res = supabase.auth.sign_up({
            "email": payload.email.strip(),
            "password": payload.password,
            "options": {
                "data": {
                    "full_name": payload.full_name.strip()
                }
            }
        })

        if not res.user:
            raise HTTPException(status_code=400, detail="No se pudo registrar el usuario")

        session_data = None
        if res.session:
            session_data = {
                "access_token": res.session.access_token,
                "refresh_token": res.session.refresh_token,
            }

        profile = get_user_profile(str(res.user.id), res.user.email, payload.full_name.strip())

        return {
            "message": "Registro completado. Si Supabase requiere confirmación, revisa tu correo electrónico.",
            "user": {
                "id": str(res.user.id),
                "email": res.user.email,
                "full_name": profile["full_name"],
                "role": profile["role"],
            },
            "session": session_data
        }
    except HTTPException:
        raise
    except Exception as exc:
        status, code, message = _error_fields(exc)
        if code == "user_already_exists" or "already registered" in message or "already exists" in message:
            raise HTTPException(
                status_code=409,
                detail="Ya existe una cuenta con este correo electrónico",
            )
        if code == "weak_password" or "password should be" in message or "weak password" in message:
            raise HTTPException(
                status_code=400,
                detail="La contraseña no cumple los requisitos de seguridad",
            )
        if _is_infrastructure_failure(status, message):
            logger.exception("Registration failed because Supabase Auth is unavailable")
            raise HTTPException(
                status_code=503,
                detail="El servicio de registro no está disponible. Inténtalo más tarde.",
            )
        logger.warning("Registration rejected (status=%s, code=%s): %s", status, code, message)
        raise HTTPException(
            status_code=400,
            detail="No se pudo completar el registro. Verifica los datos e inténtalo de nuevo.",
        )


@router.post("/login")
def login(payload: LoginPayload):
    try:
        supabase = _auth_client()
        res = supabase.auth.sign_in_with_password({
            "email": payload.email.strip(),
            "password": payload.password,
        })
        if not res.session or not res.user:
            raise HTTPException(status_code=401, detail="Credenciales inválidas")

        full_name = res.user.user_metadata.get("full_name") if res.user.user_metadata else None
        profile = get_user_profile(str(res.user.id), res.user.email, full_name)

        return {
            "access_token": res.session.access_token,
            "refresh_token": res.session.refresh_token,
            "user": {
                "id": str(res.user.id),
                "email": res.user.email,
                "full_name": profile["full_name"],
                "role": profile["role"],
            }
        }
    except HTTPException:
        raise
    except Exception as exc:
        status, code, message = _error_fields(exc)
        if code == "email_not_confirmed" or "email not confirmed" in message:
            raise HTTPException(
                status_code=403,
                detail="Debes confirmar tu correo electrónico antes de iniciar sesión",
            )
        if code in ("over_request_rate_limit", "over_email_send_rate_limit", "over_sms_send_rate_limit") or status == 429:
            raise HTTPException(
                status_code=429,
                detail="Demasiados intentos. Inténtalo de nuevo más tarde.",
            )
        if _is_infrastructure_failure(status, message):
            logger.exception("Login failed because Supabase Auth is unavailable")
            raise HTTPException(
                status_code=503,
                detail="El servicio de autenticación no está disponible. Inténtalo más tarde.",
            )
        logger.info("Login rejected for %s (status=%s, code=%s)", payload.email.strip(), status, code)
        raise HTTPException(
            status_code=401,
            detail="Correo o contraseña incorrectos",
        )


@router.post("/forgot-password")
def forgot_password(payload: ForgotPasswordPayload):
    try:
        _auth_client().auth.reset_password_for_email(payload.email.strip())
    except HTTPException:
        raise
    except Exception as exc:
        status, _, message = _error_fields(exc)
        if _is_infrastructure_failure(status, message):
            logger.exception("Password reset failed because Supabase Auth is unavailable")
            raise HTTPException(
                status_code=503,
                detail="El servicio de recuperación no está disponible. Inténtalo más tarde.",
            )
        logger.warning("Password reset rejected (status=%s): %s", status, message)
    # Always return the same answer so the endpoint cannot be used to enumerate accounts.
    return {"message": "Si el correo está registrado, enviamos instrucciones para restablecer tu contraseña."}


@router.post("/refresh")
def refresh_token(payload: RefreshPayload):
    try:
        supabase = _auth_client()
        res = supabase.auth.refresh_session(payload.refresh_token)
        if not res.session or not res.user:
            raise HTTPException(status_code=401, detail="Refresh token inválido o expirado")

        full_name = res.user.user_metadata.get("full_name") if res.user.user_metadata else None
        profile = get_user_profile(str(res.user.id), res.user.email, full_name)

        return {
            "access_token": res.session.access_token,
            "refresh_token": res.session.refresh_token,
            "user": {
                "id": str(res.user.id),
                "email": res.user.email,
                "full_name": profile["full_name"],
                "role": profile["role"],
            }
        }
    except HTTPException:
        raise
    except Exception as exc:
        status, _, message = _error_fields(exc)
        if _is_infrastructure_failure(status, message):
            logger.exception("Token refresh failed because Supabase Auth is unavailable")
            raise HTTPException(
                status_code=503,
                detail="El servicio de autenticación no está disponible. Inténtalo más tarde.",
            )
        raise HTTPException(
            status_code=401,
            detail="Refresh token inválido o expirado",
        )


@router.post("/logout")
def logout(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
):
    """Revokes the Supabase session so a leaked access/refresh token stops working."""
    if credentials is None or not credentials.credentials.strip():
        raise HTTPException(
            status_code=401,
            detail="Token de autenticación requerido",
            headers={"WWW-Authenticate": "Bearer"},
        )

    revoked = False
    try:
        _service_client().auth.admin.sign_out(credentials.credentials, scope="global")
        revoked = True
    except HTTPException as exc:
        logger.warning("Session revocation unavailable: %s", exc.detail)
    except Exception as exc:
        status, _, message = _error_fields(exc)
        if status in (401, 403):
            # The token was already invalid; nothing left to revoke.
            revoked = True
        else:
            logger.warning("Session revocation failed (status=%s): %s", status, message)

    return {"status": "ok", "revoked": revoked}


@router.post("/fcm-token")
def register_fcm_token(
    payload: FCMTokenPayload,
    user: dict = Depends(get_current_user),
):
    token = payload.fcm_token.strip()
    if len(token) < 20:
        raise HTTPException(status_code=422, detail="Token FCM inválido")

    try:
        supabase = _service_client()

        existing = (
            supabase.table("user_device_tokens")
            .select("user_id")
            .eq("fcm_token", token)
            .execute()
        )
        if existing.data and existing.data[0]["user_id"] != user["id"]:
            raise HTTPException(
                status_code=409,
                detail="El token del dispositivo ya está asociado a otra cuenta",
            )

        supabase.table("user_device_tokens").upsert({
            "user_id": user["id"],
            "fcm_token": token,
            "device_type": payload.device_type,
        }, on_conflict="fcm_token").execute()
        return {"status": "registered"}
    except HTTPException:
        raise
    except Exception:
        logger.exception("FCM token registration failed")
        raise HTTPException(status_code=500, detail="No se pudo registrar el token del dispositivo")


@router.delete("/fcm-token")
def unregister_fcm_token(
    payload: FCMTokenPayload,
    user: dict = Depends(get_current_user),
):
    try:
        supabase = _service_client()
        supabase.table("user_device_tokens").delete().eq("fcm_token", payload.fcm_token.strip()).eq("user_id", user["id"]).execute()
        return {"status": "unregistered"}
    except Exception:
        logger.exception("FCM token unregistration failed")
        raise HTTPException(status_code=500, detail="No se pudo desregistrar el token del dispositivo")
