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


def link(uid: str, email: str, member_id: int) -> None:
    """Remember the Firebase user, or just mark it seen.

    ON CONFLICT: the app may send two first requests at once; the second
    must not fail on the unique firebase_uid.
    """
    with connect() as c:
        c.execute("""
            INSERT INTO app_accounts (firebase_uid, email, member_id)
            VALUES (%s, %s, %s)
            ON CONFLICT (firebase_uid) DO UPDATE SET last_seen_at = NOW()
        """, (uid, email, member_id))


def family(fid: int) -> Optional[Row]:
    with connect() as c:
        return c.execute("SELECT * FROM families WHERE id = %s", (fid,)).fetchone()


def members(fid: int) -> List[Row]:
    with connect() as c:
        return c.execute("SELECT * FROM members WHERE family_id = %s ORDER BY sort_order, id",
                         (fid,)).fetchall()
