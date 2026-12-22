"""
HTTP API for the Family Assistant app (stage 1, step 1: only /health).

Runs as its own systemd service (familybot-api) on 127.0.0.1:8080 behind
Caddy, which terminates HTTPS for api.ostinai.com. Kept separate from the
Telegram bot (familybot) so restarting one never takes down the other.

Run locally:
    cd app && python3 -m uvicorn api.main:app --host 127.0.0.1 --port 8080
"""

from fastapi import FastAPI

app = FastAPI(title="Family Assistant API", docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/health")
def health() -> dict:
    """Liveness check for Caddy and deploy scripts. Touches no database."""
    return {"ok": True}
