"""
Deleting an account and closing a family (night 24.12, step 4; the App
Store requires deletion inside the app).

  DELETE /account          a member who is not the owner loses the
                           sign-in, the email and the phones; the person
                           stays in the family without sign-in (tasks,
                           history). The owner: 409 owner_must_choose
                           (hand the family over or close it first);
                           once the family is closed, the owner too. The
                           family is still deleted after 30 days, and
                           nobody can restore it any more.
                           The Firebase account itself the app deletes.
  POST /family/owner       {member_id}: the owner hands the family to an
                           adult admin who has joined; stays an admin.
  DELETE /family           {confirm: "<family name>"}: owner only; closed
                           for everybody at once, deleted for real after
                           30 days by jobs.py.
  POST /family/restore     owner of a closed family, within 30 days.

While a family is closed every other route answers 403 family_closed
(auth.current_member), the bot answers its chats as an unknown chat
(db.family_by_chat), and no reminder, digest, push or series runs.
Python 3.9: no "X | Y" annotations.
"""

import logging
from typing import Any, Callable, Dict

from api import accounts
from api.auth import ApiError

log = logging.getLogger("api.closing")


def can_delete_account(member: Dict[str, Any]) -> bool:
    """What DELETE /account would answer: everybody but the owner of an open family."""
    return not member["is_owner"] or accounts.family_closed(member["family_id"]) is not None


def delete_account(member: Dict[str, Any]) -> Dict[str, Any]:
    # The rule is checked inside, under the lock of the family.
    if not accounts.delete_account(member["family_id"], member["id"]):
        raise ApiError(409, "owner_must_choose")
    log.info("member %s deleted their app account", member["id"])
    return {"ok": True}


def hand_over(member: Dict[str, Any], body: Any,
              me: Callable[[Dict[str, Any]], Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(body, dict) or set(body) != {"member_id"}:
        raise ApiError(400, "bad_body")
    new_id = body["member_id"]
    if not isinstance(new_id, int) or isinstance(new_id, bool):
        raise ApiError(400, "bad_value", "member_id")
    if not member["is_owner"]:
        raise ApiError(403, "forbidden")
    why = accounts.hand_over(member["family_id"], member["id"], new_id)
    if why == "not_owner":
        raise ApiError(403, "forbidden")
    if why == "not_found":
        raise ApiError(404, "not_found")
    if why is not None:
        raise ApiError(409, why, "member_id")
    log.info("family %s handed over to member %s", member["family_id"], new_id)
    me_now = next(m for m in accounts.members(member["family_id"]) if m["id"] == member["id"])
    return me(me_now)


def close(member: Dict[str, Any], body: Any) -> Dict[str, Any]:
    if not isinstance(body, dict) or set(body) != {"confirm"} or not isinstance(body["confirm"], str):
        raise ApiError(400, "bad_body")
    if not member["is_owner"]:
        raise ApiError(403, "forbidden")
    fam = accounts.family(member["family_id"])
    # The exact name, so a stray tap never closes a family.
    if body["confirm"].strip() != fam["name"].strip():
        raise ApiError(400, "bad_value", "confirm")
    accounts.close_family(member["family_id"], member["id"])
    log.info("family %s closed by member %s", member["family_id"], member["id"])
    return status(member)


def restore(member: Dict[str, Any], me: Callable[[Dict[str, Any]], Dict[str, Any]]) -> Dict[str, Any]:
    if not member["is_owner"]:
        raise ApiError(403, "forbidden")
    if accounts.family_closed(member["family_id"]) is None:
        return me(member)                     # open already: the same answer again
    if not accounts.restore_family(member["family_id"]):
        raise ApiError(410, "too_late")
    log.info("family %s restored", member["family_id"])
    # The nightly expansion skipped it while closed: today's and the next
    # days' series now, not tomorrow at 03:30 (review 24.12, round 3).
    import db
    from api import today as T
    try:
        day = T.family_now(accounts.family(member["family_id"])).date()
        db.expand_templates(day, db.EXPAND_DAYS, family_id=member["family_id"])
    except Exception:
        log.exception("series of restored family %s not expanded", member["family_id"])
    return me(member)


def status(member: Dict[str, Any]) -> Dict[str, Any]:
    """{closed_at, restore_until, can_restore} of the member's closed family."""
    c = accounts.family_closed(member["family_id"])
    if c is None:
        return {"closed": False}
    return {"closed": True, "closed_at": c["closed_at"].isoformat(),
            "restore_until": c["restore_until"].isoformat(),
            "can_restore": bool(member["is_owner"])}
