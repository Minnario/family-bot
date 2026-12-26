"""
The app's family chat with Ostin: GET /chat, POST /chat,
POST /chat/actions/{id}/confirm|cancel.

Same agent as in Telegram (loop.agent_turn, loop.confirm_note,
loop.typed_notes): only the history table (app_chat_messages) and the
drawing differ. Replies are plain text; a calendar the agent shows comes
as {from, to, member_id} for the app's own calendar. Nothing is sent to
Telegram.

Rights: can_message_agent for everything here, reading too (403). The
chat mentions everyone's plans, so a child with can_see_all off has no
chat at all (docs/app-signup.md, A6). Confirm/cancel also need the right
to change tasks, as the bot buttons.

POST /chat is safe to repeat with the same client_id: answered -> the
saved reply; still running -> 409 in_progress; failed -> run again, with
what the failed turn already saved shown to the model as done.

One turn per family at a time (a second one waits); limits per member and
family in api/limits.py (429 rate_limited with retry_after).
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

import db
import permissions
from agent import loop, store, tools
from api import chatdb, limits
from api.auth import ApiError

log = logging.getLogger("api.chat")

TEXT_MAX = 4000
CLIENT_ID_MAX = 100
PAGE_DEFAULT, PAGE_MAX = 30, 100
# A message "running" longer than this: the process died mid-turn. Above
# the worst turn (review 23.12, finding 5: 600 s was below it): every
# round of the model (rounds + the nudge) at the full timeout, with
# every retry, plus 5 minutes.
RUNNING_STALE_S = ((loop.MAX_TOOL_ROUNDS + 2) * loop.API_TIMEOUT_S * (loop.API_RETRIES + 1)
                   + 300)
# message_log has no app chat: 0 is no Telegram chat id. family_id goes in parsed.
LOG_CHAT_ID = 0

# Replaced in tests with a fake model.
_client: Optional[Any] = None


def need_chat(member: Dict[str, Any]) -> None:
    if not (permissions.is_admin(member)
            or (member["can_message_agent"] and member["can_see_all"])):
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
        # [{kind: photo|pdf, name}]: the app draws the 📎 itself, text has none.
        out["attachments"] = m["attachments"]
    else:
        out["actions"] = [_action_out(a) for a in chatdb.actions(fid, list(m["action_ids"]))]
        out["calendars"] = m["calendars"]
        out["options"] = m["options"]
    return out


def history(member: Dict[str, Any], before: Optional[int], limit: Optional[int]) -> Dict[str, Any]:
    """GET /chat: newest page first; next_before pages further back."""
    need_chat(member)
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
    """POST /chat {text, client_id}. Runs in the chat thread pool (api/main.py)."""
    need_chat(member)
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
        if seen["attachments"]:
            # The files are not stored: a resend must bring them again.
            raise ApiError(400, "files_needed")
        claim, wait = chatdb.claim_retry(fid, member["id"], seen["id"], RUNNING_STALE_S)
        if claim == "in_progress":
            raise ApiError(409, "in_progress")
        if claim == "busy":
            raise ApiError(429, "rate_limited", retry_after=5)
        if claim == "limited":
            raise ApiError(429, "rate_limited", retry_after=wait)
        return _run(member, seen["id"])

    tz = ZoneInfo(store.family(fid)["timezone"])
    content = loop.stamp(member["name"], datetime.now(tz), text)
    try:
        msg_id, wait = chatdb.admit(fid, member["id"], text, content, client_id, RUNNING_STALE_S)
    except psycopg.errors.UniqueViolation:
        raise ApiError(409, "in_progress")      # the same client_id at the same moment
    if msg_id is None:
        # Over a limit (api/limits.py): the message is not saved.
        raise ApiError(429, "rate_limited", retry_after=wait)
    return _run(member, msg_id)


def send_files(member: Dict[str, Any], fields: Dict[str, str],
               raw_files: List[Any]) -> Dict[str, Any]:
    """
    POST /chat/files: text (may be empty), client_id, 1–3 files. The same
    rules as POST /chat; the files are checked here (api/files.py), used
    for this turn only and never stored. After a failure the app sends the
    files again with the same client_id.
    """
    from api import files as F
    need_chat(member)
    text, client_id = (fields.get("text") or "").strip(), fields.get("client_id")
    if len(text) > TEXT_MAX:
        raise ApiError(400, "bad_value", "text")
    if not isinstance(client_id, str) or not client_id.strip() or len(client_id) > CLIENT_ID_MAX:
        raise ApiError(400, "bad_value", "client_id")
    fid = member["family_id"]

    seen = chatdb.by_client(member["id"], client_id)
    if seen is not None and seen["status"] == "answered":
        return _answer(fid, seen["id"])
    checked = F.check(raw_files)
    if seen is not None:
        claim, wait = chatdb.claim_retry(fid, member["id"], seen["id"], RUNNING_STALE_S)
        if claim == "in_progress":
            raise ApiError(409, "in_progress")
        if claim == "busy":
            raise ApiError(429, "rate_limited", retry_after=5)
        if claim == "limited":
            raise ApiError(429, "rate_limited", retry_after=wait)
        return _run(member, seen["id"], checked)

    shown = [{"kind": f["kind"], "name": f["name"]} for f in checked]
    tz = ZoneInfo(store.family(fid)["timezone"])
    stamped = loop.stamp(member["name"], datetime.now(tz), text or "(no text)")
    # The model's history keeps a label of each file (not the file) and the
    # note that it is not shown again.
    content = (f"{stamped} {file_labels(shown)} {loop.attached_note(len(checked))}")
    try:
        msg_id, wait = chatdb.admit(fid, member["id"], text, content, client_id, RUNNING_STALE_S,
                                    attachments=shown, weight=limits.FILE_MESSAGE_WEIGHT)
    except psycopg.errors.UniqueViolation:
        raise ApiError(409, "in_progress")
    if msg_id is None:
        raise ApiError(429, "rate_limited", retry_after=wait)
    return _run(member, msg_id, checked)


def file_labels(shown: List[Dict[str, str]]) -> str:
    """For the model's history: «📎 photo», «📎 PDF: name.pdf»."""
    return " ".join("📎 photo" if f["kind"] == "photo" else f"📎 PDF: {f['name']}" for f in shown)


def _run(member: Dict[str, Any], msg_id: int,
         files: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """
    One turn, one per family at a time (review finding 2: a second one
    waits). Any error leaves the message failed, never "running" (finding 9).
    """
    fid = member["family_id"]
    try:
        with chatdb.family_turn(fid):
            row = chatdb.get(fid, msg_id)
            if row is None:                     # the person or the family deleted while we waited
                raise ApiError(403, "not_invited")
            if row["status"] == "answered":     # a stuck-looking twin finished while we waited
                return _answer(fid, msg_id)
            chatdb.touch(fid, msg_id)
            return _turn(member, msg_id, row["text"], row["content"], files)
    except ApiError:
        raise
    except Exception:
        log.exception("app chat: turn failed outside the agent")
        chatdb.set_status(fid, msg_id, "failed")
        raise ApiError(503, "agent_failed")


def _fail(member: Dict[str, Any], msg_id: int, text: str, exc: Exception, code: str,
          status: int = 503) -> ApiError:
    """
    Keep what the turn already saved (finding 5), log its cost (finding 15),
    mark the message failed. Returns the error to raise.
    """
    fid = member["family_id"]
    partial = getattr(exc, "partial", None)
    if chatdb.get(fid, msg_id) is None:
        # The person or the family was deleted during the turn: only its
        # cost is logged, nothing they wrote (docs/delete-now.md).
        gone = {"agent": True, "app": True, "error": "deleted"}
        if partial is not None:
            loop.log_turn(LOG_CHAT_ID, "", {"id": None, "name": None}, partial, [],
                          extra={**gone, "calls": []})
        else:
            db.log_message(LOG_CHAT_ID, "", gone, parse_ok=False, model=loop.MODEL)
        return ApiError(403, "not_invited")
    try:
        if partial is not None:
            chatdb.keep_done(fid, msg_id, partial.done)
            loop.log_turn(LOG_CHAT_ID, text, member, partial, [],
                          extra={"app": True, "family_id": fid, "error": code})
        else:
            db.log_message(LOG_CHAT_ID, text, {"agent": True, "app": True, "family_id": fid,
                                               "member_id": member["id"], "error": code}, parse_ok=False, model=loop.MODEL)
    finally:
        chatdb.set_status(fid, msg_id, "failed")
    return ApiError(status, code)


def _turn(member: Dict[str, Any], msg_id: int, text: str, content: str,
          files: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    fid = member["family_id"]
    try:
        ctx = tools.Ctx.build(fid, member["id"])
        ru = loop.is_ru(text)
        if files:
            # This turn the model sees the files themselves, before the text
            # (as in the bot); the "not shown again" note is for later turns.
            live = content.replace(loop.attached_note(len(files)), "").strip()
            blocks = loop.attachment_blocks([(f["media_type"], f["data"]) for f in files])
            turn = loop.agent_turn(ctx, member, blocks + [{"type": "text", "text": live}],
                                   loop.history_pairs(chatdb.history_rows(
                                       fid, loop.HISTORY_MESSAGES, member)), ru, _client)
            return _save(member, msg_id, text, turn, ru)

        # «да» / «нет» right after a proposal to THIS person: the same as ✅ / ✖,
        # decided by the code, no model. The chat is shared: Sasha's «да»
        # must not confirm a proposal made to Vova (owner, 23.12).
        answer = loop.typed_answer(text)
        if answer is not None:
            pending = _open_proposals(fid, member["id"])
            if pending:
                record = loop.typed_record(ctx, pending, answer)
                note = loop.typed_notes(ctx, pending, answer, ru)
                chatdb.insert_reply(fid, msg_id, note, note + record, [], [], [])
                return _answer(fid, msg_id)

        history = loop.history_pairs(chatdb.history_rows(fid, loop.HISTORY_MESSAGES, member))
        turn = loop.agent_turn(ctx, member, content, history, ru, _client)
        return _save(member, msg_id, text, turn, ru)
    except ApiError:
        raise                                   # already handled (_save -> _fail)
    except anthropic.APITimeoutError as exc:
        log.error("app chat: model timeout: %s", exc)
        raise _fail(member, msg_id, text, exc, "agent_timeout")
    except anthropic.BadRequestError as exc:
        if files:
            # The model could not read a file that looked right by its first bytes.
            log.error("app chat: a file was refused by the model: %s", exc)
            raise _fail(member, msg_id, text, exc, "bad_file", status=400)
        log.error("app chat: model refused the request: %s", exc)
        raise _fail(member, msg_id, text, exc, "agent_unavailable")
    except anthropic.APIError as exc:
        log.error("app chat: model unavailable: %s", exc)
        raise _fail(member, msg_id, text, exc, "agent_unavailable")
    except Exception as exc:
        log.exception("app chat: agent failed")
        raise _fail(member, msg_id, text, exc, "agent_failed")


def _save(member: Dict[str, Any], msg_id: int, text: str, turn: Any, ru: bool) -> Dict[str, Any]:
    """Ostin's reply into the chat, the turn into the journal."""
    fid = member["family_id"]
    try:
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
    except Exception as exc:
        log.exception("app chat: saving the reply failed")
        exc.partial = turn.res  # type: ignore[attr-defined]
        raise _fail(member, msg_id, text, exc, "agent_failed")


def _open_proposals(fid: int, member_id: int) -> List[Dict[str, Any]]:
    """Open proposals of Ostin's latest reply to this person, if that reply had any."""
    last = chatdb.last_reply_to_member(fid, member_id)
    if last is None:
        return []
    acts = chatdb.actions(fid, list(last["action_ids"]))
    return [{"id": a["id"]} for a in acts if not a["resolution"] and not a["past"]]


def press(member: Dict[str, Any], action_id: int, yes: bool) -> Dict[str, Any]:
    """POST /chat/actions/{id}/confirm|cancel. A repeated tap returns the state, no error."""
    need_chat(member)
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
    with chatdb.family_turn(fid):     # not in the middle of a chat turn (finding 2)
        note, ok, answered = loop.confirm_note(ctx, action_id, yes, ru)
    if answered:
        # For the agent's history (hidden in the chat): otherwise on «what
        # about the plan?» it would not know the plan was accepted.
        tz = ZoneInfo(store.family(fid)["timezone"])
        pressed = loop.stamp(member["name"], datetime.now(tz),
                             f"(pressed {'Yes' if yes else 'No'} on the confirmation)")
        uid = chatdb.insert_user(fid, member["id"], pressed, pressed, None,
                                 status="running", hidden=True)
        chatdb.insert_reply(fid, uid, note, note + loop.confirm_record(act["summary"], yes, ok),
                            [], [], [], hidden=True)
    return {"action": _action_out(chatdb.actions(fid, [action_id])[0]), "note": note}
