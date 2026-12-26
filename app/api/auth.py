"""
Who is calling the API: Firebase ID token -> member of a family.

The app signs in with Firebase (email/password or Google) and sends the
ID token as "Authorization: Bearer <token>". We verify it with Google's
public keys (google-auth): no service account, no secrets on the server.

Rules, in order:
  1. No token or a bad one                 -> 401 no_token / invalid_token
  2. Email not verified by Firebase        -> 403 email_not_verified
     (anyone can register any address with a password; only a verified
     address proves it is theirs). Except an account linked by an
     invitation sent to its own address: the letter proved the mailbox
     (docs/app-signup.md, B4).
  3. No member with this uid, and no member whose address signs in by
     itself (typed before invitations) -> 403 not_invited. An address
     typed in the app needs an invitation (POST /invitations/accept).
  4. Member without can_use_app, not owner -> 403 no_app_access
     (spec: children without phones do not enter the app)
  5. The family is closed (DELETE /family) -> 403 family_closed, except
     the routes that take member_any_state

Python 3.9: no "X | Y" annotations.
"""

import threading
import time
from typing import Any, Dict, Optional, Tuple

from fastapi import Header

from api import accounts

PROJECT_ID = "ostin-27d2a"
ISSUER = "https://securetoken.google.com/" + PROJECT_ID

# Google rotates the signing keys every few hours and publishes new ones
# well before use; an hour of cache means one key fetch per hour, not per
# request.
CERTS_TTL = 3600


class ApiError(Exception):
    """Ends the request with {"error": code}. Handled in api.main."""

    def __init__(self, status: int, code: str, field: Optional[str] = None,
                 retry_after: Optional[int] = None):
        super().__init__(code)
        self.status = status
        self.code = code
        # Which request field is wrong (400 on PATCH), so the app can point at it.
        self.field = field
        # 429: seconds until the app may send again.
        self.retry_after = retry_after


class _CachingRequest:
    """google-auth transport that keeps GET responses (the key list) for CERTS_TTL.

    verify_firebase_token() downloads the keys on every call otherwise.
    """

    def __init__(self) -> None:
        import google.auth.transport.requests
        self._inner = google.auth.transport.requests.Request()
        self._cache: Dict[str, Any] = {}
        self._lock = threading.Lock()

    def __call__(self, url, method="GET", **kwargs):
        if method != "GET":
            return self._inner(url, method=method, **kwargs)
        with self._lock:
            hit = self._cache.get(url)
            if hit and hit[0] > time.monotonic():
                return hit[1]
        resp = self._inner(url, method=method, **kwargs)
        if resp.status == 200:
            with self._lock:
                self._cache[url] = (time.monotonic() + CERTS_TTL, resp)
        return resp


_request: Optional[_CachingRequest] = None


def _decode(token: str) -> Dict[str, Any]:
    """Signature, expiry and audience. Replaced in tests: needs the network."""
    global _request
    from google.oauth2 import id_token
    if _request is None:
        _request = _CachingRequest()
    return dict(id_token.verify_firebase_token(token, _request, audience=PROJECT_ID,
                                               clock_skew_in_seconds=10))


def claims(authorization: Optional[str], verified: bool = True) -> Dict[str, Any]:
    """Token claims, or ApiError. verified=False: an unverified email passes too (the caller decides)."""
    if not authorization or not authorization.startswith("Bearer "):
        raise ApiError(401, "no_token")
    token = authorization[len("Bearer "):].strip()
    if not token:
        raise ApiError(401, "no_token")
    try:
        c = _decode(token)
    except Exception:
        # Bad signature, expired, wrong audience, garbage: all the same to
        # the caller. Key download failures land here too; the app retries.
        raise ApiError(401, "invalid_token")
    # verify_firebase_token checks the audience but not the issuer.
    if c.get("iss") != ISSUER or not c.get("sub"):
        raise ApiError(401, "invalid_token")
    if not c.get("email"):
        raise ApiError(403, "email_not_verified")
    if verified and c.get("email_verified") is not True:
        raise ApiError(403, "email_not_verified")
    return c


def _proven(c: Dict[str, Any]) -> Dict[str, Any]:
    """A verified email, or the account an invitation to this address linked (B4)."""
    if c.get("email_verified") is not True and not accounts.proven(c["sub"], c["email"]):
        raise ApiError(403, "email_not_verified")
    return c


def verified_account(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """FastAPI dependency: a verified account, with a family or not (GET /account, POST /family)."""
    return _proven(claims(authorization, verified=False))


def any_account(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """FastAPI dependency: a signed-in account, email verified or not (POST /invitations/accept)."""
    return claims(authorization, verified=False)


def current_member(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """FastAPI dependency: the member behind the token."""
    return _member(_proven(claims(authorization, verified=False)))


def member_or_none(authorization: Optional[str] = Header(None)) -> Optional[Dict[str, Any]]:
    """
    FastAPI dependency for DELETE /account: the member, also of a closed
    family; None for a signed-in account without a family. Somebody who
    joined by an invitation is not "verified" for Firebase: once the
    family is deleted nothing proves the address, but there is nothing to
    protect either.
    """
    c = claims(authorization, verified=False)
    if accounts.member_by_uid(c["sub"]) is None:
        if c.get("email_verified") is not True:
            return None
        try:
            return _member(c, allow_closed=True)
        except ApiError:
            return None                 # not_invited, no_app_access: never linked
    return _member(_proven(c), allow_closed=True)


def member_and_uid(authorization: Optional[str] = Header(None)) -> Tuple[Dict[str, Any], str]:
    """FastAPI dependency: (member, Firebase uid) — for what belongs to the account (devices)."""
    c = _proven(claims(authorization, verified=False))
    return _member(c), c["sub"]


def uid_any_state(authorization: Optional[str] = Header(None)) -> Tuple[Dict[str, Any], str]:
    """(member, uid), also in a closed family: signing out must always drop the phone."""
    c = _proven(claims(authorization, verified=False))
    return _member(c, allow_closed=True), c["sub"]


def _member(c: Dict[str, Any], allow_closed: bool = False) -> Dict[str, Any]:
    uid, email = c["sub"], c["email"]
    member = accounts.member_by_uid(uid)
    # Review 23.12, finding 10: the owner may unlink this account (email
    # changed) between the lookup and the link. A known uid is only marked
    # seen, never inserted back; if the link is gone, the email decides.
    if member is not None and not accounts.touch(uid):
        member = None
    linked = member is not None
    if member is None and c.get("email_verified") is True:
        # Only an address that signs in by itself (accounts.member_by_email).
        member = accounts.member_by_email(email)
    if member is None:
        raise ApiError(403, "not_invited")
    if not (member["is_owner"] or member["can_use_app"]):
        raise ApiError(403, "no_app_access")
    # Linked only after the access check: a child without the app is never linked.
    if not linked and not accounts.link_by_email(uid, email, member["id"]):
        raise ApiError(403, "not_invited")
    # A family closed before 26.12: nothing works for anybody in it, the AI
    # included. DELETE /family now deletes at once.
    if not allow_closed and accounts.family_closed(member["family_id"]) is not None:
        raise ApiError(403, "family_closed")
    return member
