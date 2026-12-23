"""
SQL of the app chat (app_chat_messages, migration 018). Knows nothing
about HTTP or the model: api/chat.py decides, this module reads and writes.

Every query is filtered by family_id: one family never sees another's chat.
"""

import json
from typing import Any, Dict, List, Optional

from db import connect

Row = Dict[str, Any]

_COLS = """
    c.id, c.family_id, c.member_id, c.role, c.text, c.content, c.client_id, c.status,
    c.reply_to, c.hidden, c.action_ids, c.calendars, c.options, c.created_at,
    c.updated_at, m.name AS member_name
"""


def by_client(member_id: int, client_id: str) -> Optional[Row]:
    with connect() as c:
        return c.execute(f"""
            SELECT {_COLS} FROM app_chat_messages c LEFT JOIN members m ON m.id = c.member_id
             WHERE c.member_id = %s AND c.client_id = %s
        """, (member_id, client_id)).fetchone()


def get(fid: int, mid: int) -> Optional[Row]:
    with connect() as c:
        return c.execute(f"""
            SELECT {_COLS} FROM app_chat_messages c LEFT JOIN members m ON m.id = c.member_id
             WHERE c.family_id = %s AND c.id = %s
        """, (fid, mid)).fetchone()


def insert_user(fid: int, member_id: int, text: str, content: str,
                client_id: Optional[str], status: str = "running",
                hidden: bool = False) -> int:
    """Raises UniqueViolation if this member already sent this client_id."""
    with connect() as c:
        return c.execute("""
            INSERT INTO app_chat_messages
                (family_id, member_id, role, text, content, client_id, status, hidden)
            VALUES (%s, %s, 'user', %s, %s, %s, %s, %s) RETURNING id
        """, (fid, member_id, text, content, client_id, status, hidden)).fetchone()["id"]


def set_status(fid: int, msg_id: int, status: str) -> None:
    with connect() as c:
        c.execute("""
            UPDATE app_chat_messages SET status = %s, updated_at = NOW()
             WHERE family_id = %s AND id = %s
        """, (status, fid, msg_id))


def claim_retry(fid: int, msg_id: int, stale_s: int) -> bool:
    """
    failed -> running, or a running one stuck longer than stale_s (the
    process died mid-turn). One request wins: a second retry at the same
    moment gets False and answers in_progress.
    """
    with connect() as c:
        return c.execute("""
            UPDATE app_chat_messages SET status = 'running', updated_at = NOW()
             WHERE family_id = %s AND id = %s
               AND (status = 'failed'
                    OR (status = 'running' AND updated_at < NOW() - %s * INTERVAL '1 second'))
            RETURNING id
        """, (fid, msg_id, stale_s)).fetchone() is not None


def insert_reply(fid: int, reply_to: int, text: str, content: str,
                 action_ids: List[int], calendars: List[Dict[str, Any]],
                 options: List[str], hidden: bool = False) -> int:
    """Ostin's reply, and the person's message becomes answered: one transaction."""
    with connect() as c:
        rid = c.execute("""
            INSERT INTO app_chat_messages
                (family_id, member_id, role, text, content, reply_to, hidden,
                 action_ids, calendars, options)
            VALUES (%s, NULL, 'assistant', %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb)
            RETURNING id
        """, (fid, text, content, reply_to, hidden, action_ids,
              json.dumps(calendars), json.dumps(options, ensure_ascii=False))).fetchone()["id"]
        c.execute("""
            UPDATE app_chat_messages SET status = 'answered', updated_at = NOW()
             WHERE family_id = %s AND id = %s
        """, (fid, reply_to))
        return rid


def reply_to(fid: int, msg_id: int) -> Optional[Row]:
    with connect() as c:
        return c.execute(f"""
            SELECT {_COLS} FROM app_chat_messages c LEFT JOIN members m ON m.id = c.member_id
             WHERE c.family_id = %s AND c.reply_to = %s AND c.role = 'assistant'
             ORDER BY c.id LIMIT 1
        """, (fid, msg_id)).fetchone()


def history_rows(fid: int, limit: int) -> List[Row]:
    """
    The model's history: answered turns of the family, old to new.
    Unanswered or failed messages are left out: without a reply they
    confuse the model (as in loop._history).
    """
    with connect() as c:
        rows = c.execute("""
            SELECT role, content FROM app_chat_messages
             WHERE family_id = %s AND (role = 'assistant' OR status = 'answered')
             ORDER BY id DESC LIMIT %s
        """, (fid, limit)).fetchall()
    return rows[::-1]


def page(fid: int, before: Optional[int], limit: int) -> List[Row]:
    """Visible messages, newest first, older than `before`."""
    with connect() as c:
        return c.execute(f"""
            SELECT {_COLS} FROM app_chat_messages c LEFT JOIN members m ON m.id = c.member_id
             WHERE c.family_id = %s AND NOT c.hidden
               AND (%s::bigint IS NULL OR c.id < %s)
             ORDER BY c.id DESC LIMIT %s
        """, (fid, before, before, limit)).fetchall()


def last_reply_to_member(fid: int, member_id: int) -> Optional[Row]:
    """Ostin's latest reply to this person: a typed «да» answers only its proposals."""
    with connect() as c:
        return c.execute(f"""
            SELECT {_COLS} FROM app_chat_messages c
              JOIN app_chat_messages u ON u.id = c.reply_to
              LEFT JOIN members m ON m.id = c.member_id
             WHERE c.family_id = %s AND c.role = 'assistant' AND u.member_id = %s
             ORDER BY c.id DESC LIMIT 1
        """, (fid, member_id)).fetchone()


def actions(fid: int, ids: List[int]) -> List[Row]:
    """pending_actions of the family with their state, in the given order."""
    if not ids:
        return []
    with connect() as c:
        rows = c.execute("""
            SELECT id, summary, resolution, resolved_at, expires_at < NOW() AS past
              FROM pending_actions WHERE family_id = %s AND id = ANY(%s)
        """, (fid, list(ids))).fetchall()
    by_id = {r["id"]: r for r in rows}
    return [by_id[i] for i in ids if i in by_id]
