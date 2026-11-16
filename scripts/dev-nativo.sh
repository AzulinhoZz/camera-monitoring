#!/usr/bin/env bash
# Stack de desarrollo sin Docker: MediaMTX nativo + backend FastAPI con .venv.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ ! -f "$ROOT_DIR/.env" ]]; then
  echo "Falta .env en la raíz. Copia .env.example y completa SUPABASE_URL y SUPABASE_SECRET_KEY." >&2
  exit 1
fi

set -a
# shellcheck disable=SC1091
. "$ROOT_DIR/.env"
set +a

export HLS_BASE_URL="${HLS_BASE_URL:-http://10.0.2.2:8888}"
# MediaMTX calls the backend to authorize every read/publish request.
export MTX_AUTHHTTPADDRESS="${MTX_AUTHHTTPADDRESS:-http://127.0.0.1:8000/auth/mediamtx}"

VENV="$ROOT_DIR/.venv"
if [[ ! -x "$VENV/bin/uvicorn" ]]; then
  echo "No hay venv utilizable en $VENV" >&2
  echo "Créalo con: python3 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt" >&2
  exit 1
fi

MEDIAMTX_BIN="$(command -v mediamtx || true)"
if [[ -z "$MEDIAMTX_BIN" ]]; then
  echo "mediamtx no está instalado. Instálalo con: brew install mediamtx" >&2
  exit 1
fi

for port in 8000 8888; do
  if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "El puerto $port ya está ocupado:" >&2
    lsof -nP -iTCP:"$port" -sTCP:LISTEN | tail -n +2 >&2
    echo "Si son los contenedores: docker compose stop" >&2
    exit 1
  fi
done

if lsof -nP -iTCP:8554 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Aviso: el puerto 8554 ya tiene un listener (suele ser el emulador de Android)."
  echo "MediaMTX escuchará en la LAN; usa rtsp://<LAN-IP>:8554/<path>, no 127.0.0.1."
fi

LOG_DIR="$ROOT_DIR/.dev"
mkdir -p "$LOG_DIR"
MTX_PID=""
API_PID=""

cleanup() {
  trap - EXIT INT TERM
  [[ -n "$API_PID" ]] && kill "$API_PID" 2>/dev/null || true
  [[ -n "$MTX_PID" ]] && kill "$MTX_PID" 2>/dev/null || true
  wait 2>/dev/null || true
  echo
  echo "Stack detenido."
}
trap cleanup EXIT INT TERM

"$MEDIAMTX_BIN" "$ROOT_DIR/gateway/mediamtx.yml" >"$LOG_DIR/mediamtx.log" 2>&1 &
MTX_PID=$!

(
  cd "$ROOT_DIR/backend"
  exec "$VENV/bin/uvicorn" app.main:app --host 127.0.0.1 --port 8000
) >"$LOG_DIR/backend.log" 2>&1 &
API_PID=$!

ready=""
for _ in $(seq 1 60); do
  if ! kill -0 "$API_PID" 2>/dev/null; then
    echo "El backend terminó durante el arranque. Últimas líneas:" >&2
    tail -n 30 "$LOG_DIR/backend.log" >&2
    exit 1
  fi
  if curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 0.5
done

if [[ -z "$ready" ]]; then
  echo "El backend no respondió en 30 s. Revisa $LOG_DIR/backend.log" >&2
  exit 1
fi

LAN_IP="$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true)"

echo "Backend:       http://127.0.0.1:8000  (emulador: http://10.0.2.2:8000)"
echo "MediaMTX RTSP: puerto 8554 · HLS: puerto 8888"
echo "HLS_BASE_URL:  $HLS_BASE_URL"
if [[ -n "$LAN_IP" ]]; then
  echo "LAN:           publica RTSP a rtsp://$LAN_IP:8554/<path> y usa HLS http://$LAN_IP:8888/<path>/index.m3u8"
fi
echo "Logs:          $LOG_DIR/backend.log · $LOG_DIR/mediamtx.log"
echo "Ctrl-C para detener."

while kill -0 "$MTX_PID" 2>/dev/null && kill -0 "$API_PID" 2>/dev/null; do
  sleep 1
done

echo "Uno de los procesos terminó; revisa los logs." >&2
exit 1
