"""
HTTP API for the Family Assistant app.

Runs as its own systemd service (familybot-api) on 127.0.0.1:8080 behind
Caddy, which terminates HTTPS for api.ostinai.com. Kept separate from the
Telegram bot (familybot) so restarting one never takes down the other.

Sign-in: Firebase ID token, see api/auth.py.

Run locally:
    cd app && python3 -m uvicorn api.main:app --host 127.0.0.1 --port 8080
"""

from typing import Any, Dict, Optional

from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import JSONResponse

from api import accounts, items, today
from api.auth import ApiError, current_member

app = FastAPI(title="Family Assistant API", docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(ApiError)
def api_error(_: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse({"error": exc.code}, status_code=exc.status)


@app.get("/health")
def health() -> dict:
    """Liveness check for Caddy and deploy scripts. Touches no database."""
    return {"ok": True}


@app.get("/me")
def me(member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Who I am and my family. Only my own family: the id comes from the token."""
    fam = accounts.family(member["family_id"])
    return {
        "member": {"id": member["id"], "name": member["name"], "role": member["role"],
                   "is_owner": member["is_owner"], "email": member["email"]},
        "family": {"id": fam["id"], "name": fam["name"], "timezone": fam["timezone"]},
        "members": [{"id": m["id"], "name": m["name"], "role": m["role"], "age": m["age"]}
                    for m in accounts.members(member["family_id"])],
    }


@app.get("/today")
def today_view(member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Today for the Home tab, in the family's timezone. See api/today.py."""
    return today.build(member["family_id"])


@app.get("/calendar")
def calendar_view(date_from: Optional[str] = Query(None, alias="from"),
                  date_to: Optional[str] = Query(None, alias="to"),
                  member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Days from..to in /today's format. See api/today.py."""
    return today.calendar(member["family_id"], date_from, date_to)


@app.post("/items/{kind}/{item_id}/done")
def mark_done(kind: str, item_id: int, date: Optional[str] = None,
              member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Tick a task, or a habit for today (or date). See api/items.py."""
    return items.set_done(member, kind, item_id, True, date)


@app.delete("/items/{kind}/{item_id}/done")
def unmark_done(kind: str, item_id: int, date: Optional[str] = None,
                member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Undo the tick."""
    return items.set_done(member, kind, item_id, False, date)


@app.post("/items/{kind}/{item_id}/urgent")
def mark_urgent(kind: str, item_id: int, member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Mark a task urgent: first in the Tasks tab."""
    return items.set_urgent(member, kind, item_id, True)


@app.delete("/items/{kind}/{item_id}/urgent")
def unmark_urgent(kind: str, item_id: int, member: Dict[str, Any] = Depends(current_member)) -> dict:
    return items.set_urgent(member, kind, item_id, False)


@app.get("/tasks")
def tasks_tab(member: Dict[str, Any] = Depends(current_member)) -> dict:
    """The Tasks tab: todo and done_today. See api/items.py."""
    return items.tasks_tab(member["family_id"])

