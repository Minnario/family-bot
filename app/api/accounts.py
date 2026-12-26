"""
SQL for app accounts: who is behind a Firebase user.

The only place the API reads members and app_accounts. Knows nothing
about HTTP or tokens: auth.py decides who may enter, this module only
looks rows up and records the link.
"""

import hashlib
import logging
from typing import Any, Callable, Dict, List, Optional

import psycopg

from db import connect

log = logging.getLogger("api.accounts")

Row = Dict[str, Any]


def member_by_uid(uid: str) -> Optional[Row]:
    """Member already linked to this Firebase user, if any."""
    with connect() as c:
        return c.execute("""
            SELECT m.* FROM app_accounts a JOIN members m ON m.id = a.member_id
             WHERE a.firebase_uid = %s AND m.removed_at IS NULL
        """, (uid,)).fetchone()


def member_by_email(email: str) -> Optional[Row]:
    """
    Member whose address lets its owner in without an invitation (typed
    before invitations, migration 024). Case ignored, as in the unique
    index. An address only typed in the app finds nobody: whoever owns a
    mistyped address would enter the family (review 24.12, finding 1).
    """
    with connect() as c:
        return c.execute("SELECT * FROM members WHERE lower(email) = lower(%s) "
                         "AND removed_at IS NULL AND email_signs_in", (email,)).fetchone()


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
             WHERE id = %(mid)s AND lower(email) = lower(%(email)s) AND email_signs_in
               AND removed_at IS NULL
            ON CONFLICT (firebase_uid) DO UPDATE SET last_seen_at = NOW()
            RETURNING id
        """, {"uid": uid, "email": email, "mid": member_id}).fetchone() is not None


def family(fid: int) -> Optional[Row]:
    with connect() as c:
        return c.execute("SELECT * FROM families WHERE id = %s", (fid,)).fetchone()


def rename_family(fid: int, name: str) -> None:
    with connect() as c:
        c.execute("UPDATE families SET name = %s WHERE id = %s", (name, fid))


def members(fid: int) -> List[Row]:
    """The family's members; ones removed before migration 027 are hidden."""
    with connect() as c:
        return c.execute("SELECT * FROM members WHERE family_id = %s AND removed_at IS NULL "
                         "ORDER BY sort_order, id", (fid,)).fetchall()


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
    the old address must not keep entering (owner, 23.12). An email
    written here does not let its owner in by itself: only an invitation
    does (migration 024). A changed email or access, or a move to child,
    cancels the live invitation (docs/app-signup.md, B1). Raises
    UniqueViolation if the email is taken in any family.
    """
    sets = {k: v for k, v in fields.items() if k in MEMBER_COLS}
    with connect() as c:
        old = c.execute("SELECT * FROM members WHERE id = %s AND family_id = %s "
                        "AND removed_at IS NULL FOR UPDATE", (mid, fid)).fetchone()
        if old is None:
            # Removed meanwhile: nothing changes, the sign-in included (review 24.12, 18).
            return None
        changed = "email" in sets and (old["email"] or "").lower() != (sets["email"] or "").lower()
        if changed:
            sets["email_signs_in"] = False
        if sets:
            parts = ", ".join(f"{k} = %({k})s" for k in sets)
            c.execute(f"UPDATE members SET {parts} WHERE id = %(mid)s AND family_id = %(fid)s",
                      {**sets, "mid": mid, "fid": fid})
        if changed:
            c.execute("DELETE FROM app_accounts WHERE member_id = %s", (mid,))
        if sets.get("can_use_app") is False and not old["is_owner"]:
            # No app, no push to the phones of the app (night 24.12, step 2).
            c.execute("DELETE FROM devices d USING app_accounts a "
                      "WHERE d.account_id = a.id AND a.member_id = %s", (mid,))
        if changed or sets.get("can_use_app") is False or sets.get("kind") == "child":
            c.execute(f"UPDATE invitations i SET cancelled_at = NOW() WHERE member_id = %s "
                      f"AND {_LIVE}", (mid,))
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
# New families of one account in 24 hours: the daily AI limit is counted
# per family, so deleting and creating again would give a new one each time.
FAMILIES_PER_DAY = 3
LOCK_CREATE = 44          # families of one account: the daily limit holds in a race


def uid_hash(uid: str) -> str:
    """How account_families knows an account (migration 027 counts it the same way)."""
    return hashlib.sha256(uid.encode("utf-8")).hexdigest()


def create_family(uid: str, email: str, name: str, timezone: str, my_name: str,
                  relation: Optional[str]) -> Optional[float]:
    """
    The family, its owner and the owner's sign-in, in one transaction.
    Raises UniqueViolation if this account or email is already linked (a
    repeat at the same moment): the caller answers with what is there.

    A new family of the same account keeps the trial_ends_at of its first
    one, deleted or not (owner, 26.12). Returns None, or the seconds to
    wait if the account made FAMILIES_PER_DAY families in 24 hours.
    """
    key = uid_hash(uid)
    with connect() as c:
        c.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (LOCK_CREATE, key))
        made = c.execute("""
            SELECT count(*) AS n,
                   EXTRACT(EPOCH FROM min(created_at) + INTERVAL '1 day' - NOW()) AS left_s
              FROM account_families WHERE uid_hash = %s AND created_at > NOW() - INTERVAL '1 day'
        """, (key,)).fetchone()
        linked = c.execute("SELECT 1 FROM app_accounts WHERE firebase_uid = %s", (uid,)).fetchone()
        if made["n"] >= FAMILIES_PER_DAY and linked is None:
            return float(made["left_s"])
        fam = c.execute(f"""
            INSERT INTO families (name, timezone, trial_ends_at)
            VALUES (%s, %s, coalesce((SELECT trial_ends_at FROM account_families
                                       WHERE uid_hash = %s ORDER BY id LIMIT 1),
                                     NOW() + INTERVAL '{TRIAL_DAYS} days'))
            RETURNING id, trial_ends_at
        """, (name, timezone, key)).fetchone()
        fid = fam["id"]
        c.execute("INSERT INTO account_families (uid_hash, trial_ends_at) VALUES (%s, %s)",
                  (key, fam["trial_ends_at"]))
        mid = c.execute("""
            INSERT INTO members (family_id, name, role, kind, sort_order, is_owner, email,
                                 can_use_app, can_get_reminders, can_message_agent,
                                 can_edit_tasks, can_mark_done, can_see_all)
            VALUES (%s, %s, %s, 'adult', 1, TRUE, %s, TRUE, TRUE, TRUE, TRUE, TRUE, TRUE)
            RETURNING id
        """, (fid, my_name, relation, email)).fetchone()["id"]
        c.execute("INSERT INTO app_accounts (firebase_uid, email, member_id) VALUES (%s, %s, %s)",
                  (uid, email, mid))
        return None


def add_member(fid: int, name: str, fields: Dict[str, Any]) -> Row:
    """A new member, last in the order. Raises UniqueViolation (name or email taken)."""
    cols = {k: v for k, v in fields.items() if k in MEMBER_COLS}
    if cols.get("email"):
        cols["email_signs_in"] = False      # only an invitation lets the address in
    names = ", ".join(cols)
    marks = ", ".join(f"%({k})s" for k in cols)
    with connect() as c:
        return c.execute(f"""
            INSERT INTO members (family_id, name, sort_order{", " + names if cols else ""})
            SELECT %(fid)s, %(name)s, coalesce(max(sort_order), 0) + 1{", " + marks if cols else ""}
              FROM members WHERE family_id = %(fid)s
            RETURNING *
        """, {**cols, "fid": fid, "name": name}).fetchone()


# ------------------------------------------------------------------
# Deleting a person (docs/delete-now.md; migration 027)
# ------------------------------------------------------------------

# A task for two, whichever of the two the person is.
_SHARED = """(member_id = %(mid)s AND partner_member_id IS NOT NULL
              OR partner_member_id = %(mid)s)"""

# What is left of a deleted person's turn in message_log: the numbers for
# agent/cost.py. The text, the names and the calls go.
_SCRUB = """
    UPDATE message_log
       SET raw_text = '', chat_id = 0, message_id = NULL,
           parsed = (SELECT jsonb_object_agg(k, v) FROM jsonb_each(parsed) AS e(k, v)
                      WHERE k IN ('agent', 'app', 'rounds', 'stop', 'cache_read',
                                  'cache_write', 'usd'))
"""


def _retry_deadlock(fn: Callable[[], Any]) -> Any:
    """
    A deletion touches many tables at once and may meet the nightly series
    or a chat turn in the opposite order: Postgres then stops one of the
    two. Everything here is one transaction, so it is simply run again.
    """
    for attempt in range(3):
        try:
            return fn()
        except psycopg.errors.DeadlockDetected:
            if attempt == 2:
                raise
            log.warning("deletion met a deadlock, trying again")


def removal_preview(fid: int, mid: int) -> Dict[str, int]:
    """
    What deleting the member would delete, past tasks included: counts for
    the app's question. Cancelled tasks are not counted: nobody sees them.
    """
    with connect() as c:
        q = {"fid": fid, "mid": mid}
        one = lambda sql: c.execute(sql, q).fetchone()["n"]  # noqa: E731
        own = """SELECT count(*) AS n FROM tasks WHERE family_id = %(fid)s AND member_id = %(mid)s
                   AND partner_member_id IS NULL AND status <> 'cancelled'"""
        return {
            "tasks": one(own),
            # Of them, already done or skipped.
            "past_tasks": one(own + " AND status <> 'pending'"),
            "shared_tasks": one(f"""SELECT count(*) AS n FROM tasks WHERE family_id = %(fid)s
                                     AND {_SHARED} AND status <> 'cancelled'"""),
            "series": one("""SELECT count(*) AS n FROM task_templates WHERE family_id = %(fid)s
                              AND member_id = %(mid)s AND active"""),
            "blocks": one("""SELECT count(*) AS n FROM blocks WHERE family_id = %(fid)s
                              AND member_id = %(mid)s"""),
            "goals": one("""SELECT count(*) AS n FROM goals WHERE family_id = %(fid)s
                             AND member_id = %(mid)s AND active"""),
            "notes": one("""SELECT count(*) AS n FROM family_notes WHERE family_id = %(fid)s
                             AND member_id = %(mid)s"""),
            "messages": one("""SELECT (SELECT count(*) FROM app_chat_messages
                                        WHERE member_id = %(mid)s AND NOT hidden)
                                    + (SELECT count(*) FROM agent_messages
                                        WHERE member_id = %(mid)s) AS n"""),
        }


def delete_member(fid: int, mid: int) -> bool:
    """
    The person and everything personal, for good, in one transaction. False
    if there is no such member, or they are the owner by now.

    tasks, task_templates and both chats point to members with ON DELETE SET
    NULL, and NULL there means "the whole family": deleting only the row
    would turn the person's tasks into family ones. So those rows are
    deleted first, by name. The other tables (blocks, goals, rules, notes,
    settings, sign-in with its phones, invitations, push) go with the row.

    The member row is locked first: a task or a message being added for
    this person at the same moment is either seen here or refused.
    """
    return _retry_deadlock(lambda: _delete_member(fid, mid))


def _delete_member(fid: int, mid: int) -> bool:
    q: Dict[str, Any] = {"fid": fid, "mid": mid}
    with connect() as c:
        m = c.execute("""SELECT * FROM members WHERE id = %(mid)s AND family_id = %(fid)s
                          AND removed_at IS NULL FOR UPDATE""", q).fetchone()
        if m is None or m["is_owner"]:
            return False
        # A shared task, past or future, stays for the other person.
        c.execute(f"""
            UPDATE tasks SET member_id = CASE WHEN member_id = %(mid)s THEN partner_member_id
                                              ELSE member_id END,
                             partner_member_id = NULL
             WHERE family_id = %(fid)s AND {_SHARED}""", q)
        c.execute("DELETE FROM tasks WHERE family_id = %(fid)s AND member_id = %(mid)s", q)
        c.execute("DELETE FROM task_templates WHERE family_id = %(fid)s AND member_id = %(mid)s", q)
        if m["legacy_key"] is not None:
            c.execute("DELETE FROM pauses WHERE family_id = %(fid)s AND scope_person = %(key)s",
                      {**q, "key": m["legacy_key"]})
        # Proposals of this person or about them: confirming one later would
        # add a shift or a task for somebody who is not there.
        c.execute("""
            DELETE FROM pending_actions WHERE family_id = %(fid)s AND (member_id = %(mid)s
                OR jsonb_path_exists(payload, '$.**.member_id ? (@ == $m)', %(vars)s::jsonb)
                OR jsonb_path_exists(payload, '$.**.partner_member_id ? (@ == $m)', %(vars)s::jsonb)
                OR jsonb_path_exists(payload, '$.**.lead_id ? (@ == $m)', %(vars)s::jsonb))
        """, {**q, "vars": '{"m": %d}' % mid})
        _delete_chat(c, q, m)
        c.execute("""DELETE FROM push_tickets WHERE token IN (
                         SELECT d.token FROM devices d JOIN app_accounts a ON a.id = d.account_id
                          WHERE a.member_id = %(mid)s)""", q)
        c.execute("""INSERT INTO spent_limits (family_id, kind, at)
                     SELECT family_id, 'invite', created_at FROM invitations
                      WHERE member_id = %(mid)s AND created_at > NOW() - INTERVAL '1 day'""", q)
        c.execute("DELETE FROM members WHERE id = %(mid)s", q)
        return True


def _delete_chat(c: Any, q: Row, m: Row) -> None:
    """The person's messages to Ostin and his answers to them, in the app and in Telegram."""
    # Locked first: an answer being saved right now is waited for, then deleted too.
    mine = [r["id"] for r in c.execute("SELECT id FROM app_chat_messages WHERE member_id = %(mid)s "
                                       "FOR UPDATE", q).fetchall()]
    # The journal: turns written before 26.12 have only the name in them,
    # failed app turns not even that (then by the text of the message).
    c.execute(_SCRUB + """
        WHERE (parsed->>'member_id' = %(mid)s::text)
           OR (chat_id = %(tg)s)
           OR ((parsed->>'family_id' = %(fid)s::text
                OR chat_id IN (SELECT chat_id FROM family_chats WHERE family_id = %(fid)s))
               AND NOT parsed ? 'member_id'
               AND (parsed->>'member' = ANY(%(names)s)
                    OR (chat_id = 0 AND NOT parsed ? 'member' AND raw_text IN (
                        SELECT text FROM app_chat_messages WHERE member_id = %(mid)s))))
    """, {**q, "tg": m["telegram_user_id"], "names": [m["name"], *(m["aliases"] or [])]})
    c.execute("""INSERT INTO spent_limits (family_id, kind, trial, weight, at)
                 SELECT u.family_id, 'ai', f.trial_ends_at IS NOT NULL, u.weight, u.created_at
                   FROM app_chat_messages u JOIN families f ON f.id = u.family_id
                  WHERE u.id = ANY(%(ids)s) AND u.role = 'user' AND NOT u.hidden
                    AND u.created_at > NOW() - INTERVAL '1 day'""", {"ids": mine})
    c.execute("DELETE FROM app_chat_messages WHERE id = ANY(%(ids)s) OR reply_to = ANY(%(ids)s)",
              {"ids": mine})
    # Telegram: the answer is saved in one statement with the message
    # (store.save_turn), so it has the same chat and the same moment.
    c.execute("""DELETE FROM agent_messages a USING agent_messages u
                  WHERE u.member_id = %(mid)s AND a.family_id = u.family_id
                    AND a.chat_id = u.chat_id AND a.created_at = u.created_at""", q)


# ------------------------------------------------------------------
# Invitations (docs/app-signup.md, part B; migration 024)
# ------------------------------------------------------------------

INVITE_DAYS = 7
# A live invitation (not used, not cancelled); expired or not.
_LIVE = "i.used_at IS NULL AND i.cancelled_at IS NULL"


def proven(uid: str, email: str) -> bool:
    """This account was linked by an invitation to this very address (no Firebase check needed)."""
    with connect() as c:
        return c.execute("""
            SELECT 1 FROM app_accounts a JOIN members m ON m.id = a.member_id
             WHERE a.firebase_uid = %s AND a.by_invitation AND lower(a.email) = lower(%s)
               AND m.removed_at IS NULL
        """, (uid, email)).fetchone() is not None


def email_used(email: str) -> bool:
    """
    Some member (not removed) has this address, invited or only typed. It
    cannot start a family: the address is unique across all members, and
    the owner row would fail (invitation review 24.12, finding 1). Nothing
    of the other family is changed to free it.
    """
    with connect() as c:
        return c.execute("SELECT 1 FROM members WHERE lower(email) = lower(%s) "
                         "AND removed_at IS NULL", (email,)).fetchone() is not None


def email_claimed(email: str) -> bool:
    """
    Someone may enter a family with this address: an address that signs in
    by itself (typed before invitations) or a live, unexpired invitation.
    Such an address cannot start its own family. An address only typed on
    a member's screen claims nothing (review 24.12, finding 1).
    """
    with connect() as c:
        return c.execute("""
            SELECT 1 FROM members WHERE lower(email) = lower(%(e)s) AND email_signs_in
               AND removed_at IS NULL
            UNION ALL
            SELECT 1 FROM invitations i WHERE lower(i.email) = lower(%(e)s) AND """ + _LIVE + """
               AND i.expires_at > NOW()
            LIMIT 1
        """, {"e": email}).fetchone() is not None


def family_invitations(fid: int) -> Dict[int, Row]:
    """Live invitations of the family by member, with `expired`."""
    with connect() as c:
        rows = c.execute(f"""
            SELECT i.*, i.expires_at <= NOW() AS expired FROM invitations i
             WHERE i.family_id = %s AND {_LIVE}
        """, (fid,)).fetchall()
    return {r["member_id"]: r for r in rows}


def linked_emails(fid: int) -> Dict[int, str]:
    """The address each signed-in member joined with (may differ from the invited one)."""
    with connect() as c:
        rows = c.execute("""
            SELECT DISTINCT ON (a.member_id) a.member_id, a.email FROM app_accounts a
              JOIN members m ON m.id = a.member_id
             WHERE m.family_id = %s ORDER BY a.member_id, a.id DESC
        """, (fid,)).fetchall()
    return {r["member_id"]: r["email"] for r in rows}


# Invitations of the last 24 hours, those of deleted people too (spent_limits):
# deleting and adding a person again must not send letters without limit.
_INVITES_SENT = """
    SELECT count(*) AS n,
           EXTRACT(EPOCH FROM min(at) + INTERVAL '1 day' - NOW()) AS left_s
      FROM (SELECT created_at AS at FROM invitations WHERE family_id = %(fid)s
            UNION ALL
            SELECT at FROM spent_limits WHERE family_id = %(fid)s AND kind = 'invite') x
     WHERE at > NOW() - INTERVAL '1 day'
"""


def invites_last_day(fid: int) -> Row:
    """How many invitations the family sent in 24 hours, and when the oldest leaves the window."""
    with connect() as c:
        return c.execute(_INVITES_SENT, {"fid": fid}).fetchone()


def email_elsewhere(email: str, mid: int) -> bool:
    """Another member (any family) has this address, or an account with it belongs to another member."""
    with connect() as c:
        return c.execute("""
            SELECT 1 FROM members WHERE lower(email) = lower(%(e)s) AND id <> %(mid)s
               AND removed_at IS NULL
            UNION ALL
            SELECT 1 FROM app_accounts a JOIN members m ON m.id = a.member_id
             WHERE lower(a.email) = lower(%(e)s) AND a.member_id <> %(mid)s
               AND m.removed_at IS NULL
            LIMIT 1
        """, {"e": email, "mid": mid}).fetchone() is not None


LOCK_INVITE = 43          # invitations of one family: the daily limit holds in a race


def create_invitation(fid: int, mid: int, email: str, by: int, token_hash: str,
                      per_day: int) -> Optional[Row]:
    """
    The member gets this email and the app; the old live invitation is
    cancelled and a new one written, and saved. The letter is sent by the
    caller AFTER this (review 24.12: a letter sent inside the transaction
    pointed at nothing if the commit then failed); if it fails, the caller
    calls undo_invitation().

    Under a per-family lock the day's count is checked in the same
    transaction: two requests at once cannot both take the last place.
    Returns {"inv", "undo"} or {"wait": seconds} (limit), or None if the
    member is gone. Raises UniqueViolation if the email is taken.
    """
    with connect() as c:
        c.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_INVITE, fid))
        sent = c.execute(_INVITES_SENT, {"fid": fid}).fetchone()
        if sent["n"] >= per_day:
            return {"wait": sent["left_s"]}
        m = c.execute("""SELECT * FROM members WHERE id = %s AND family_id = %s
                          AND removed_at IS NULL FOR UPDATE""", (mid, fid)).fetchone()
        if m is None:
            return None
        c.execute("""UPDATE members SET email = %s, email_signs_in = FALSE, can_use_app = TRUE
                      WHERE id = %s""", (email, mid))
        old_ids = [r["id"] for r in c.execute(
            f"UPDATE invitations i SET cancelled_at = NOW() WHERE member_id = %s AND {_LIVE} "
            f"RETURNING i.id", (mid,)).fetchall()]
        inv = c.execute(f"""
            INSERT INTO invitations (family_id, member_id, email, token_hash, invited_by, expires_at)
            VALUES (%s, %s, %s, %s, %s, NOW() + INTERVAL '{INVITE_DAYS} days') RETURNING *
        """, (fid, mid, email, token_hash, by)).fetchone()
        undo = {"email": m["email"], "email_signs_in": m["email_signs_in"],
                "can_use_app": m["can_use_app"], "cancelled": old_ids}
        return {"inv": inv, "undo": undo}


def undo_invitation(fid: int, mid: int, inv_id: int, email: str, undo: Row) -> None:
    """
    The letter failed: the new invitation goes (it never counted for
    anyone), the old one comes back, and the member's email and app right
    return to what they were, unless someone changed the member meanwhile.
    """
    with connect() as c:
        c.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_INVITE, fid))
        c.execute("DELETE FROM invitations WHERE id = %s AND family_id = %s AND used_at IS NULL",
                  (inv_id, fid))
        c.execute("""UPDATE members SET email = %s, email_signs_in = %s, can_use_app = %s
                      WHERE id = %s AND family_id = %s AND lower(email) = lower(%s)""",
                  (undo["email"], undo["email_signs_in"], undo["can_use_app"], mid, fid, email))
        if undo["cancelled"]:
            c.execute("""UPDATE invitations SET cancelled_at = NULL
                          WHERE id = ANY(%s) AND family_id = %s AND used_at IS NULL AND NOT EXISTS (
                              SELECT 1 FROM invitations x WHERE x.member_id = %s
                                 AND x.used_at IS NULL AND x.cancelled_at IS NULL)""",
                      (undo["cancelled"], fid, mid))


def cancel_invitations(fid: int, mid: int) -> int:
    with connect() as c:
        return c.execute(f"""UPDATE invitations i SET cancelled_at = NOW()
                              WHERE family_id = %s AND member_id = %s AND {_LIVE}""",
                         (fid, mid)).rowcount


_INVITATION = f"""
    SELECT i.*, i.expires_at <= NOW() AS expired, {_LIVE} AS live,
           f.name AS family_name, m.name AS member_name, m.removed_at AS member_removed,
           m.can_use_app, m.is_owner, m.role AS member_relation,
           m.is_admin AS member_is_admin, b.name AS inviter_name,
           f.closed_at AS family_closed_at
      FROM invitations i
      JOIN families f ON f.id = i.family_id
      JOIN members m ON m.id = i.member_id
      LEFT JOIN members b ON b.id = i.invited_by
"""


def invitation_by_hash(token_hash: str) -> Optional[Row]:
    with connect() as c:
        return c.execute(_INVITATION + " WHERE i.token_hash = %s", (token_hash,)).fetchone()


def invitation_for_email(email: str) -> Optional[Row]:
    """The newest live, unexpired invitation to this address, if any."""
    with connect() as c:
        return c.execute(_INVITATION + f""" WHERE lower(i.email) = lower(%s) AND {_LIVE}
                                              AND i.expires_at > NOW() AND f.closed_at IS NULL
                                            ORDER BY i.id DESC LIMIT 1""", (email,)).fetchone()


def has_account(email: str) -> bool:
    """Some account with this address signed in to the app before (sign in, not create a password)."""
    with connect() as c:
        return c.execute("SELECT 1 FROM app_accounts WHERE lower(email) = lower(%s) LIMIT 1",
                         (email,)).fetchone() is not None


def accept_invitation(inv_id: int, uid: str, email: str, by_invitation: bool) -> Optional[str]:
    """
    Link the account to the invited member and use the invitation, once.
    Returns None on success, else the reason: "bad_invitation" (used,
    cancelled, expired, member gone) or "already_joined" (the member has
    another account, or this account belongs to someone).
    """
    with connect() as c:
        inv = c.execute(f"""SELECT i.*, i.expires_at <= NOW() AS expired FROM invitations i
                             WHERE i.id = %s AND {_LIVE} FOR UPDATE""", (inv_id,)).fetchone()
        if inv is None or inv["expired"]:
            return "bad_invitation"
        m = c.execute("""SELECT * FROM members WHERE id = %s AND removed_at IS NULL FOR UPDATE""",
                      (inv["member_id"],)).fetchone()
        if m is None:
            return "bad_invitation"
        if c.execute("SELECT 1 FROM app_accounts WHERE member_id = %s OR firebase_uid = %s",
                     (m["id"], uid)).fetchone():
            return "already_joined"
        c.execute("""INSERT INTO app_accounts (firebase_uid, email, member_id, by_invitation)
                     VALUES (%s, %s, %s, %s)""", (uid, email, m["id"], by_invitation))
        c.execute("UPDATE invitations SET used_at = NOW(), used_by_uid = %s WHERE id = %s",
                  (uid, inv_id))
        return None


PREVIEW_WINDOW_S = 3600


def preview_allowed(ip: str, limit: int) -> Optional[int]:
    """Count this preview; None if allowed, else seconds to wait. Old rows are cleared here."""
    with connect() as c:
        row = c.execute(f"""
            SELECT count(*) AS n,
                   EXTRACT(EPOCH FROM min(at) + INTERVAL '{PREVIEW_WINDOW_S} seconds' - NOW()) AS left_s
              FROM invitation_previews
             WHERE ip = %s AND at > NOW() - INTERVAL '{PREVIEW_WINDOW_S} seconds'
        """, (ip,)).fetchone()
        if row["n"] >= limit:
            return max(1, int(row["left_s"] or 1))
        c.execute("INSERT INTO invitation_previews (ip) VALUES (%s)", (ip,))
        return None


# ------------------------------------------------------------------
# Deleting an account, handing a family over, deleting it
# ------------------------------------------------------------------

def family_closed(fid: int) -> Optional[Row]:
    """closed_at of a family closed before migration 027, None if it is open."""
    with connect() as c:
        return c.execute("SELECT closed_at FROM families WHERE id = %s AND closed_at IS NOT NULL",
                         (fid,)).fetchone()


def delete_account(fid: int, mid: int) -> bool:
    """
    The member stays in the family as someone without sign-in: the app
    accounts (and with them the phones), the email and any invitation go.
    False if the member owns an open family (checked again under the lock).

    The owner of a family closed before migration 027 may go too; the
    family stays closed.
    """
    with connect() as c:
        fam = c.execute("SELECT closed_at FROM families WHERE id = %s FOR NO KEY UPDATE",
                        (fid,)).fetchone()
        m = c.execute("SELECT * FROM members WHERE id = %s AND family_id = %s FOR UPDATE",
                      (mid, fid)).fetchone()
        if fam is None or m is None or (m["is_owner"] and fam["closed_at"] is None):
            return False
        c.execute("DELETE FROM app_accounts WHERE member_id = %s", (mid,))
        c.execute("UPDATE members SET email = NULL, email_signs_in = FALSE WHERE id = %s", (mid,))
        c.execute(f"UPDATE invitations i SET cancelled_at = NOW() WHERE member_id = %s AND {_LIVE}",
                  (mid,))
        return True


def hand_over(fid: int, owner_id: int, new_id: int) -> Optional[str]:
    """
    The owner makes a joined adult admin the owner and stays an admin.
    None on success, else why not: not_found, not_admin, not_joined, not_owner.
    """
    with connect() as c:
        rows = {r["id"]: r for r in c.execute("""
            SELECT * FROM members WHERE family_id = %s AND id = ANY(%s) AND removed_at IS NULL
             ORDER BY id FOR UPDATE""", (fid, [owner_id, new_id])).fetchall()}
        old, new = rows.get(owner_id), rows.get(new_id)
        if old is None or not old["is_owner"]:
            return "not_owner"
        if new is None or new_id == owner_id:
            return "not_found"
        if not new["is_admin"] or new["kind"] != "adult":
            return "not_admin"
        if c.execute("SELECT 1 FROM app_accounts WHERE member_id = %s", (new_id,)).fetchone() is None:
            return "not_joined"
        # Two statements: one owner per family (idx_members_one_owner).
        c.execute("UPDATE members SET is_owner = FALSE, is_admin = TRUE WHERE id = %s", (owner_id,))
        c.execute("""UPDATE members SET is_owner = TRUE, can_use_app = TRUE, can_message_agent = TRUE,
                            can_edit_tasks = TRUE, can_mark_done = TRUE, can_see_all = TRUE
                      WHERE id = %s""", (new_id,))
        return None


def delete_family(fid: int, owner_id: int, name: str) -> Optional[str]:
    """
    The family and everything in it, for good and at once: every table
    hangs on families with ON DELETE CASCADE. The accounts can still sign
    in, without a family. None on success, else why not: not_found,
    not_owner, bad_name (checked under the lock: the owner or the name may
    have changed meanwhile).
    """
    return _retry_deadlock(lambda: _delete_family(fid, owner_id, name))


def _delete_family(fid: int, owner_id: int, name: str) -> Optional[str]:
    q = {"fid": fid}
    with connect() as c:
        fam = c.execute("SELECT * FROM families WHERE id = %(fid)s FOR UPDATE", q).fetchone()
        people = c.execute("SELECT id, is_owner, telegram_user_id FROM members "
                           "WHERE family_id = %(fid)s ORDER BY id FOR UPDATE", q).fetchall()
        if fam is None:
            return "not_found"
        if not any(m["id"] == owner_id and m["is_owner"] for m in people):
            return "not_owner"
        if fam["name"].strip() != name.strip():
            return "bad_name"
        # Without a family_id column, so not covered by the cascade.
        c.execute(_SCRUB + """
            WHERE parsed->>'family_id' = %(fid)s::text OR chat_id = ANY(%(tg)s)
               OR chat_id IN (SELECT chat_id FROM family_chats WHERE family_id = %(fid)s)
        """, {**q, "tg": [m["telegram_user_id"] for m in people if m["telegram_user_id"]]})
        c.execute("""DELETE FROM push_tickets WHERE token IN (
                         SELECT d.token FROM devices d JOIN app_accounts a ON a.id = d.account_id
                           JOIN members m ON m.id = a.member_id WHERE m.family_id = %(fid)s)""", q)
        if fam["trial_ends_at"] is not None:
            # The shared limit of all new families (limits.NEW_FAMILIES_PER_DAY).
            c.execute("""INSERT INTO spent_limits (family_id, kind, trial, weight, at)
                         SELECT family_id, 'ai', TRUE, weight, created_at FROM app_chat_messages
                          WHERE family_id = %(fid)s AND role = 'user' AND NOT hidden
                            AND created_at > NOW() - INTERVAL '1 day'""", q)
        c.execute("DELETE FROM families WHERE id = %(fid)s", q)
        return None


def purge_previews() -> int:
    """Preview counts older than a day (jobs.py, daily): not on every anonymous request."""
    with connect() as c:
        return c.execute("DELETE FROM invitation_previews WHERE at < NOW() - INTERVAL '1 day'").rowcount


def purge_spent() -> int:
    """spent_limits older than a day count for nothing any more (jobs.py, daily)."""
    with connect() as c:
        return c.execute("DELETE FROM spent_limits WHERE at < NOW() - INTERVAL '1 day'").rowcount
