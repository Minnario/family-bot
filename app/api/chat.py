"""
The app's family chat with Ostin: GET /chat, POST /chat,
POST /chat/actions/{id}/confirm|cancel.

Same agent as in Telegram (loop.agent_turn, loop.confirm_note,
loop.typed_notes): only the history table (app_chat_messages) and the
drawing differ. Replies are plain text; a calendar the agent shows comes
as {from, to, member_id} for the app's own calendar. Nothing is sent to
Telegram.

Rights: can_message_agent for everything here (403). Confirm/cancel also
need the right to change tasks, as the bot buttons.

POST /chat is safe to repeat with the same client_id: answered -> the
saved reply; still running -> 409 in_progress; failed -> run again.
Model down or too slow: the person's message stays (failed), 503
agent_unavailable / agent_timeout; the app resends with the same client_id.

Python 3.9: no "X | Y" annotations.
"""

import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import anthropic
import psycopg

from agent import loop, store, tools
from api import chatdb
from api.auth import ApiError

log = logging.getLogger("api.chat")

TEXT_MAX = 4000
CLIENT_ID_MAX = 100
PAGE_DEFAULT, PAGE_MAX = 30, 100
# A message "running" longer than this: the process died mid-turn. The
# agent's own limits (90 s a request, retries, 8 rounds) stay well below.
RUNNING_STALE_S = 600
# message_log has no app chat: 0 is no Telegram chat id. family_id goes in parsed.
LOG_CHAT_ID = 0

# Replaced in tests with a fake model.
_client: Optional[Any] = None


def _need_chat(member: Dict[str, Any]) -> None:
    if not member["can_message_agent"]:
        raise ApiError(403, "forbidden")


def _action_out(a: Dict[str, Any]) -> Dict[str, Any]:
    if a["resolution"]:
        state = a["resolution"]                    # confirmed / declined / expired
    else:
        state = "expired" if a["past"] else "pending"
    return {"id": a["id"], "summary": a["summary"], "state": state}


def _msg_out(fid: int, m: Dict[str, Any]) -> Dict[str, Any]:
    author = ({"type": "ostin"} if m["role"] == "assistant"
              else {"type": "member", "id": m["member_id"], "name": m["member_name"]})
    out = {"id": m["id"], "author": author, "text": m["text"],
           "created_at": m["created_at"].isoformat()}
    if m["role"] == "user":
        out["status"] = m["status"]
        out["client_id"] = m["client_id"]
    else:
        out["actions"] = [_action_out(a) for a in chatdb.actions(fid, list(m["action_ids"]))]
        out["calendars"] = m["calendars"]
        out["options"] = m["options"]
    return out


def history(member: Dict[str, Any], before: Optional[int], limit: Optional[int]) -> Dict[str, Any]:
    """GET /chat: newest page first; next_before pages further back."""
    _need_chat(member)
    limit = PAGE_DEFAULT if limit is None else limit
    if not 1 <= limit <= PAGE_MAX:
        raise ApiError(400, "bad_value", "limit")
    fid = member["family_id"]
    rows = chatdb.page(fid, before, limit)
    return {"messages": [_msg_out(fid, m) for m in rows],
            "next_before": rows[-1]["id"] if len(rows) == limit else None}


def _answer(fid: int, user_id: int) -> Dict[str, Any]:
    return {"message": _msg_out(fid, chatdb.get(fid, user_id)),
            "reply": _msg_out(fid, chatdb.reply_to(fid, user_id))}


def send(member: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """POST /chat {text, client_id}."""
    _need_chat(member)
    if not isinstance(body, dict):
        raise ApiError(400, "bad_body")
    text, client_id = body.get("text"), body.get("client_id")
    if not isinstance(text, str) or not text.strip() or len(text) > TEXT_MAX:
        raise ApiError(400, "bad_value", "text")
    if not isinstance(client_id, str) or not client_id.strip() or len(client_id) > CLIENT_ID_MAX:
        raise ApiError(400, "bad_value", "client_id")
    fid = member["family_id"]
    text = text.strip()

    seen = chatdb.by_client(member["id"], client_id)
    if seen is not None:
        if seen["status"] == "answered":
            return _answer(fid, seen["id"])
        if not chatdb.claim_retry(fid, seen["id"], RUNNING_STALE_S):
            raise ApiError(409, "in_progress")
        return _run(member, seen["id"], seen["text"], seen["content"])

    tz = ZoneInfo(store.family(fid)["timezone"])
    content = loop.stamp(member["name"], datetime.now(tz), text)
    try:
        msg_id = chatdb.insert_user(fid, member["id"], text, content, client_id)
    except psycopg.errors.UniqueViolation:
        raise ApiError(409, "in_progress")      # the same client_id at the same moment
    return _run(member, msg_id, text, content)


def _run(member: Dict[str, Any], msg_id: int, text: str, content: str) -> Dict[str, Any]:
    fid = member["family_id"]
    ctx = tools.Ctx.build(fid, member["id"])
    ru = loop.is_ru(text)

    # «да» / «нет» right after a proposal to THIS person: the same as ✅ / ✖,
    # decided by the code, no model. The chat is shared: Sasha's «да»
    # must not confirm a proposal made to Vova (owner, 23.12).
    answer = loop.typed_answer(text)
    if answer is not None:
        pending = _open_proposals(fid, member["id"])
        if pending:
            note = loop.typed_notes(ctx, pending, answer, ru)
            chatdb.insert_reply(fid, msg_id, note, note, [], [], [])
            return _answer(fid, msg_id)

    history = loop.history_pairs(chatdb.history_rows(fid, loop.HISTORY_MESSAGES))
    try:
        turn = loop.agent_turn(ctx, member, content, history, ru, _client)
    except anthropic.APITimeoutError as exc:
        log.error("app chat: model timeout: %s", exc)
        chatdb.set_status(fid, msg_id, "failed")
        raise ApiError(503, "agent_timeout")
    except anthropic.APIError as exc:
        log.error("app chat: model unavailable: %s", exc)
        chatdb.set_status(fid, msg_id, "failed")
        raise ApiError(503, "agent_unavailable")
    except Exception:
        log.exception("app chat: agent failed")
        chatdb.set_status(fid, msg_id, "failed")
        raise ApiError(503, "agent_failed")

    res = turn.res
    reply = turn.reply
    if res.proposals:
        # The shift list the bot draws under the reply, as plain text.
        shifts = re.sub(r"<[^>]+>", "", loop.shifts_text(res.proposals, ru))
        reply = f"{reply}\n\n{shifts}" if reply else shifts
    calendars = [{"from": c["from"], "to": c["to"], "member_id": c.get("member_id")}
                 for c in res.calendars]
    chatdb.insert_reply(fid, msg_id, reply, turn.saved_reply,
                        [aid for aid, _ in res.actions], calendars,
                        [] if res.actions else turn.options)
    loop.log_turn(LOG_CHAT_ID, text, member, res, [], extra={"app": True, "family_id": fid})
    return _answer(fid, msg_id)


def _open_proposals(fid: int, member_id: int) -> List[Dict[str, Any]]:
    """Open proposals of Ostin's latest reply to this person, if that reply had any."""
    last = chatdb.last_reply_to_member(fid, member_id)
    if last is None:
        return []
    acts = chatdb.actions(fid, list(last["action_ids"]))
    return [{"id": a["id"]} for a in acts if not a["resolution"] and not a["past"]]


def press(member: Dict[str, Any], action_id: int, yes: bool) -> Dict[str, Any]:
    """POST /chat/actions/{id}/confirm|cancel. A repeated tap returns the state, no error."""
    _need_chat(member)
    fid = member["family_id"]
    found = chatdb.actions(fid, [action_id])
    if not found:
        raise ApiError(404, "not_found")
    ctx = tools.Ctx.build(fid, member["id"])
    if not ctx.can_edit():
        raise ApiError(403, "forbidden")
    act = found[0]
    if act["resolution"]:
        return {"action": _action_out(act), "note": None}

    ru = loop.is_ru(act["summary"])
    note, _, answered = loop.confirm_note(ctx, action_id, yes, ru)
    if answered:
        # For the agent's history (hidden in the chat): otherwise on «what
        # about the plan?» it would not know the plan was accepted.
        tz = ZoneInfo(store.family(fid)["timezone"])
        pressed = loop.stamp(member["name"], datetime.now(tz),
                             f"(pressed {'Yes' if yes else 'No'} on the confirmation)")
        uid = chatdb.insert_user(fid, member["id"], pressed, pressed, None,
                                 status="running", hidden=True)
        chatdb.insert_reply(fid, uid, note, note, [], [], [], hidden=True)
    return {"action": _action_out(chatdb.actions(fid, [action_id])[0]), "note": note}
