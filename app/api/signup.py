"""
Sign-up (docs/app-signup.md, part A): GET /account and POST /family.

Closed by default: every new family costs AI money. APP_SIGNUP in .env:
  off   nobody creates a family (default, also for an unknown value)
  list  only the addresses in APP_SIGNUP_LIST (comma separated, case ignored)
  open  anyone — only after OPEN_ALLOWED is set to True in code; until
        then it works as list and writes an error to the log (owner, 24.12:
        a wrong setting must not stop the API).
Addresses are never committed: they live in .env only.

An account (Firebase user) is personal; one account = one family.

Python 3.9: no "X | Y" annotations.
"""

import logging
import math
import os
from functools import lru_cache
from typing import Any, Dict, Optional
from zoneinfo import available_timezones

import psycopg

from api import accounts, people
from api.auth import ApiError

log = logging.getLogger(__name__)

# Review finding 6 (docs/review-app-1.md) is fixed: the app chat leaves
# out the words of members who cannot change tasks from the turns of
# those who can (api/chatdb.history_rows). `open` still works as `list`:
# the owner opens sign-up himself, by setting this to True after the
# paid check of that fix (owner, 24.12).
OPEN_ALLOWED = False


def _mode() -> str:
    mode = (os.environ.get("APP_SIGNUP") or "off").strip().lower()
    if mode == "open" and not OPEN_ALLOWED:
        _warn("APP_SIGNUP=open is not allowed yet (signup.OPEN_ALLOWED): working as list")
        return "list"
    if mode not in ("off", "list", "open"):
        _warn(f"APP_SIGNUP={mode!r} is unknown: working as off")
        return "off"
    return mode


@lru_cache(maxsize=8)
def _warn(text: str) -> None:
    """Once per process and text: not on every request."""
    log.error(text)


def signup_allowed(email: str) -> bool:
    mode = _mode()
    if mode == "open":
        return True
    if mode == "list":
        allowed = {x.strip().lower() for x in (os.environ.get("APP_SIGNUP_LIST") or "").split(",")}
        return email.strip().lower() in allowed - {""}
    return False


def _state(claims: Dict[str, Any]) -> Dict[str, Any]:
    """
    member: the account is linked. invited: a live invitation to this
    address (docs/app-signup.md, B5), or an address that signs in by
    itself (typed before invitations). no_family: neither.
    """
    uid, email = claims["sub"], claims["email"]
    member = accounts.member_by_uid(uid)
    if member is not None:
        return {"state": "member", "member": member}
    inv = accounts.invitation_for_email(email)
    if inv is not None and not inv["member_removed"]:
        return {"state": "invited", "member": None, "invitation": inv}
    invited = accounts.member_by_email(email)
    if invited is not None and (invited["is_owner"] or invited["can_use_app"]):
        return {"state": "invited", "member": invited, "invitation": None}
    return {"state": "no_family", "member": None}


def _invitation_out(st: Dict[str, Any]) -> Dict[str, Any]:
    inv = st.get("invitation")
    if inv is not None:
        return {"family_name": inv["family_name"], "inviter_name": inv["inviter_name"],
                "member_name": inv["member_name"]}
    m = st["member"]
    fam = accounts.family(m["family_id"])
    owner = next((x for x in accounts.members(m["family_id"]) if x["is_owner"]), None)
    return {"family_name": fam["name"], "inviter_name": owner["name"] if owner else None,
            "member_name": m["name"]}


def account(claims: Dict[str, Any]) -> Dict[str, Any]:
    """GET /account: for any verified account, with a family or not."""
    st = _state(claims)
    email = claims["email"]
    can_create = (st["state"] == "no_family" and not accounts.email_claimed(email)
                  and not accounts.email_used(email) and signup_allowed(email))
    out = {"email": email, "state": st["state"], "can_create_family": can_create}
    if st["state"] == "invited":
        out["invitation"] = _invitation_out(st)
    # Whether DELETE /account works now: for everybody but the owner of an
    # open family, without a family too (docs/delete-now.md, 2).
    from api import closing
    out["can_delete_account"] = (st["member"] is None
                                 or closing.can_delete_account(st["member"]))
    if st["state"] == "member":
        closed = closing.status(st["member"])
        if closed["closed"]:
            out["family_closed"] = closed
    return out


@lru_cache(maxsize=1)
def _zones() -> frozenset:
    return frozenset(available_timezones())


def _timezone(v: Any) -> str:
    """A zone the server knows (the phone sends its own, e.g. Europe/Dublin)."""
    if not isinstance(v, str) or v not in _zones() or v.startswith(("Etc/", "posix/", "right/")):
        raise ApiError(400, "bad_value", "timezone")
    return v


def create_family(claims: Dict[str, Any], body: Dict[str, Any],
                  me: Any) -> Dict[str, Any]:
    """
    POST /family {name, my_name, relation?, timezone}: the family and its
    owner in one transaction. A repeat by the same account answers with the
    same family (me(member) builds the /me body). More than
    accounts.FAMILIES_PER_DAY new families a day: 429 family_limit.
    """
    people._only(body, ["name", "my_name", "relation", "timezone"])
    st = _state(claims)
    if st["state"] == "member":
        # A closed family answers nothing, not even here (review 24.12).
        if accounts.family_closed(st["member"]["family_id"]) is not None:
            raise ApiError(403, "family_closed")
        return me(st["member"])
    if st["state"] == "invited":
        raise ApiError(409, "invited")
    email = claims["email"]
    if accounts.email_claimed(email) or not signup_allowed(email):
        raise ApiError(403, "signup_closed")
    if accounts.email_used(email):
        # Typed on a member's screen in some family, not invited: ask that
        # family for an invitation, or for the address to be removed.
        raise ApiError(409, "email_taken", "email")
    for k in ("name", "my_name", "timezone"):
        if k not in body:
            raise ApiError(400, "bad_value", k)
    try:
        name = people._name(body["name"])
    except ApiError:
        raise ApiError(400, "bad_value", "name")
    try:
        my_name = people._name(body["my_name"])
    except ApiError:
        raise ApiError(400, "bad_value", "my_name")
    relation: Optional[str] = body.get("relation")
    if relation is not None and relation not in people.RELATIONS["adult"]:
        raise ApiError(400, "bad_value", "relation")
    tz = _timezone(body["timezone"])
    try:
        wait = accounts.create_family(claims["sub"], email, name, tz, my_name, relation)
        if wait is not None:
            raise ApiError(429, "family_limit", retry_after=max(1, math.ceil(wait)))
    except psycopg.errors.UniqueViolation:
        # The same account at the same moment: the first request made it.
        pass
    member = accounts.member_by_uid(claims["sub"])
    if member is None:
        raise ApiError(409, "email_taken", "email")
    return me(member)
