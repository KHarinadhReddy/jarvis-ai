# J.A.R.V.I.S. backend — truly standalone (no laptop) hosting

The app only needs the backend reachable at a public **HTTPS** URL. The backend holds
all AI keys; the phone never stores an AI key — only the bearer `DEVICE_TOKEN`.

This project already runs on a public host with **no code changes**, because:

- It binds `0.0.0.0`.
- It starts with `uvicorn app.main:app`.
- `PORT` is taken from the environment (`--port $PORT` / `${PORT:-8000}`).
- All secrets are injected via environment variables (no `.env` needed in the image).
- `ALLOW_MOCK=false` in production; provider order is DeepSeek → OpenRouter → (tests-only mock).

## Option A — OCI Always Free ARM64 VM (recommended, no ngrok)

The included production stack runs the backend in Docker behind Caddy with
automatic Let's Encrypt HTTPS on an OCI Always Free Ampere A1 (ARM64) Ubuntu VM.
It uses no ngrok, no paid resources, and keeps port 8000 private.

Follow the complete runbook in [`../deploy/OCI_DEPLOYMENT.md`](../deploy/OCI_DEPLOYMENT.md).
It covers OCI instance/security-list setup, DNS or DuckDNS, `.env` secrets,
`install.sh`/`deploy.sh`, verification, monitoring, backups, rollback, Android
endpoint injection, and OTA upload to the VM.

## Option B — Render (one click)

1. Push this repo to GitHub.
2. Render → **New Blueprint** → pick `KHarinadhReddy/jarvis-ai`.
   If Render asks for the Blueprint path, use `jarvis-os/backend/render.yaml`.
3. It reads that `render.yaml`. On prompt, set secrets (`sync: false` entries):
   - `OPENROUTER_API_KEY` (and/or `DEEPSEEK_API_KEY`)
   - `DEVICE_TOKEN` (long random string)
   - Optional for calls: `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`,
     `SUPABASE_URL`, `SUPABASE_SERVICE_KEY`. Leave blank to keep call APIs present
     but `/v1/calls/start` honestly disabled.
4. Deploy → you get `https://jarvis-ai-backend.onrender.com`.

## Option C — Fly.io

```bash
cd jarvis-os/backend
fly launch                 # creates app, writes fly.toml
fly secrets set OPENROUTER_API_KEY=... DEVICE_TOKEN=...
fly deploy
```

## Option D — Railway

- New Project → GitHub repo → root directory `jarvis-os/backend`.
- Build `pip install -r requirements.txt`, start `uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
- Set `OPENROUTER_API_KEY`, `DEVICE_TOKEN`, `ALLOW_MOCK=false`.

## Option E — Any Docker host

```bash
docker build -t jarvis-backend .
docker run -p 127.0.0.1:8000:8000 \
  -e OPENROUTER_API_KEY=... \
  -e DEVICE_TOKEN=... \
  -e ALLOW_MOCK=false \
  jarvis-backend
```

Put Caddy or another TLS reverse proxy in front of it and never publish port
8000 on a public interface.

## Then point the app at the public URL

On the phone app → **Settings → Backend URL**, enter your public HTTPS URL, e.g.:

```
https://jarvis.example.com
```

and set **Device token** to the same `DEVICE_TOKEN`.

To make it truly no-touch, inject the endpoint and token at build time instead
of editing `build.gradle.kts`. Priority:

1. Environment variables `JARVIS_BACKEND_URL` and `JARVIS_DEVICE_TOKEN`.
2. `jarvis.backendUrl` and `jarvis.deviceToken` in
   `jarvis-os/android/local.properties` (gitignored).

```properties
# jarvis-os/android/local.properties
jarvis.backendUrl=https://jarvis.example.com
jarvis.deviceToken=<long random token>
```

Then rebuild + reinstall (`gradlew.bat :app:assembleDebug`). No laptop, no
`adb reverse`, and no local backend are required. Until a permanent endpoint is
configured, builds keep the legacy ngrok fallback so existing installs keep
working; existing installs migrate their saved URL only after an authenticated
`/v1/health` probe against the newly built-in endpoint succeeds. Release builds
require HTTPS and disable cleartext traffic.

## Free call assistant (LiveKit + Supabase)

The call stack is three processes. **No AI key is ever placed in the APK.**
The phone receives only a short-lived LiveKit participant token from the backend.

```
Android /calls HUD ──HTTP──> FastAPI (rules, contacts, tokens, logs, webhooks)
                                  │  HTTPS
                                  ├──> LiveKit Cloud free project (WebRTC room)
                                  └──> Supabase Free REST (optional persistence)

LiveKit Agent worker (cloud VM) ──> LiveKit room (STT → LLM → TTS, barge-in)
                                 └──> FastAPI (read rules/contacts, write events)
```

### 1. Backend environment (add to the host)

```bash
LIVEKIT_URL=wss://your-project.livekit.cloud
LIVEKIT_API_KEY=...
LIVEKIT_API_SECRET=...
LIVEKIT_AGENT_NAME=jarvis-call-agent

# Optional persistence. If empty, state is honest in-memory only.
SUPABASE_URL=https://your-project.supabase.co
SUPABASE_SERVICE_KEY=...          # service-role key, NEVER the anon key

CALL_SCREENING_ENABLED=0          # off until you deliberately enable it
CALL_MAX_DURATION_SECONDS=600
```

### 2. Supabase Free schema

Run `backend/supabase/schema.sql` once in the Supabase SQL Editor.
RLS is enabled with **no public policies**; only the service-role key bypasses it.
The anon key must never be shipped in the app or worker.

### 3. Agent worker (a separate cloud VM, not the phone)

```bash
cd jarvis-os/call_agent
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt   # Windows
# or: .venv/bin/pip install -r requirements.txt
cp .env.example .env
# fill LIVEKIT_* and JARVIS_BACKEND_URL (public HTTPS URL)
python worker.py dev                             # local smoke test
python worker.py start                           # production worker
```

Agent environment highlights:

| Variable | Purpose |
|---|---|
| `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` | Same free LiveKit project as the backend |
| `LIVEKIT_AGENT_NAME` | Must equal the backend's `LIVEKIT_AGENT_NAME` (room dispatch) |
| `JARVIS_BACKEND_URL` | Public HTTPS backend URL the worker can reach |
| `DEVICE_TOKEN` | Same device token as the backend (worker-to-backend calls) |
| `OPENROUTER_API_KEY` | Free OpenRouter key; no key in APK |
| `CALL_MODEL`, `CALL_FALLBACK_MODELS` | Free model and fallback list |
| `CALL_STT_MODEL`, `CALL_TTS_MODEL`, `CALL_TTS_VOICE` | LiveKit Inference models/voices |

If `OPENROUTER_API_KEY` is missing, the worker falls back to LiveKit Inference.
If LiveKit credentials are missing, `/v1/calls/start` returns **503** with a clear
reason and creates no fake room.

### 4. What is actually supported

- App-to-app WebRTC calls started from the `/calls` HUD or the Android **Calls** tab.
- Inbound **screening**: greet, ask name/purpose, check approved contacts, take messages, end politely.
- Telugu and English voice behaviour, barge-in, live transcripts, and call history.
- Signed LiveKit webhooks for room lifecycle events.

### Honest limitations

- **No arbitrary outbound phone calls.** The free scope does not include SIP/PSTN dialing.
- **No guaranteed uptime or SLA.** LiveKit, Supabase, and OpenRouter are free tiers.
- Free OpenRouter models can return `429 free-models-per-day`; replies may fail until reset.
- The ngrok tunnel is no longer part of the production architecture. Use the
  OCI Always Free deployment (`../deploy/OCI_DEPLOYMENT.md`) or another
  permanent HTTPS host; the OCI bundle is prepared but was not provisioned or
  verified in this workspace.
- Without Supabase, call state is memory-only and resets when the backend restarts.
- "Connect approved caller" means an app-to-app call invitation, not a phone-network transfer.

## Verify

```bash
BASE="https://your-public-url"
TOKEN="<DEVICE_TOKEN>"

# Public liveness only (no auth): {"status":"ok"}
curl -fsS "${BASE}/healthz"

# Everything below requires the device token; without it expect 401.
curl -fsS -H "Authorization: Bearer ${TOKEN}" "${BASE}/v1/health"
# expect {"status":"online",...,"provider":"openrouter",...,"configured":true}
# /v1/health also includes the ranked free model list (models + model_details).
curl -fsS -H "Authorization: Bearer ${TOKEN}" "${BASE}/v1/models"
# all zero-cost OpenRouter models, ranked strongest first; JSON API for the app
# Open https://your-public-url/models in a browser for the readable HUD page.
curl -fsS -H "Authorization: Bearer ${TOKEN}" "${BASE}/v1/calls/capabilities"
# {"livekit":true|false,"supabase":true|false,"scope":[...],"limitations":[...]}
# Open https://your-public-url/calls for the call-control HUD (needs device token).
# The call WebSocket at wss://your-public-url/ws/calls also requires
# "Authorization: Bearer <token>" (query-string tokens are not supported).
```

## Security

- `ALLOW_MOCK=false`.
- Long random `DEVICE_TOKEN`; rotation can use `DEVICE_TOKEN_PREVIOUS` temporarily.
- `ALLOWED_ORIGINS` left empty for Android-only use (never `*` in production).
- Keys only in platform env / the server `.env`, never in the repo or APK.
- Public HTTPS only; backend port 8000 stays bound to loopback behind Caddy.
- Per-IP rate limits apply to chat, uploads, TTS, and repeated auth failures.
