FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HOST=0.0.0.0 \
    PORT=8000 \
    UPDATES_DIR=/data/releases \
    TTS_VOICES_DIR=/data/voices \
    AUTH_STATE_PATH=/data/auth/auth_state.json

WORKDIR /app

RUN groupadd --system jarvis \
    && useradd --system --gid jarvis --create-home --home-dir /home/jarvis jarvis

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN mkdir -p /data/releases /data/voices /data/auth \
    && chown -R jarvis:jarvis /data /app

USER jarvis

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"

# Never bake keys into the image; inject secrets at runtime through .env.
# --no-access-log keeps request lines (including legacy WS ?token= URLs) out of
# logs; application logs remain enabled. Proxy headers are trusted only from
# the compose network (FORWARDED_ALLOW_IPS=* is safe because port 8000 is
# published on 127.0.0.1 only and Caddy is the only other container).
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips=${FORWARDED_ALLOW_IPS:-127.0.0.1} --no-access-log"]
