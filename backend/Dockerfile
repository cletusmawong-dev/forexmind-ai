# ForexMind AI backend — persistent FastAPI service.
# Works on Render / Railway / Fly.io / HF Spaces / any Docker host.
FROM python:3.12-slim

# build stamp (compose passes GIT_COMMIT so /api/health proves what runs)
ARG GIT_COMMIT=unknown
ENV FXM_GIT_COMMIT=${GIT_COMMIT}

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY data ./data
COPY config ./config

# Safe cloud defaults (2026-12-06): live candles, signals only, kill switch
# on. Execution needs EXECUTION_MODE=mt5_bridge + EXECUTION_KILL_SWITCH=false
# + MT5_BRIDGE_URL; anything less = signals only (SIGNALS_ONLY=1 forces off).
ENV PYTHONUNBUFFERED=1 \
    REPLAY_ENABLED=0 \
    MARKET_DATA_PROVIDER=live \
    DATABASE=supabase \
    EXECUTION_MODE=off \
    EXECUTION_KILL_SWITCH=true

RUN useradd --create-home --uid 10001 fxm && chown -R fxm /app
USER fxm

EXPOSE 8000

# Health check: GET /api/health
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
