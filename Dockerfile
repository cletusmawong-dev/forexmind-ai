# ForexMind AI backend — root Dockerfile.
# (Render's API-created services default to context "." — this file lets the
# service build without overriding the context. Same image as backend/Dockerfile.)
FROM python:3.12-slim

WORKDIR /app

COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/app ./app
COPY backend/data ./data

# Safe cloud defaults (2026-12-06): live candles, signals only, kill switch
# on. Any of these can be overridden by the host env, but SIGNALS_ONLY=1 is
# the hard stop - flip it only on a box that is meant to trade.
ENV PYTHONUNBUFFERED=1 \
    REPLAY_ENABLED=0 \
    MARKET_DATA_PROVIDER=live \
    DATABASE=supabase \
    SIGNALS_ONLY=1 \
    EXECUTION_MODE=off \
    EXECUTION_KILL_SWITCH=true

RUN useradd --create-home --uid 10001 fxm && chown -R fxm /app
USER fxm

EXPOSE 8000

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
