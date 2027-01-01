from __future__ import annotations

import asyncio
import logging
import time
import uuid

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import JSONResponse

from .config import get_settings
from .local_tts import warm as warm_tts
from .model_catalog import get_catalog
from .providers import ProviderError, close_shared_http_client, warm_provider_connections
from .routes import agent, app_update, auth, calls, chat, health, openai_compat, speech, vision, webintel
from .security import require_device

settings = get_settings()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("jarvis")

app = FastAPI(
    title=settings.app_name,
    version=settings.version,
    description="Authenticated AI, vision, speech, planning, and free call assistant backend for J.A.R.V.I.S. Mobile.",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

if settings.origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-CSRF-Token", "X-Admin-Token"],
    )


# API documentation is protected just like every other operator surface.
@app.get("/openapi.json", include_in_schema=False, dependencies=[Depends(require_device)])
async def protected_openapi():
    return JSONResponse(app.openapi())


@app.get("/docs", include_in_schema=False, dependencies=[Depends(require_device)])
async def protected_docs():
    return get_swagger_ui_html(openapi_url="/openapi.json", title=f"{settings.app_name} docs")


@app.get("/redoc", include_in_schema=False, dependencies=[Depends(require_device)])
async def protected_redoc():
    return get_redoc_html(openapi_url="/openapi.json", title=f"{settings.app_name} docs")


@app.middleware("http")
async def request_context(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
    request.state.request_id = request_id
    started = time.perf_counter()
    response = await call_next(request)
    elapsed = (time.perf_counter() - started) * 1000
    response.headers["X-Request-ID"] = request_id
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    log.info(
        "%s %s %s %.1fms",
        request.method,
        request.url.path,
        response.status_code,
        elapsed,
    )
    return response


@app.exception_handler(ProviderError)
async def provider_error_handler(request: Request, exc: ProviderError):
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": str(exc), "request_id": getattr(request.state, "request_id", "")},
    )


app.include_router(health.router)
app.include_router(auth.router)
app.include_router(chat.router)
app.include_router(openai_compat.router)
app.include_router(vision.router)
app.include_router(speech.router)
app.include_router(agent.router)
app.include_router(calls.router)
app.include_router(webintel.router)
app.include_router(app_update.router)


@app.on_event("startup")
async def startup() -> None:
    log.info("J.A.R.V.I.S. backend %s online (provider=%s)", settings.version, settings.provider_name)
    if settings.provider_name == "unconfigured":
        log.warning("No AI key configured; chat and vision will return 503. TTS still works.")
    if settings.livekit_configured:
        log.info("Free call assistant ready (LiveKit=%s, Supabase=%s)", settings.livekit_url, settings.supabase_configured)
    else:
        log.warning("Call APIs are present but LiveKit is unconfigured; /v1/calls/start returns 503.")
    # Warm the model catalogue in the background. Without this, the first
    # /v1/health or model-picker request pays a cold OpenRouter round trip.
    asyncio.create_task(get_catalog(settings))
    # Pre-open TLS connections to Groq and OpenRouter so the first chat
    # turn does not pay for DNS and the TLS handshake.
    asyncio.create_task(warm_provider_connections(settings))
    # Load the local voice models in a worker thread. The first spoken word
    # should not wait for an 800ms model load.
    asyncio.create_task(asyncio.to_thread(warm_tts))


@app.on_event("shutdown")
async def shutdown() -> None:
    await close_shared_http_client()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=False)
