"""
HTTP API for the Family Assistant app.

Runs as its own systemd service (familybot-api) on 127.0.0.1:8080 behind
Caddy, which terminates HTTPS for api.ostinai.com. Kept separate from the
Telegram bot (familybot) so restarting one never takes down the other.

Sign-in: Firebase ID token, see api/auth.py.

Run locally:
    cd app && python3 -m uvicorn api.main:app --host 127.0.0.1 --port 8080
"""

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any, Callable, Dict, Optional

from fastapi import Body, Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from api import chat, closing, devices, files, invitations, items, limits, people, signup, today
from api.auth import (ApiError, any_account, current_member, member_and_uid, member_any_state,
                      uid_any_state, verified_account)

app = FastAPI(title="Family Assistant API", docs_url=None, redoc_url=None, openapi_url=None)


# The join page (web/join, join.ostinai.com) calls these two from the
# browser. CORS only for that origin and only these routes: every other
# route answers no browser of another site (night 24.12, step 3).
JOIN_ORIGIN = os.environ.get("JOIN_ORIGIN", "https://join.ostinai.com")
JOIN_ROUTES = ("/invitations/preview", "/invitations/accept")


class JoinCors:
    """
    Plain ASGI, not @app.middleware: that one wraps every request, the
    streamed /chat/files upload included. Here other requests pass through
    untouched.
    """

    def __init__(self, app):        # Starlette passes it as app=
        self.inner = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] not in JOIN_ROUTES:
            return await self.inner(scope, receive, send)
        origin = dict(scope["headers"]).get(b"origin", b"").decode("latin-1")
        if origin != JOIN_ORIGIN:
            async def send_vary(message):
                # The answer depends on Origin: no cache may reuse it for the page.
                if message["type"] == "http.response.start":
                    message = dict(message)
                    message["headers"] = list(message.get("headers", [])) + [(b"vary", b"Origin")]
                await send(message)
            return await self.inner(scope, receive, send_vary)
        allow = [(b"access-control-allow-origin", JOIN_ORIGIN.encode()), (b"vary", b"Origin")]
        if scope["method"] == "OPTIONS":
            # Preflight: POST with a JSON body and the Firebase token.
            await send({"type": "http.response.start", "status": 204, "headers": allow + [
                (b"access-control-allow-methods", b"POST"),
                (b"access-control-allow-headers", b"authorization, content-type"),
                (b"access-control-max-age", b"600")]})
            await send({"type": "http.response.body", "body": b""})
            return

        async def send_with_cors(message):
            if message["type"] == "http.response.start":
                message = dict(message)
                old = list(message.get("headers", []))
                vary = [v for k, v in old if k.lower() == b"vary"]
                message["headers"] = [h for h in old if h[0].lower() not in (
                    b"access-control-allow-origin", b"vary")] + [
                    (b"access-control-allow-origin", JOIN_ORIGIN.encode()),
                    # Origin added to what an inner layer may have set, not replacing it.
                    (b"vary", b", ".join(vary + [b"Origin"]))]
            await send(message)

        await self.inner(scope, receive, send_with_cors)


app.add_middleware(JoinCors)


@app.exception_handler(ApiError)
def api_error(_: Request, exc: ApiError) -> JSONResponse:
    body: Dict[str, Any] = {"error": exc.code}
    if exc.field:
        body["field"] = exc.field
    headers = None
    if exc.retry_after is not None:
        body["retry_after"] = exc.retry_after
        headers = {"Retry-After": str(exc.retry_after)}
    return JSONResponse(body, status_code=exc.status, headers=headers)


@app.exception_handler(RequestValidationError)
def bad_request(_: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's own 422 in our format (review 23.12, finding 12)."""
    errors = exc.errors()
    loc = [str(x) for x in (errors[0].get("loc") or []) if x not in ("body", "query", "path")] \
        if errors else []
    body: Dict[str, Any] = {"error": "bad_request"}
    if loc:
        body["field"] = loc[0]
    return JSONResponse(body, status_code=422)


@app.exception_handler(StarletteHTTPException)
def http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Unknown path, wrong method: {"error"} too, not {"detail"}."""
    code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
    return JSONResponse({"error": code}, status_code=exc.status_code)


# Chat turns wait for the model for up to minutes: their own pool, so
# /today and /me never wait behind them (review 23.12, finding 2).
CHAT_POOL = ThreadPoolExecutor(max_workers=limits.CHAT_THREADS, thread_name_prefix="chat")


async def _in_chat_pool(fn: Callable[..., Any], *args: Any) -> Any:
    return await asyncio.get_running_loop().run_in_executor(CHAT_POOL, partial(fn, *args))


@app.get("/health")
def health() -> dict:
    """Liveness check for Caddy and deploy scripts. Touches no database."""
    return {"ok": True}


@app.get("/account")
def account(claims: Dict[str, Any] = Depends(verified_account)) -> dict:
    """Any verified account: member, invited or no family yet. See api/signup.py."""
    return signup.account(claims)


@app.post("/family")
def create_family(body: Dict[str, Any] = Body(...),
                  claims: Dict[str, Any] = Depends(verified_account)) -> dict:
    """{name, my_name, relation?, timezone}: a new family with me as its owner; answers as /me."""
    return signup.create_family(claims, body, people.me_view)


@app.get("/me")
def me(member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Who I am and my family. Only my own family: the id comes from the token."""
    return people.me_view(member)


@app.patch("/me")
def patch_me(body: Dict[str, Any] = Body(...),
             member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Change my own name. See api/people.py."""
    return people.patch_me(member, body)


@app.get("/settings")
def get_settings(member: Dict[str, Any] = Depends(current_member)) -> dict:
    """My app settings (defaults until changed)."""
    return people.get_settings(member)


@app.patch("/settings")
def patch_settings(body: Dict[str, Any] = Body(...),
                   member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Change only the sent settings."""
    return people.patch_settings(member, body)


@app.delete("/account")
def delete_account(member: Dict[str, Any] = Depends(member_any_state)) -> dict:
    """The sign-in, the email and the phones go; the person stays. The owner of an open family: 409."""
    return closing.delete_account(member)


@app.post("/family/owner")
def hand_over(body: Dict[str, Any] = Body(...),
              member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Owner: {member_id} of a joined adult admin becomes the owner; answers as /me."""
    return closing.hand_over(member, body, people.me_view)


@app.delete("/family")
def close_family(body: Dict[str, Any] = Body(...),
                 member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Owner: {confirm: "<family name>"} closes the family; deleted for real after 30 days."""
    return closing.close(member, body)


@app.post("/family/restore")
def restore_family(member: Dict[str, Any] = Depends(member_any_state)) -> dict:
    """Owner of a closed family, within 30 days: open again; answers as /me."""
    return closing.restore(member, people.me_view)


@app.post("/devices")
def device_add(body: Dict[str, Any] = Body(...), who=Depends(member_and_uid)) -> dict:
    """{token, platform, language}: this phone gets push for this account (see api/devices.py)."""
    return devices.register(who[1], body)


@app.delete("/devices")
def device_remove(body: Dict[str, Any] = Body(...), who=Depends(uid_any_state)) -> dict:
    """{token}: no more push to this phone for this account (a closed family too)."""
    return devices.unregister(who[1], body)


@app.get("/family")
def family_view(member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Members with their rights; emails for the owner only."""
    return people.family_view(member)


@app.patch("/family")
def patch_family(body: Dict[str, Any] = Body(...),
                 member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Admins: {name}, the family's new name; answers as GET /family."""
    return people.patch_family(member, body)


@app.post("/family/members")
def add_member(body: Dict[str, Any] = Body(...),
               member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Admins: a new member {name, kind, relation?, email?, rights…}."""
    return people.add_member(member, body)


@app.patch("/family/members/{member_id}")
def patch_member(member_id: int, body: Dict[str, Any] = Body(...),
                 member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Admins: a member's name, email, relation, kind, admin status, rights."""
    return people.patch_member(member, member_id, body)


def _family_today(member: Dict[str, Any]):
    from agent import store
    return today.family_now(store.family(member["family_id"])).date()


@app.get("/family/members/{member_id}/removal")
def removal_preview(member_id: int, member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Admins: what removing this member would cancel (for the app's question)."""
    return people.removal_preview(member, member_id, _family_today(member))


@app.delete("/family/members/{member_id}")
def remove_member(member_id: int, member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Admins: remove a member (not the owner, not oneself); restorable for 30 days."""
    return people.remove_member(member, member_id, _family_today(member))


@app.post("/family/members/{member_id}/restore")
def restore_member(member_id: int, member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Admins: bring a removed member back with what was cancelled; not the sign-in."""
    return people.restore_member(member, member_id)


@app.post("/family/members/{member_id}/invitation")
def invite(member_id: int, body: Dict[str, Any] = Body(...),
           member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Admins: send an invitation letter {email} to an adult member; a repeat replaces it."""
    return invitations.invite(member, member_id, body, people._out)


@app.delete("/family/members/{member_id}/invitation")
def cancel_invitation(member_id: int, member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Admins: cancel the member's invitation."""
    return invitations.cancel(member, member_id, people._out)


def _client_ip(request: Request) -> str:
    """
    The caller's address. Behind Caddy the peer is 127.0.0.1 and Caddy
    puts the real one last in X-Forwarded-For (it does not trust what the
    client sent). Directly (tests, local runs): the peer itself.
    """
    peer = request.client.host if request.client else ""
    if peer in ("127.0.0.1", "::1"):
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd.strip():
            return fwd.split(",")[-1].strip()
    return peer


@app.post("/invitations/preview")
def invitation_preview(request: Request, body: Dict[str, Any] = Body(...)) -> dict:
    """No sign-in: {token} -> what the invitation is; any bad token is 404 bad_invitation."""
    return invitations.preview(body, _client_ip(request))


@app.post("/invitations/accept")
def invitation_accept(body: Dict[str, Any] = Body(...),
                      claims: Dict[str, Any] = Depends(any_account)) -> dict:
    """{token} or {} (invited by a verified address): join the invited member; answers as /me."""
    return invitations.accept(claims, body, people.me_view)


@app.get("/today")
def today_view(member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Today for the Home tab, in the family's timezone. See api/today.py."""
    return today.build(member)


@app.get("/calendar")
def calendar_view(date_from: Optional[str] = Query(None, alias="from"),
                  date_to: Optional[str] = Query(None, alias="to"),
                  member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Days from..to in /today's format. See api/today.py."""
    return today.calendar(member, date_from, date_to)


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
    return items.tasks_tab(member)


@app.get("/chat")
def chat_history(before: Optional[int] = None, limit: Optional[int] = None,
                 member: Dict[str, Any] = Depends(current_member)) -> dict:
    """The family chat with Ostin, newest page first. See api/chat.py."""
    return chat.history(member, before, limit)


@app.post("/chat")
async def chat_send(body: Dict[str, Any] = Body(...),
                    member: Dict[str, Any] = Depends(current_member)) -> dict:
    """Send {text, client_id}; runs the agent and returns its reply."""
    return await _in_chat_pool(chat.send, member, body)


@app.post("/chat/files")
async def chat_files(request: Request,
                     member: Dict[str, Any] = Depends(current_member)) -> dict:
    """
    A message with 1–3 photos or PDFs (multipart: text, client_id, files).
    Sign-in and the right to write to Ostin are checked first: this
    endpoint takes the Request itself, so FastAPI reads no body before the
    dependency. Then the body is read up to files.MAX_BODY_BYTES and no
    further (Caddy has the same limit). The files stay in memory only.
    """
    chat.need_chat(member)
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > files.MAX_BODY_BYTES:
        raise ApiError(413, "too_big")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > files.MAX_BODY_BYTES:
            raise ApiError(413, "too_big")
    # Up to 13 MB to parse: not on the event loop, or /today and /me of
    # every family wait for it (review 24.12, finding 8).
    ctype = request.headers.get("content-type", "")
    fields, raw = await asyncio.to_thread(lambda: files.parse_form(ctype, bytes(body)))
    del body
    return await _in_chat_pool(chat.send_files, member, fields, raw)


@app.post("/chat/actions/{action_id}/confirm")
async def chat_confirm(action_id: int, member: Dict[str, Any] = Depends(current_member)) -> dict:
    return await _in_chat_pool(chat.press, member, action_id, True)


@app.post("/chat/actions/{action_id}/cancel")
async def chat_cancel(action_id: int, member: Dict[str, Any] = Depends(current_member)) -> dict:
    return await _in_chat_pool(chat.press, member, action_id, False)
