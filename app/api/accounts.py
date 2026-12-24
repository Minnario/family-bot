"""
SQL for app accounts: who is behind a Firebase user.

The only place the API reads members and app_accounts. Knows nothing
about HTTP or tokens: auth.py decides who may enter, this module only
looks rows up and records the link.
"""

import json
from datetime import date
from typing import Any, Dict, List, Optional

from db import connect

Row = Dict[str, Any]


def member_by_uid(uid: str) -> Optional[Row]:
    """Member already linked to this Firebase user, if any."""
    with connect() as c:
        return c.execute("""
            SELECT m.* FROM app_accounts a JOIN members m ON m.id = a.member_id
             WHERE a.firebase_uid = %s AND m.removed_at IS NULL
        """, (uid,)).fetchone()


def member_by_email(email: str) -> Optional[Row]:
    """Invited member with this address. Case ignored, as in the unique index."""
    with connect() as c:
        return c.execute("SELECT * FROM members WHERE lower(email) = lower(%s) "
                         "AND removed_at IS NULL", (email,)).fetchone()


def touch(uid: str) -> bool:
    """A known account is seen again. False if its link is gone (unlinked meanwhile)."""
    with connect() as c:
        return c.execute("UPDATE app_accounts SET last_seen_at = NOW() WHERE firebase_uid = %s "
                         "RETURNING id", (uid,)).fetchone() is not None


def link_by_email(uid: str, email: str, member_id: int) -> bool:
    """
    First sign-in: link the Firebase user to the member, only if the member
    still has this email in the same statement (the owner may have just
    changed it). ON CONFLICT: two first requests at once must not fail.
    """
    with connect() as c:
        return c.execute("""
            INSERT INTO app_accounts (firebase_uid, email, member_id)
            SELECT %(uid)s, %(email)s, id FROM members
             WHERE id = %(mid)s AND lower(email) = lower(%(email)s)
            ON CONFLICT (firebase_uid) DO UPDATE SET last_seen_at = NOW()
            RETURNING id
        """, {"uid": uid, "email": email, "mid": member_id}).fetchone() is not None


def family(fid: int) -> Optional[Row]:
    with connect() as c:
        return c.execute("SELECT * FROM families WHERE id = %s", (fid,)).fetchone()


def members(fid: int) -> List[Row]:
    """The family's members; removed ones are hidden (removed_members)."""
    with connect() as c:
        return c.execute("SELECT * FROM members WHERE family_id = %s AND removed_at IS NULL "
                         "ORDER BY sort_order, id", (fid,)).fetchall()


def removed_members(fid: int) -> List[Row]:
    """Removed members an admin may still restore (RESTORE_DAYS)."""
    with connect() as c:
        return c.execute(f"""
            SELECT m.*, m.removed_at + INTERVAL '{RESTORE_DAYS} days' AS restore_until
              FROM members m
             WHERE m.family_id = %s AND m.removed_at > NOW() - INTERVAL '{RESTORE_DAYS} days'
             ORDER BY m.removed_at DESC
        """, (fid,)).fetchall()


# ------------------------------------------------------------------
# App settings (migration 017)
# ------------------------------------------------------------------

SETTINGS_COLS = ("language", "theme", "week_start", "time_format", "notifications_on",
                 "reminder_leads", "morning_summary_on", "morning_summary_time")


def settings(member_id: int) -> Row:
    """
    The member's settings. Without a saved row: the column defaults, read
    by inserting a row and rolling it back, so the defaults live only in
    migration 017 and nothing is written by a GET.
    """
    with connect() as c:
        row = c.execute("SELECT * FROM app_settings WHERE member_id = %s",
                        (member_id,)).fetchone()
        if row is None:
            row = c.execute("INSERT INTO app_settings (member_id) VALUES (%s) RETURNING *",
                            (member_id,)).fetchone()
            c.rollback()
        return row


def save_settings(member_id: int, fields: Dict[str, Any]) -> Row:
    """Upsert only the given fields; the rest keep their value or default."""
    cols = [k for k in fields if k in SETTINGS_COLS]
    names = ", ".join(cols)
    marks = ", ".join(f"%({k})s" + ("::SMALLINT[]" if k == "reminder_leads" else "")
                      for k in cols)
    sets = ", ".join(f"{k} = EXCLUDED.{k}" for k in cols)
    with connect() as c:
        return c.execute(f"""
            INSERT INTO app_settings (member_id{", " + names if cols else ""})
            VALUES (%(mid)s{", " + marks if cols else ""})
            ON CONFLICT (member_id) DO UPDATE SET {sets + ", " if cols else ""}updated_at = NOW()
            RETURNING *
        """, {**fields, "mid": member_id}).fetchone()


# ------------------------------------------------------------------
# Members (PATCH /me, PATCH /family/members/{id})
# ------------------------------------------------------------------

RIGHTS = ("can_use_app", "can_get_reminders", "can_message_agent", "can_edit_tasks",
          "can_mark_done", "can_see_all")
MEMBER_COLS = RIGHTS + ("email", "role", "kind", "is_admin", "age")


def rename_member(fid: int, mid: int, name: str) -> Optional[Row]:
    """
    New name; the old one goes to aliases (owner, 23.12), so the agent still
    knows who "Сева" is after a rename to "Всеволод". The new name is taken
    out of aliases, where it may have been. Raises UniqueViolation if the
    name is taken in the family.
    """
    with connect() as c:
        return c.execute("""
            UPDATE members
               SET aliases = array_remove(
                       CASE WHEN name = %(new)s OR name = ANY(aliases) THEN aliases
                            ELSE array_append(aliases, name) END, %(new)s),
                   name = %(new)s
             WHERE id = %(mid)s AND family_id = %(fid)s
            RETURNING *
        """, {"new": name, "mid": mid, "fid": fid}).fetchone()


def update_member(fid: int, mid: int, fields: Dict[str, Any]) -> Optional[Row]:
    """
    Email, role and rights. A changed email removes the member's app sign-in link:
    the old address must not keep entering (owner, 23.12). Raises
    UniqueViolation if the email is taken in any family.
    """
    sets = {k: v for k, v in fields.items() if k in MEMBER_COLS}
    with connect() as c:
        old = c.execute("SELECT email FROM members WHERE id = %s AND family_id = %s",
                        (mid, fid)).fetchone()
        if old is None:
            return None
        if sets:
            parts = ", ".join(f"{k} = %({k})s" for k in sets)
            c.execute(f"UPDATE members SET {parts} WHERE id = %(mid)s AND family_id = %(fid)s "
                      "AND removed_at IS NULL",
                      {**sets, "mid": mid, "fid": fid})
        if "email" in sets and (old["email"] or "").lower() != (sets["email"] or "").lower():
            c.execute("DELETE FROM app_accounts WHERE member_id = %s", (mid,))
        return c.execute("SELECT * FROM members WHERE id = %s", (mid,)).fetchone()


def linked_members(fid: int) -> List[int]:
    """Members of the family who have signed in to the app."""
    with connect() as c:
        return [r["member_id"] for r in c.execute("""
            SELECT DISTINCT a.member_id FROM app_accounts a JOIN members m ON m.id = a.member_id
             WHERE m.family_id = %s
        """, (fid,)).fetchall()]


# ------------------------------------------------------------------
# Sign-up and new members (docs/app-signup.md, part A)
# ------------------------------------------------------------------

TRIAL_DAYS = 7
RESTORE_DAYS = 30


def has_any_member(email: str) -> bool:
    """Some member (any family, removed too) has this address: it cannot start a family."""
    with connect() as c:
        return c.execute("SELECT 1 FROM members WHERE lower(email) = lower(%s)",
                         (email,)).fetchone() is not None


def create_family(uid: str, email: str, name: str, timezone: str, my_name: str,
                  relation: Optional[str]) -> int:
    """
    The family, its owner and the owner's sign-in, in one transaction.
    Raises UniqueViolation if this account or email is already linked (a
    repeat at the same moment): the caller answers with what is there.
    """
    with connect() as c:
        fid = c.execute(f"""
            INSERT INTO families (name, timezone, trial_ends_at)
            VALUES (%s, %s, NOW() + INTERVAL '{TRIAL_DAYS} days') RETURNING id
        """, (name, timezone)).fetchone()["id"]
        mid = c.execute("""
            INSERT INTO members (family_id, name, role, kind, sort_order, is_owner, email,
                                 can_use_app, can_get_reminders, can_message_agent,
                                 can_edit_tasks, can_mark_done, can_see_all)
            VALUES (%s, %s, %s, 'adult', 1, TRUE, %s, TRUE, TRUE, TRUE, TRUE, TRUE, TRUE)
            RETURNING id
        """, (fid, my_name, relation, email)).fetchone()["id"]
        c.execute("INSERT INTO app_accounts (firebase_uid, email, member_id) VALUES (%s, %s, %s)",
                  (uid, email, mid))
        return fid


def add_member(fid: int, name: str, fields: Dict[str, Any]) -> Row:
    """A new member, last in the order. Raises UniqueViolation (name or email taken)."""
    cols = {k: v for k, v in fields.items() if k in MEMBER_COLS}
    names = ", ".join(cols)
    marks = ", ".join(f"%({k})s" for k in cols)
    with connect() as c:
        return c.execute(f"""
            INSERT INTO members (family_id, name, sort_order{", " + names if cols else ""})
            SELECT %(fid)s, %(name)s, coalesce(max(sort_order), 0) + 1{", " + marks if cols else ""}
              FROM members WHERE family_id = %(fid)s
            RETURNING *
        """, {**cols, "fid": fid, "name": name}).fetchone()


# A removal (owner, 24.12): the member is hidden, their future tasks and
# series are cancelled, shared tasks lose them, their busy times and
# goals go, the sign-in is unlinked. member_removals keeps what to undo.
_FUTURE = """status = 'pending' AND (date IS NULL OR date >= %(today)s)"""


def removal_preview(fid: int, mid: int, today: date) -> Dict[str, int]:
    """What removing the member would change: counts for the app's question."""
    with connect() as c:
        q = {"fid": fid, "mid": mid, "today": today}
        one = lambda sql: c.execute(sql, q).fetchone()["n"]  # noqa: E731
        return {
            "tasks": one(f"""SELECT count(*) AS n FROM tasks WHERE family_id = %(fid)s
                              AND member_id = %(mid)s AND partner_member_id IS NULL AND {_FUTURE}"""),
            "shared_tasks": one(f"""SELECT count(*) AS n FROM tasks WHERE family_id = %(fid)s
                                     AND (member_id = %(mid)s AND partner_member_id IS NOT NULL
                                          OR partner_member_id = %(mid)s) AND {_FUTURE}"""),
            "series": one("""SELECT count(*) AS n FROM task_templates WHERE family_id = %(fid)s
                              AND member_id = %(mid)s AND active"""),
            "blocks": one("""SELECT count(*) AS n FROM blocks WHERE family_id = %(fid)s
                              AND member_id = %(mid)s"""),
            "goals": one("""SELECT count(*) AS n FROM goals WHERE family_id = %(fid)s
                             AND member_id = %(mid)s AND active"""),
        }


def remove_member(fid: int, mid: int, by: int, today: date) -> Optional[Row]:
    """Hide the member and cancel what was theirs, in one transaction. None if not found."""
    q = {"fid": fid, "mid": mid, "today": today, "by": by}
    with connect() as c:
        m = c.execute("""SELECT * FROM members WHERE id = %(mid)s AND family_id = %(fid)s
                          AND removed_at IS NULL FOR UPDATE""", q).fetchone()
        if m is None:
            return None
        ids = lambda rows: [r["id"] for r in rows]  # noqa: E731
        moved = c.execute(f"""
            SELECT id, member_id, partner_member_id FROM tasks
             WHERE family_id = %(fid)s AND {_FUTURE}
               AND (member_id = %(mid)s AND partner_member_id IS NOT NULL
                    OR partner_member_id = %(mid)s)""", q).fetchall()
        # A shared task stays for the other person.
        c.execute(f"""
            UPDATE tasks SET member_id = CASE WHEN member_id = %(mid)s THEN partner_member_id
                                              ELSE member_id END,
                             partner_member_id = NULL
             WHERE family_id = %(fid)s AND {_FUTURE}
               AND (member_id = %(mid)s AND partner_member_id IS NOT NULL
                    OR partner_member_id = %(mid)s)""", q)
        tasks = ids(c.execute(f"""
            UPDATE tasks SET status = 'cancelled'
             WHERE family_id = %(fid)s AND member_id = %(mid)s AND {_FUTURE}
            RETURNING id""", q).fetchall())
        templates = ids(c.execute("""
            UPDATE task_templates SET active = FALSE
             WHERE family_id = %(fid)s AND member_id = %(mid)s AND active RETURNING id""",
                                  q).fetchall())
        goals = ids(c.execute("""
            UPDATE goals SET active = FALSE
             WHERE family_id = %(fid)s AND member_id = %(mid)s AND active RETURNING id""",
                              q).fetchall())
        blocks = [r["row"] for r in c.execute("""
            DELETE FROM blocks WHERE family_id = %(fid)s AND member_id = %(mid)s
            RETURNING to_jsonb(blocks.*) AS row""", q).fetchall()]
        # Admin status and the Telegram link are cleared below and come back
        # with a restore (review 24.12, finding 4); the email does not.
        undo = {"tasks": tasks, "templates": templates, "goals": goals, "blocks": blocks,
                "moved": [dict(r) for r in moved], "is_admin": bool(m["is_admin"]),
                "telegram_user_id": m["telegram_user_id"]}
        c.execute("""INSERT INTO member_removals (family_id, member_id, removed_by, undo)
                     VALUES (%(fid)s, %(mid)s, %(by)s, %(undo)s::jsonb)""",
                  {**q, "undo": json.dumps(undo, default=str)})
        # The sign-in goes and does not come back with a restore: the
        # address is cleared, so the old account cannot link again.
        c.execute("DELETE FROM app_accounts WHERE member_id = %(mid)s", q)
        return c.execute("""
            UPDATE members SET removed_at = NOW(), removed_by = %(by)s, email = NULL,
                               telegram_user_id = NULL, is_admin = FALSE
             WHERE id = %(mid)s RETURNING *""", q).fetchone()


def restore_member(fid: int, mid: int) -> Optional[Row]:
    """
    Bring back a member removed in the last RESTORE_DAYS days and what was
    cancelled with them (if it was not changed since). None if there is
    nothing to restore. Raises UniqueViolation if the name is taken now.
    """
    q = {"fid": fid, "mid": mid}
    with connect() as c:
        rem = c.execute(f"""
            SELECT r.* FROM member_removals r JOIN members m ON m.id = r.member_id
             WHERE r.family_id = %(fid)s AND r.member_id = %(mid)s AND r.restored_at IS NULL
               AND m.removed_at IS NOT NULL
               AND r.removed_at > NOW() - INTERVAL '{RESTORE_DAYS} days'
             ORDER BY r.id DESC LIMIT 1 FOR UPDATE""", q).fetchone()
        if rem is None:
            return None
        undo = rem["undo"]
        # The Telegram id only if nobody took it meanwhile (it is unique).
        m = c.execute("""
            UPDATE members SET removed_at = NULL, removed_by = NULL,
                   is_admin = %(admin)s AND kind = 'adult',
                   telegram_user_id = CASE WHEN EXISTS (
                       SELECT 1 FROM members o WHERE o.telegram_user_id = %(tg)s AND o.id <> %(mid)s)
                       THEN NULL ELSE %(tg)s END
             WHERE id = %(mid)s AND family_id = %(fid)s RETURNING *""",
                      {**q, "admin": bool(undo.get("is_admin")),
                       "tg": undo.get("telegram_user_id")}).fetchone()
        c.execute("""UPDATE tasks SET status = 'pending'
                      WHERE family_id = %(fid)s AND id = ANY(%(ids)s) AND status = 'cancelled'""",
                  {**q, "ids": undo.get("tasks") or []})
        for t in undo.get("moved") or []:
            c.execute("""UPDATE tasks SET member_id = %(m)s, partner_member_id = %(p)s
                          WHERE id = %(id)s AND family_id = %(fid)s AND status = 'pending'""",
                      {"m": t["member_id"], "p": t["partner_member_id"], "id": t["id"],
                       "fid": fid})
        c.execute("""UPDATE task_templates SET active = TRUE
                      WHERE family_id = %(fid)s AND id = ANY(%(ids)s)""",
                  {**q, "ids": undo.get("templates") or []})
        c.execute("""UPDATE goals SET active = TRUE WHERE family_id = %(fid)s AND id = ANY(%(ids)s)""",
                  {**q, "ids": undo.get("goals") or []})
        for b in undo.get("blocks") or []:
            c.execute("""INSERT INTO blocks SELECT * FROM jsonb_populate_record(NULL::blocks, %s::jsonb)
                         ON CONFLICT (id) DO NOTHING""", (json.dumps(b),))
        c.execute("UPDATE member_removals SET restored_at = NOW() WHERE id = %s", (rem["id"],))
        return m
