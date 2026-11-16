import ipaddress
import logging
import os
import socket
from typing import Set
from urllib.parse import urlsplit

logger = logging.getLogger("net_guard")


def _private_hosts_allowed() -> bool:
    value = os.getenv("ALLOW_PRIVATE_RTSP_HOSTS", "false").strip().lower()
    return value in {"1", "true", "yes", "on"}


def _is_blocked_address(ip: ipaddress._BaseAddress) -> bool:
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def resolve_host(hostname: str) -> Set[str]:
    """Resolves a hostname into its IP addresses, raising ValueError when it fails."""
    candidate = hostname.strip("[]")
    try:
        ipaddress.ip_address(candidate)
        return {candidate}
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(candidate, None)
    except socket.gaierror as exc:
        raise ValueError(f"No se pudo resolver el host {hostname!r}") from exc

    addresses = {info[4][0] for info in infos if info and info[4]}
    if not addresses:
        raise ValueError(f"No se pudo resolver el host {hostname!r}")
    return addresses


def assert_host_allowed(hostname: str) -> None:
    """Blocks hosts that could reach internal infrastructure (SSRF guard)."""
    if not hostname:
        raise ValueError("El host es obligatorio")

    addresses = resolve_host(hostname)
    if _private_hosts_allowed():
        return

    for raw in addresses:
        try:
            ip = ipaddress.ip_address(raw.split("%")[0])
        except ValueError:
            continue
        if _is_blocked_address(ip):
            raise ValueError(
                "El host de la cámara apunta a una red privada o interna no permitida. "
                "Activa ALLOW_PRIVATE_RTSP_HOSTS=true solo si las cámaras están en tu LAN."
            )


def assert_rtsp_url_allowed(rtsp_url: str) -> None:
    parsed = urlsplit(rtsp_url.strip())
    if parsed.scheme not in ("rtsp", "rtsps") or not parsed.hostname:
        raise ValueError("Se requiere una URL RTSP válida")
    if parsed.username or parsed.password:
        raise ValueError("Por ahora, utiliza una URL RTSP sin credenciales")
    assert_host_allowed(parsed.hostname)
