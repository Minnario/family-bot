"""
Invitations to the app (docs/app-signup.md, part B, points 1–6).

  POST   /family/members/{id}/invitation {email}  admins: send (again)
  DELETE /family/members/{id}/invitation          admins: cancel
  POST   /invitations/preview {token}             no sign-in: what it is
  POST   /invitations/accept {token} | {}         join THIS member

The token (in the letter's link only) is never stored or logged: only
its sha256. Any bad token gets the same 404 bad_invitation. An
invitation links an account to an existing member; it never creates a
person. Validation here, SQL in accounts.py, letters in mailer.py.

Python 3.9: no "X | Y" annotations.
"""

import hashlib
import logging
import math
import secrets
from typing import Any, Callable, Dict, Optional

import psycopg

import mailer
from api import accounts, people
from api.auth import ApiError

log = logging.getLogger("api.invitations")

PER_FAMILY_PER_DAY = 10
PREVIEWS_PER_HOUR = 20          # per address, without sign-in
TOKEN_MIN, TOKEN_MAX = 20, 100


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _token(body: Any) -> str:
    """The token from the body; anything odd is the same bad_invitation as a wrong one."""
    t = body.get("token") if isinstance(body, dict) else None
    if not isinstance(t, str) or not TOKEN_MIN <= len(t) <= TOKEN_MAX:
        raise ApiError(404, "bad_invitation")
    return t


def invite(member: Dict[str, Any], target_id: int, body: Dict[str, Any],
           out: Callable[[int, int], Dict[str, Any]]) -> Dict[str, Any]:
    """POST /family/members/{id}/invitation: a letter to an adult; a repeat cancels the old one."""
    people._need_admin(member)
    people._only(body, ["email"])
    fid = member["family_id"]
    target = people._target(member, target_id)
    if target["is_owner"] and not member["is_owner"]:
        raise ApiError(403, "owner_protected", "email")
    if target["kind"] != "adult":
        # A child's own sign-in opens later (legal check first).
        raise ApiError(400, "bad_value", "kind")
    if "email" not in body or body["email"] is None:
        raise ApiError(400, "bad_value", "email")
    email = people._email(body)
    if target["id"] in accounts.linked_members(fid):
        raise ApiError(409, "already_joined")
    if accounts.email_elsewhere(email, target["id"]):
        # In this family or another: nothing is moved (B2).
        raise ApiError(409, "email_taken", "email")
    sent = accounts.invites_last_day(fid)
    if sent["n"] >= PER_FAMILY_PER_DAY:
        # Early answer; the real check is under a lock in create_invitation.
        raise ApiError(429, "invite_limit", retry_after=max(1, math.ceil(sent["left_s"] or 1)))
    if not mailer.configured():
        raise ApiError(503, "mail_off")

    token = secrets.token_urlsafe(32)
    lang = accounts.settings(member["id"])["language"]
    fam = accounts.family(fid)
    letter = mailer.invitation_letter(lang, member["name"], fam["name"], target["name"],
                                      mailer.join_link(token))
    try:
        made = accounts.create_invitation(fid, target["id"], email, member["id"],
                                          token_hash(token), PER_FAMILY_PER_DAY)
    except psycopg.errors.UniqueViolation:
        raise ApiError(409, "email_taken", "email")
    if made is None:
        raise ApiError(404, "not_found")
    if "wait" in made:
        raise ApiError(429, "invite_limit", retry_after=max(1, math.ceil(made["wait"] or 1)))
    inv = made["inv"]
    # The letter only after the invitation is saved: a link in a letter
    # always leads to a row (review 24.12, invitations finding 2).
    try:
        mailer.send(email, letter)
    except mailer.MailError as exc:
        log.error("invitation to member %s not sent: %s", target["id"], exc)
        accounts.undo_invitation(fid, target["id"], inv["id"], email, made["undo"])
        raise ApiError(503, "mail_failed")
    log.info("invitation %s sent to member %s", inv["id"], target["id"])
    return out(fid, target["id"])


def cancel(member: Dict[str, Any], target_id: int,
           out: Callable[[int, int], Dict[str, Any]]) -> Dict[str, Any]:
    """DELETE /family/members/{id}/invitation: the link in the letter stops working."""
    people._need_admin(member)
    target = people._target(member, target_id)
    if target["is_owner"] and not member["is_owner"]:
        raise ApiError(403, "owner_protected")
    accounts.cancel_invitations(member["family_id"], target["id"])
    return out(member["family_id"], target["id"])


def _usable(inv: Optional[Dict[str, Any]]) -> bool:
    return (inv is not None and inv["live"] and not inv["expired"]
            and inv["member_removed"] is None and inv["family_closed_at"] is None)


def preview(body: Any, ip: str) -> Dict[str, Any]:
    """
    POST /invitations/preview: no sign-in, limited per address. Only the
    holder of a valid token learns anything, has_account included (it
    tells whether this address already has an Ostin account).
    """
    wait = accounts.preview_allowed(ip or "unknown", PREVIEWS_PER_HOUR)
    if wait is not None:
        raise ApiError(429, "rate_limited", retry_after=wait)
    inv = accounts.invitation_by_hash(token_hash(_token(body)))
    if not _usable(inv):
        raise ApiError(404, "bad_invitation")
    return {"family_name": inv["family_name"], "inviter_name": inv["inviter_name"],
            "member_name": inv["member_name"], "email": inv["email"],
            # The join page shows "Partner · Family admin" (mockup InviteActivate).
            "relation": inv["member_relation"], "is_admin": bool(inv["member_is_admin"]),
            "has_account": accounts.has_account(inv["email"])}


def accept(claims: Dict[str, Any], body: Any,
           me: Callable[[Dict[str, Any]], Dict[str, Any]]) -> Dict[str, Any]:
    """
    POST /invitations/accept {token} or {}: link this account to the
    invited member (B4). Once; a repeat by the same account answers the
    same. {} works for an account whose verified address was invited
    (state invited, B5).
    """
    if not isinstance(body, dict):
        raise ApiError(400, "bad_body")
    people._only(body, ["token"])
    uid, email = claims["sub"], claims["email"]
    verified = claims.get("email_verified") is True
    linked = accounts.member_by_uid(uid)

    if "token" in body:
        inv = accounts.invitation_by_hash(token_hash(_token(body)))
        if inv is None:
            raise ApiError(404, "bad_invitation")
        if linked is not None:
            if inv["used_by_uid"] == uid and linked["id"] == inv["member_id"]:
                return me(linked)                   # the same account again
            raise ApiError(409, "already_joined")
        if not _usable(inv):
            raise ApiError(404, "bad_invitation")
        same = email.strip().lower() == inv["email"].strip().lower()
        if not same and not verified:
            # Another address (Google, Apple): only one Firebase verified.
            raise ApiError(403, "email_not_verified")
    else:
        if linked is not None:
            return me(linked)
        if not verified:
            raise ApiError(403, "email_not_verified")
        inv = accounts.invitation_for_email(email)
        if inv is None:
            # An address that signs in by itself (typed before invitations).
            legacy = accounts.member_by_email(email)
            if legacy is None or not (legacy["is_owner"] or legacy["can_use_app"]):
                raise ApiError(404, "bad_invitation")
            if not accounts.link_by_email(uid, email, legacy["id"]):
                raise ApiError(404, "bad_invitation")
            return me(accounts.member_by_uid(uid))
        same = True

    if not inv["can_use_app"] and not inv["is_owner"]:
        raise ApiError(404, "bad_invitation")
    if accounts.email_elsewhere(email, inv["member_id"]) and not same:
        # This address belongs to someone else in some family: refused.
        raise ApiError(409, "email_taken", "email")
    why = accounts.accept_invitation(inv["id"], uid, email, by_invitation=same)
    if why is not None:
        raise ApiError(409 if why == "already_joined" else 404, why)
    log.info("invitation %s accepted", inv["id"])
    m = accounts.member_by_uid(uid)
    if m is None:
        raise ApiError(404, "bad_invitation")
    return me(m)

