# Camera Monitoring MVP — Starter

FastAPI + Supabase + MediaMTX for local development on macOS.

## Start

1. Copy `.env.example` to `.env` and fill the Supabase project URL, a server-only secret key (`sb_secret_...` or legacy service_role) and the public `SUPABASE_ANON_KEY`. The anon key is the preferred credential for `/auth` endpoints (login, refresh, register and password reset); if it is missing the backend falls back to the server-only secret key, which GoTrue also accepts as the API key. The secret key must never be shipped in Android.
2. `docker compose up --build -d`
3. `curl http://localhost:8000/health`
4. `curl http://localhost:8000/health/db`
5. `docker compose ps`

The `/health/db` endpoint verifies access to the `public.cameras` table. Docker publishes API and MediaMTX only on `127.0.0.1` by default (`BIND_ADDR=0.0.0.0` on a trusted LAN, e.g. so physical cameras can publish RTSP). Never expose port 8000 or 8554 to the internet. The backend secret must never be shipped in Android.

MediaMTX now asks the backend (`/auth/mediamtx`) before every read or publish:

- Publishers (cameras, ffmpeg, the annotated overlay) must use `rtsp://publisher:$MEDIAMTX_PUBLISH_SECRET@<host>:8554/<path>`.
- HLS/RTSP readers must send `Authorization: Bearer <Supabase access token>`; the Android app already does this and the backend only authorizes cameras the user can access.
- Native development without Docker: `./scripts/dev-nativo.sh` (MediaMTX + uvicorn using the repo `.venv`). It exports `MTX_AUTHHTTPADDRESS` automatically.

Apply `backend/migrations/*.sql` (in order) to the Supabase project before using detection, zones, clips, retention and review features.

### Login troubleshooting

- `/health/db` must return `200`. A `503` means `SUPABASE_URL` does not resolve (paused/deleted project or wrong project ref), credentials are rejected, or migrations were not applied.
- `/auth/login` returns `401` only for wrong credentials, `403` when the email is not confirmed, `429` when rate limited, and `503` when the auth provider is unreachable or neither auth key is configured.

## Android client

- `android/` is the Jetpack Compose app. It calls the API at `http://10.0.2.2:8000` (emulator loopback to the host). `10.0.2.2` only works in the emulator: for a physical device build with `-PcameraApiBaseUrl=http://<LAN-IP>:8000/` and run Docker with `BIND_ADDR=0.0.0.0` on a trusted LAN.
- Live view uses MediaMTX HLS. The backend builds `HLS_BASE_URL/<camera-path>/index.m3u8`; set `HLS_BASE_URL` to `http://<LAN-IP>:8888` when running on a physical device. The camera RTSP stream must be published into MediaMTX under that path.
- Push notifications require `android/app/google-services.json` (then the Google Services Gradle plugin is applied automatically) and a backend Firebase service account at `FIREBASE_CREDENTIALS_PATH`.
- Motion detection runs on the backend (OpenCV), not on the device: capture → detect → event + evidence + clip → FCM alert.
- Weapon detection runs on the same motion worker: when movement is detected, a bundled YOLOv8n ONNX model (`backend/models/gun_detector.onnx`, classes `pistol`/`knife`) checks the frame at most once per `GUN_DETECTION_SCAN_INTERVAL_SECONDS`. A match creates a `gun_detected` event with a red-box annotated evidence frame and a dedicated high-priority push, throttled by `GUN_ALERT_COOLDOWN_SECONDS`.
- The weapon model is third-party and is **not** a certified security system: expect false positives and false negatives. Tune `GUN_DETECTION_CONFIDENCE` (default `0.35`) for your scene and always verify the evidence image. Set `GUN_DETECTION_ENABLED=false` to disable it. No new migration is required.

### Pruebas en dispositivo real (LAN)

1. Backend: `BIND_ADDR=0.0.0.0`, `HLS_BASE_URL=http://<LAN-IP>:8888`, `ALLOW_PRIVATE_RTSP_HOSTS=true` (las cámaras suelen estar en la LAN) y un `MEDIAMTX_PUBLISH_SECRET` de 32+ caracteres.
2. Compila el APK apuntando al host de la LAN:
   `cd android && ./gradlew installDebug -PcameraApiBaseUrl=http://<LAN-IP>:8000/`
3. Publica la cámara en MediaMTX con credenciales de publicación y el path de la cámara:
   `ffmpeg -rtsp_transport tcp -i rtsp://usuario:clave@<IP-CAMARA>/stream -c copy -f rtsp rtsp://publisher:<MEDIAMTX_PUBLISH_SECRET>@<LAN-IP>:8554/<path>`
4. El teléfono y el host deben estar en la misma red y el firewall debe permitir 8000, 8554 y 8888. El APK de release exige HTTPS; para pruebas en LAN usa el build `debug`.
5. En la app, inicia sesión, abre la cámara y verifica: vídeo HLS, caja de detección superpuesta, notificación push y reproducción del clip de evidencia. La pantalla en vivo usa `FLAG_SECURE`, así que las capturas de pantalla saldrán en negro (es intencional).

