"""
Deleting an account and a family (night 24.12, step 4; the App Store
requires deletion inside the app). Since 26.12 a confirmed deletion is
final: nothing is kept to restore (docs/delete-now.md).

  DELETE /account          a member who is not the owner loses the
                           sign-in, the email and the phones; the person
                           stays in the family without sign-in (tasks,
                           history). The owner: 409 owner_must_choose
                           (hand the family over or delete it first).
                           Without a family: ok, nothing to do here.
                           The Firebase account itself the app deletes.
  POST /family/owner       {member_id}: the owner hands the family to an
                           adult admin who has joined; stays an admin.
  DELETE /family           {confirm: "<family name>"}: owner only; the
                           family and all its rows are deleted at once.

A family closed before 26.12 (families.closed_at) stays closed: every
other route answers 403 family_closed (auth.current_member), the bot
answers its chats as an unknown chat (db.family_by_chat), and no reminder,
digest, push or series runs.
Python 3.9: no "X | Y" annotations.
"""

import logging
from typing import Any, Callable, Dict, Optional

from api import accounts
from api.auth import ApiError

log = logging.getLogger("api.closing")


def can_delete_account(member: Dict[str, Any]) -> bool:
    """What DELETE /account would answer: everybody but the owner of an open family."""
    return not member["is_owner"] or accounts.family_closed(member["family_id"]) is not None


def delete_account(member: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if member is None:
        # No family: the server keeps nothing of this account. Ok, so that a
        # former owner can finish deleting it (docs/delete-now.md, 2).
        return {"ok": True}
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


def delete_family(member: Dict[str, Any], body: Any) -> Dict[str, Any]:
    if not isinstance(body, dict) or set(body) != {"confirm"} or not isinstance(body["confirm"], str):
        raise ApiError(400, "bad_body")
    # The exact name, so a stray tap never deletes a family.
    why = accounts.delete_family(member["family_id"], member["id"], body["confirm"])
    if why == "not_owner":
        raise ApiError(403, "forbidden")
    if why == "bad_name":
        raise ApiError(400, "bad_value", "confirm")
    if why is not None:
        raise ApiError(403, "not_invited")    # deleted by a parallel request
    log.info("family %s deleted by member %s", member["family_id"], member["id"])
    # `closed`: an older app reads it and leaves the family's screens.
    return {"deleted": True, "closed": True}


def status(member: Dict[str, Any]) -> Dict[str, Any]:
    """Of a family closed before 26.12: nobody can restore it any more."""
    c = accounts.family_closed(member["family_id"])
    if c is None:
        return {"closed": False}
    return {"closed": True, "closed_at": c["closed_at"].isoformat(), "can_restore": False}
