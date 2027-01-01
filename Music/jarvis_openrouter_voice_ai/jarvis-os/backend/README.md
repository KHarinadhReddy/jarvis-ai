# J.A.R.V.I.S. Backend

FastAPI backend for the J.A.R.V.I.S. Android app. It holds all AI keys and exposes authenticated endpoints for chat, vision, speech, calls, OTA updates, and planning.

## Run locally

```powershell
cd jarvis-os/backend
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
# Edit .env and add DEEPSEEK_API_KEY (or OPENROUTER_API_KEY)
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000/docs` for the API explorer.

Liveness (no auth):

```powershell
curl.exe http://127.0.0.1:8000/healthz
```

Authenticated status (replace `<token>` with `DEVICE_TOKEN` from `.env`):

```powershell
curl.exe -H "Authorization: Bearer <token>" http://127.0.0.1:8000/v1/health
```

## Endpoints

| Endpoint | Auth | Purpose |
|---|---|---|
| `GET /healthz` | None | Minimal liveness probe (`{"status":"ok"}`) for proxies and uptime checks |
| `GET /v1/health` | Bearer | Provider/model status, configured flag, call capability summary |
| `GET /v1/models` | Bearer | Ranked model catalogue |
| `GET /v1/calls/capabilities` | Bearer | LiveKit/Supabase availability and call scope |
| `GET /v1/calls/rules`, `GET /v1/calls/contacts`, `GET /v1/calls`, `GET /v1/calls/{id}/summary` | Bearer | Call rules, contacts, history, summaries |
| `POST /v1/calls/start`, `POST /v1/calls/{id}/end`, `POST /v1/calls/contacts`, `PUT /v1/calls/rules` | Bearer | Call control and configuration |
| `WS /ws/calls` | Bearer header | Live call events (query-string tokens are rejected; reconnect with backoff) |
| `POST /v1/chat/stream` | Bearer | SSE streaming chat |
| `POST /v1/chat` | Bearer | Non-streaming chat |
| `POST /v1/vision/analyze` | Bearer | Image analysis (multipart) |
| `POST /v1/tts` | Bearer | Neural TTS audio (Piper local voices or Edge fallback) |
| `POST /v1/tts/segments` | Bearer | Per-sentence MP3 clips plus pause/breath plan |
| `POST /v1/tts/segments/stream` | Bearer | Streaming per-sentence MP3 SSE |
| `POST /v1/tts/plan` | Bearer | Sentence/pause/breath plan |
| `GET /v1/tts/voices` | Bearer | Available Telugu/English voices |
| `POST /v1/agent/plan` | Bearer | Structured plan proposal |
| `GET /v1/app/latest` | Bearer | Latest OTA manifest (cloud mode suppresses private LAN URLs) |
| `GET /v1/app/apk` | Bearer | Latest OTA APK download |
| `GET /v1/webintel/status`, `POST /v1/webintel/search` | Bearer | Web intelligence status and search |

All endpoints except `GET /healthz` require `Authorization: Bearer <DEVICE_TOKEN>`.
During token rotation, `DEVICE_TOKEN_PREVIOUS` is accepted as a temporary grace
token. Per-IP rate limits apply to chat, uploads, TTS, and repeated auth
failures (`CHAT_RATE_LIMIT_PER_MINUTE`, `UPLOAD_RATE_LIMIT_PER_MINUTE`,
`TTS_RATE_LIMIT_PER_MINUTE`, `AUTH_FAILURE_RATE_LIMIT_PER_MINUTE`).

## Android connection

- Emulator: `http://10.0.2.2:8000` (or `http://127.0.0.1:8000` with `adb reverse tcp:8000 tcp:8000`)
- Physical phone on same Wi-Fi: `http://<laptop-LAN-IP>:8000` (debug builds only allow cleartext for local/private hosts)
- Production: `https://<your-host>` on the OCI Always Free VM (see `../deploy/OCI_DEPLOYMENT.md`)
- The app never receives an AI key. It stores only the device token (encrypted at rest on the phone).

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Tests use a mock provider and a fake TTS function; they do not spend AI credits.
Current local result: **114 passed, 5 warnings**.

## Production notes

- Full deployment runbook: [`../deploy/OCI_DEPLOYMENT.md`](../deploy/OCI_DEPLOYMENT.md)
  (OCI Always Free ARM64, Docker Compose, Caddy automatic HTTPS, DuckDNS,
  backups, monitoring, rollback, OTA upload).
- Put the backend behind HTTPS (the included Caddy stack) and keep port 8000
  bound to `127.0.0.1` / the private Docker network.
- Change `DEVICE_TOKEN` to a long random secret; never ship `jarvis-dev-token`.
- Set `ALLOW_MOCK=0`, keep `ALLOWED_ORIGINS` empty for Android-only use (never
  `*` in production), and set `UPDATES_LAN_URLS_ENABLED=0` in the cloud.
- The included rate limiters are in-process per-IP; replace them with Redis for
  multi-instance/multi-user deployments.
- Edge TTS is a free neural voice service without an SLA; Piper voices can be
  mounted at `TTS_VOICES_DIR` (optional). For production SLAs, add Azure
  Speech, Google Cloud TTS, or Sarvam behind the same `/v1/tts` interface.
- DeepSeek official TTS/ASR do not support Telugu; Edge TTS / Piper is used for
  Telugu and Indian English. Android STT handles input.
