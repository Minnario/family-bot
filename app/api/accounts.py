"""
SQL for app accounts: who is behind a Firebase user.

The only place the API reads members and app_accounts. Knows nothing
about HTTP or tokens: auth.py decides who may enter, this module only
looks rows up and records the link.
"""

from typing import Any, Dict, List, Optional

from db import connect

Row = Dict[str, Any]


def member_by_uid(uid: str) -> Optional[Row]:
    """Member already linked to this Firebase user, if any."""
    with connect() as c:
        return c.execute("""
            SELECT m.* FROM app_accounts a JOIN members m ON m.id = a.member_id
             WHERE a.firebase_uid = %s
        """, (uid,)).fetchone()


def member_by_email(email: str) -> Optional[Row]:
    """Invited member with this address. Case ignored, as in the unique index."""
    with connect() as c:
        return c.execute("SELECT * FROM members WHERE lower(email) = lower(%s)",
                         (email,)).fetchone()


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
    with connect() as c:
        return c.execute("SELECT * FROM members WHERE family_id = %s ORDER BY sort_order, id",
                         (fid,)).fetchall()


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

RIGHTS = ("can_use_app", "can_get_reminders", "can_message_agent", "can_edit_tasks")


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
    sets = {k: v for k, v in fields.items() if k in RIGHTS or k in ("email", "role")}
    with connect() as c:
        old = c.execute("SELECT email FROM members WHERE id = %s AND family_id = %s",
                        (mid, fid)).fetchone()
        if old is None:
            return None
        if sets:
            parts = ", ".join(f"{k} = %({k})s" for k in sets)
            c.execute(f"UPDATE members SET {parts} WHERE id = %(mid)s AND family_id = %(fid)s",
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
