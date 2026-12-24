"""
POST /devices and DELETE /devices: the phone's Expo push token
(night 24.12, step 2; sending is app/push.py).

A token belongs to the account that registered it last: the same phone,
another person signs in, and the push goes to the new one only. It goes
with the account (migration 025, ON DELETE CASCADE): a removed member, a
changed email, a deleted account. Losing the app (can_use_app off)
removes it too (accounts.update_member).

Errors: 400 bad_token / bad_platform / bad_language (field named).
Python 3.9: no "X | Y" annotations.
"""

import re
from typing import Any, Dict

from api.auth import ApiError
from db import connect

PLATFORMS = ("ios", "android")
LANGS = ("en", "ru", "uk", "fr", "es", "de")
# ExponentPushToken[...] (or the newer ExpoPushToken[...]); nothing else is sent to Expo.
TOKEN = re.compile(r"^Expo(nent)?PushToken\[[A-Za-z0-9_\-]{10,200}\]$")
# Phones per account; the oldest go first.
MAX_PER_ACCOUNT = 10


def _account_id(uid: str) -> int:
    with connect() as c:
        row = c.execute("SELECT id FROM app_accounts WHERE firebase_uid = %s", (uid,)).fetchone()
    if row is None:
        # current_member links the account before we get here; gone meanwhile.
        raise ApiError(403, "not_invited")
    return row["id"]


def register(uid: str, body: Dict[str, Any]) -> Dict[str, Any]:
    token = body.get("token")
    if not isinstance(token, str) or not TOKEN.match(token):
        raise ApiError(400, "bad_token", "token")
    platform = body.get("platform")
    if platform not in PLATFORMS:
        raise ApiError(400, "bad_platform", "platform")
    lang = body.get("language")
    if lang is not None and lang not in LANGS:
        raise ApiError(400, "bad_language", "language")
    acc = _account_id(uid)
    with connect() as c:
        c.execute("""
            INSERT INTO devices (token, account_id, platform, language)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (token) DO UPDATE
               SET account_id = EXCLUDED.account_id, platform = EXCLUDED.platform,
                   language = EXCLUDED.language, updated_at = NOW()
        """, (token, acc, platform, lang))
        c.execute("""
            DELETE FROM devices WHERE account_id = %(a)s AND id NOT IN (
                SELECT id FROM devices WHERE account_id = %(a)s
                 ORDER BY updated_at DESC, id DESC LIMIT %(n)s)
        """, {"a": acc, "n": MAX_PER_ACCOUNT})
    return {"ok": True}


def unregister(uid: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Only a token of this account; the same answer whether it was there or not."""
    token = body.get("token")
    if not isinstance(token, str) or not token:
        raise ApiError(400, "bad_token", "token")
    with connect() as c:
        c.execute("""DELETE FROM devices d USING app_accounts a
                      WHERE d.account_id = a.id AND a.firebase_uid = %s AND d.token = %s""",
                  (uid, token))
    return {"ok": True}
