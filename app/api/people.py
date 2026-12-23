"""
Settings and people: GET/PATCH /settings, GET/PATCH /me, GET /family,
PATCH /family/members/{id}.

App settings are personal and separate from the bot's digest and
reminder settings: nothing here changes what the bot sends. Notification
fields are only stored for now; push comes later.

Validation is here, SQL in accounts.py. Every PATCH takes only the sent
fields; an unknown field or a bad value is 400 with "field".

Python 3.9: no "X | Y" annotations.
"""

import re
from datetime import time
from typing import Any, Dict, List

import psycopg

from api import accounts
from api.auth import ApiError

CHOICES = {
    "language": ("en", "ru", "uk", "fr", "es", "de"),
    "theme": ("ostin", "sky", "matcha", "lilac", "mono", "latte"),
    "week_start": ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"),
    "time_format": ("24h", "12h"),
}
FLAGS = ("notifications_on", "morning_summary_on")
# The bot's allowed reminder leads (reminder_prefs, tools.reminders).
LEADS = (0, 5, 10, 15, 20, 30, 45, 60, 90, 120, 180)
NAME_MAX = 40
# Values of the member_role type (db/schema.sql).
ROLES = ("father", "mother", "son", "daughter", "brother", "sister", "grandparent", "other")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _bad(field: str) -> ApiError:
    return ApiError(400, "bad_value", field)


def _only(body: Dict[str, Any], allowed: List[str]) -> None:
    if not isinstance(body, dict):
        raise ApiError(400, "bad_body")
    for k in body:
        if k not in allowed:
            raise ApiError(400, "unknown_field", k)


def _bool(body: Dict[str, Any], k: str) -> bool:
    if not isinstance(body[k], bool):
        raise _bad(k)
    return body[k]


NAME_MARKS = " -'’."


def _name(v: Any) -> str:
    """
    Letters, digits, space, hyphen, apostrophe, dot; at least one letter.
    Review 23.12, finding 4: "[" or a line break in a name broke the
    "[Name, time]" stamp the agent reads.
    """
    if not isinstance(v, str):
        raise _bad("name")
    v = v.strip()
    if (not v or not any(ch.isalpha() for ch in v)
            or not all(ch.isalnum() or ch in NAME_MARKS for ch in v)):
        raise _bad("name")
    v = " ".join(x for x in v.split(" ") if x)     # repeated spaces fold; a line break is refused above
    if len(v) > NAME_MAX:
        raise _bad("name")
    return v


def _name_free(fid: int, member_id: int, name: str) -> None:
    """
    409 name_taken if another member is called so, by name or alias, case
    ignored: the agent finds people the same way (tools._member), so
    "вова" for Gleb would send Vova's tasks to Gleb (finding 4). The
    member's own old names (aliases) stay theirs.
    """
    key = name.casefold()
    for m in accounts.members(fid):
        if m["id"] != member_id and key in {x.casefold() for x in [m["name"], *(m["aliases"] or [])]}:
            raise ApiError(409, "name_taken", "name")


# ------------------------------------------------------------------
# Settings
# ------------------------------------------------------------------

def _settings_out(row: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: row[k] for k in accounts.SETTINGS_COLS}
    out["reminder_leads"] = list(row["reminder_leads"])
    out["morning_summary_time"] = row["morning_summary_time"].strftime("%H:%M")
    return out


def get_settings(member: Dict[str, Any]) -> Dict[str, Any]:
    return _settings_out(accounts.settings(member["id"]))


def patch_settings(member: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    _only(body, list(accounts.SETTINGS_COLS))
    fields: Dict[str, Any] = {}
    for k, v in body.items():
        if k == "language" and v is None:
            fields[k] = None            # back to the phone's language
        elif k in CHOICES:
            if v not in CHOICES[k]:
                raise _bad(k)
            fields[k] = v
        elif k in FLAGS:
            fields[k] = _bool(body, k)
        elif k == "reminder_leads":
            if (not isinstance(v, list) or any(type(x) is not int or x not in LEADS for x in v)
                    or len(set(v)) != len(v)):
                raise _bad(k)
            fields[k] = sorted(v, reverse=True)
        elif k == "morning_summary_time":
            if not isinstance(v, str) or not re.fullmatch(r"\d{2}:\d{2}", v):
                raise _bad(k)
            try:
                fields[k] = time(int(v[:2]), int(v[3:]))
            except ValueError:
                raise _bad(k)
    return _settings_out(accounts.save_settings(member["id"], fields))


# ------------------------------------------------------------------
# Me and the family
# ------------------------------------------------------------------

def me_view(member: Dict[str, Any]) -> Dict[str, Any]:
    fam = accounts.family(member["family_id"])
    return {
        "member": {"id": member["id"], "name": member["name"], "role": member["role"],
                   "is_owner": member["is_owner"], "email": member["email"]},
        "family": {"id": fam["id"], "name": fam["name"], "timezone": fam["timezone"]},
        "members": [{"id": m["id"], "name": m["name"], "role": m["role"], "age": m["age"]}
                    for m in accounts.members(member["family_id"])],
    }


def _rename(fid: int, mid: int, name: str) -> Dict[str, Any]:
    try:
        return accounts.rename_member(fid, mid, name)
    except psycopg.errors.UniqueViolation:
        raise ApiError(409, "name_taken", "name")


def patch_me(member: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    _only(body, ["name"])
    if "name" in body:
        name = _name(body["name"])
        _name_free(member["family_id"], member["id"], name)
        member = _rename(member["family_id"], member["id"], name)
    return me_view(member)


def _member_out(m: Dict[str, Any], owner_view: bool, app_ids: List[int]) -> Dict[str, Any]:
    out = {"id": m["id"], "name": m["name"], "role": m["role"], "age": m["age"],
           "is_owner": m["is_owner"],
           **{k: m[k] for k in accounts.RIGHTS},
           "in_app": m["id"] in app_ids,
           "in_telegram": m["telegram_user_id"] is not None}
    # Emails are the owner's business only (owner, 23.12).
    if owner_view:
        out["email"] = m["email"]
    return out


def family_view(member: Dict[str, Any]) -> Dict[str, Any]:
    fid = member["family_id"]
    fam = accounts.family(fid)
    app_ids = accounts.linked_members(fid)
    return {"family": {"id": fam["id"], "name": fam["name"], "timezone": fam["timezone"]},
            "members": [_member_out(m, member["is_owner"], app_ids)
                        for m in accounts.members(fid)]}


def patch_member(member: Dict[str, Any], target_id: int, body: Dict[str, Any]) -> Dict[str, Any]:
    """Owner only: name, email, role, rights of any member of the own family."""
    if not member["is_owner"]:
        raise ApiError(403, "forbidden")
    _only(body, ["name", "email", "role"] + list(accounts.RIGHTS))
    fid = member["family_id"]
    target = next((m for m in accounts.members(fid) if m["id"] == target_id), None)
    if target is None:
        raise ApiError(404, "not_found")
    self_edit = target["id"] == member["id"]

    fields: Dict[str, Any] = {}
    for k in accounts.RIGHTS:
        if k in body:
            fields[k] = _bool(body, k)
            # The owner keeps every right: without them nobody could fix
            # the family's settings.
            if self_edit and not fields[k]:
                raise ApiError(400, "own_rights", k)
    if "email" in body:
        if self_edit:
            # Changing it here would unlink the owner's own sign-in.
            raise ApiError(400, "own_email", "email")
        v = body["email"]
        if v is not None and (not isinstance(v, str) or not EMAIL_RE.match(v.strip())):
            raise _bad("email")
        fields["email"] = v.strip() if v else None
    if "role" in body:
        # Only the family relation: rights and ownership never follow from it.
        # The owner may change their own role too.
        if body["role"] not in ROLES:
            raise _bad("role")
        fields["role"] = body["role"]
    name = _name(body["name"]) if "name" in body else None
    # Checked before any write: a taken name must not leave a half-done change.
    if name is not None:
        _name_free(fid, target_id, name)

    try:
        if fields:
            accounts.update_member(fid, target_id, fields)
    except psycopg.errors.UniqueViolation:
        raise ApiError(409, "email_taken", "email")
    if name is not None:
        _rename(fid, target_id, name)
    m = next(m for m in accounts.members(fid) if m["id"] == target_id)
    return _member_out(m, True, accounts.linked_members(fid))
