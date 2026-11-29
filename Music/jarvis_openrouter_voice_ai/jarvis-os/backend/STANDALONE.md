# J.A.R.V.I.S. backend — truly standalone (no laptop) hosting

The app only needs the backend reachable at a public **HTTPS** URL. The backend holds
all AI keys; the phone never stores an AI key — only the bearer `DEVICE_TOKEN`.

This project already runs on a public host with **no code changes**, because:

- It binds `0.0.0.0`.
- It starts with `uvicorn app.main:app`.
- `PORT` is taken from the environment (`--port $PORT` / `${PORT:-8000}`).
- All secrets are injected via environment variables (no `.env` needed in the image).
- `ALLOW_MOCK=false` in production; provider order is DeepSeek → OpenRouter → (tests-only mock).

## Option A — Render (one click)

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

## Option B — Fly.io

```bash
cd jarvis-os/backend
fly launch                 # creates app, writes fly.toml
fly secrets set OPENROUTER_API_KEY=... DEVICE_TOKEN=...
fly deploy
```

## Option C — Railway

- New Project → GitHub repo → root directory `jarvis-os/backend`.
- Build `pip install -r requirements.txt`, start `uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
- Set `OPENROUTER_API_KEY`, `DEVICE_TOKEN`, `ALLOW_MOCK=false`.

## Option D — Any Docker host

```bash
docker build -t jarvis-backend .
docker run -p 8000:8000 \
  -e OPENROUTER_API_KEY=... \
  -e DEVICE_TOKEN=... \
  -e ALLOW_MOCK=false \
  jarvis-backend
```

## Then point the app at the public URL

On the phone app → **Settings → Backend URL**, enter your public HTTPS URL, e.g.:

```
https://jarvis-ai-backend.onrender.com
```

and set **Device token** to the same `DEVICE_TOKEN`.

To make it truly no-touch, bake it in at build time in
`jarvis-os/android/app/build.gradle.kts`:

```kotlin
// debug
buildConfigField("String", "DEFAULT_BACKEND_URL", "\"https://jarvis-ai-backend.onrender.com\"")
buildConfigField("String", "DEFAULT_DEVICE_TOKEN", "\"<long random token>\"")
```

```kotlin
// release block
buildConfigField("String", "DEFAULT_BACKEND_URL", "\"https://jarvis-ai-backend.onrender.com\"")
buildConfigField("String", "DEFAULT_DEVICE_TOKEN", "\"<long random token>\"")
```

and rebuild + reinstall. Then **no laptop, no `adb reverse`, no local backend** is required.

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
- The ngrok URL used during development is temporary and depends on this PC. Use a
  real host (Render/Fly/Railway/Docker) for anything that must survive a reboot.
- Without Supabase, call state is memory-only and resets when the backend restarts.
- "Connect approved caller" means an app-to-app call invitation, not a phone-network transfer.

## Verify

```bash
curl https://your-public-url/v1/health
# expect {"status":"online",...,"provider":"openrouter",...,"configured":true}
# /v1/health also includes the ranked free model list (models + model_details).
curl https://your-public-url/v1/models
# all zero-cost OpenRouter models, ranked strongest first; JSON API for the app
# Open https://your-public-url/models in a browser for the readable HUD page.
curl https://your-public-url/v1/calls/capabilities
# {"livekit":true|false,"supabase":true|false,"scope":[...],"limitations":[...]}
# Open https://your-public-url/calls for the call-control HUD (needs device token).
```

## Security

- `ALLOW_MOCK=false`.
- Long random `DEVICE_TOKEN`.
- `ALLOWED_ORIGINS` left empty for Android-only use.
- Keys only in platform env, never in the repo.
