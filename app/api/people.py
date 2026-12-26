"""
Settings and people: GET/PATCH /settings, GET/PATCH /me, GET/PATCH /family,
POST /family/members, PATCH /family/members/{id}, removing and restoring
a member (docs/app-signup.md, part A).

Admins (the owner and is_admin) manage people and rights; an admin
cannot change the owner's rights or email, remove the owner or take
their admin status. Rights rules: permissions.py.

App settings are personal and separate from the bot's digest and
reminder settings: nothing here changes what the bot sends. Notification
fields are only stored for now; push comes later.

Validation is here, SQL in accounts.py. Every PATCH takes only the sent
fields; an unknown field or a bad value is 400 with "field".

Python 3.9: no "X | Y" annotations.
"""

import re
from datetime import time
from typing import Any, Dict, List, Optional

import psycopg

import permissions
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
# Values of the member_role type (db/schema.sql): every one stays valid for
# who has it; only these are offered (and accepted as a new value).
ROLES = ("father", "mother", "son", "daughter", "brother", "sister", "grandparent", "other",
         "partner", "relative")
RELATIONS = {"adult": ("partner", "mother", "father", "grandparent", "relative", "other"),
             "child": ("son", "daughter", "relative", "other")}
KINDS = ("adult", "child")
# Rights of a new member, and of an adult who becomes a child (then
# can_use_app and the email stay as they were). A child starts view-only
# (docs/app-signup.md): sees the family, ticks and changes nothing.
DEFAULTS = {
    "adult": {"can_use_app": True, "can_get_reminders": True, "can_message_agent": True,
              "can_edit_tasks": True, "can_mark_done": True, "can_see_all": True},
    "child": {"can_use_app": False, "can_get_reminders": False, "can_message_agent": False,
              "can_edit_tasks": False, "can_mark_done": False, "can_see_all": True},
}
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

def member_view(m: Dict[str, Any]) -> Dict[str, Any]:
    """The member's kind, relation, admin status and rights as the app reads them."""
    admin = permissions.is_admin(m)
    return {"id": m["id"], "name": m["name"],
            # The old field, a copy of relation until the app stops reading it.
            "role": m["role"], "relation": m["role"], "kind": m["kind"], "age": m["age"],
            "is_owner": m["is_owner"], "is_admin": admin,
            # Admin rights are always on (permissions.ADMIN_RIGHTS).
            **{k: True if admin and k in permissions.ADMIN_RIGHTS else m[k] for k in accounts.RIGHTS}}


def me_view(member: Dict[str, Any]) -> Dict[str, Any]:
    fam = accounts.family(member["family_id"])
    return {
        "member": {**member_view(member), "email": member["email"]},
        "family": {"id": fam["id"], "name": fam["name"], "timezone": fam["timezone"]},
        "members": [{"id": m["id"], "name": m["name"], "role": m["role"], "relation": m["role"],
                     "kind": m["kind"], "age": m["age"]}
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


def invitation_view(inv: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """A live invitation as GET /family shows it: pending or expired (used or cancelled: null)."""
    if inv is None:
        return None
    return {"status": "expired" if inv["expired"] else "pending", "email": inv["email"],
            "sent_at": inv["created_at"].isoformat(), "expires_at": inv["expires_at"].isoformat()}


def _member_out(m: Dict[str, Any], admin_view: bool, app_ids: List[int],
                invs: Optional[Dict[int, Any]] = None,
                joined: Optional[Dict[int, str]] = None) -> Dict[str, Any]:
    out = {**member_view(m), "in_app": m["id"] in app_ids, "joined": m["id"] in app_ids,
           "in_telegram": m["telegram_user_id"] is not None, "invitation": None}
    # Emails are for the owner and admins only (owner, 23.12), the invited
    # address too, and the address the member joined with (B4: it may
    # differ from the invited one).
    if admin_view:
        out["email"] = m["email"]
        out["invitation"] = invitation_view((invs or {}).get(m["id"]))
        out["joined_email"] = (joined or {}).get(m["id"])
    return out


def family_view(member: Dict[str, Any]) -> Dict[str, Any]:
    fid = member["family_id"]
    fam = accounts.family(fid)
    app_ids = accounts.linked_members(fid)
    admin = permissions.is_admin(member)
    invs = accounts.family_invitations(fid) if admin else {}
    joined = accounts.linked_emails(fid) if admin else {}
    out = {"family": {"id": fam["id"], "name": fam["name"], "timezone": fam["timezone"]},
           "members": [_member_out(m, admin, app_ids, invs, joined)
                       for m in accounts.members(fid)]}
    if admin:
        # Who can still be brought back (POST /family/members/{id}/restore).
        out["removed"] = [{"id": m["id"], "name": m["name"], "kind": m["kind"],
                           "removed_at": m["removed_at"].isoformat(),
                           "restore_until": m["restore_until"].isoformat()}
                          for m in accounts.removed_members(fid)]
    return out


def _need_admin(member: Dict[str, Any]) -> None:
    if not permissions.is_admin(member):
        raise ApiError(403, "forbidden")


def patch_family(member: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """
    PATCH /family {name}: the owner and admins; answers as GET /family. The
    same rule for the name as in POST /family. Only the member's own
    family: its id comes from the sign-in, never from the request.
    """
    _need_admin(member)
    _only(body, ["name"])
    if "name" not in body:
        raise _bad("name")
    accounts.rename_family(member["family_id"], _name(body["name"]))
    return family_view(member)


def _target(member: Dict[str, Any], target_id: int) -> Dict[str, Any]:
    """A member of the admin's own family; any other id is 404, as if it did not exist."""
    t = next((m for m in accounts.members(member["family_id"]) if m["id"] == target_id), None)
    if t is None:
        raise ApiError(404, "not_found")
    return t


def _relation(body: Dict[str, Any], kind: str, current: Any = None) -> Any:
    """relation (or the old name role): offered for the kind, or the member's own old value, or null."""
    keys = [k for k in ("relation", "role") if k in body]
    if len(keys) == 2 and body["relation"] != body["role"]:
        raise _bad("relation")
    v = body[keys[0]]
    if v is None or v in RELATIONS[kind] or (v == current and v in ROLES):
        return v
    raise _bad(keys[0])


def _email(body: Dict[str, Any]) -> Any:
    v = body["email"]
    if v is not None and (not isinstance(v, str) or not EMAIL_RE.match(v.strip())):
        raise _bad("email")
    return v.strip() if v else None


def _age(body: Dict[str, Any]) -> Any:
    v = body["age"]
    if v is not None and (type(v) is not int or not 0 <= v <= 120):
        raise _bad("age")
    return v


def _rights(body: Dict[str, Any], kind: str, admin: bool, start: Dict[str, Any],
            owner_self: bool) -> Dict[str, Any]:
    """
    The rights after this request: start (current or defaults) with the
    sent values, checked together (docs/app-signup.md, API names).
    """
    r = dict(start)
    for k in accounts.RIGHTS:
        if k in body:
            v = _bool(body, k)
            if admin and k in permissions.ADMIN_RIGHTS and not v:
                # The owner keeps every right: without them nobody could fix
                # the family's settings. An admin's are always on.
                raise ApiError(400, "own_rights" if owner_self else "admin_rights", k)
            r[k] = v
    if admin:
        r.update({k: True for k in permissions.ADMIN_RIGHTS})
    if not r["can_see_all"]:
        if kind == "adult":
            raise _bad("can_see_all")
        # The family chat mentions everyone's plans (docs/app-signup.md, A6).
        if body.get("can_message_agent") is True:
            raise _bad("can_message_agent")
        r["can_message_agent"] = False
    return r


def _out(fid: int, mid: int) -> Dict[str, Any]:
    """One member as an admin sees it (answers of POST/PATCH and invitations)."""
    m = next(m for m in accounts.members(fid) if m["id"] == mid)
    return _member_out(m, True, accounts.linked_members(fid), accounts.family_invitations(fid),
                       accounts.linked_emails(fid))


def add_member(member: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """POST /family/members: admins only."""
    _need_admin(member)
    _only(body, ["name", "kind", "relation", "role", "email", "age", "is_admin"]
          + list(accounts.RIGHTS))
    fid = member["family_id"]
    if "name" not in body:
        raise _bad("name")
    name = _name(body["name"])
    kind = body.get("kind")
    if kind not in KINDS:
        raise _bad("kind")
    fields: Dict[str, Any] = {"kind": kind}
    if "relation" in body or "role" in body:
        fields["role"] = _relation(body, kind)
    if "email" in body:
        fields["email"] = _email(body)
    if "age" in body:
        fields["age"] = _age(body)
    admin = False
    if "is_admin" in body:
        admin = _bool(body, "is_admin")
        if admin and kind == "child":
            raise _bad("is_admin")
        fields["is_admin"] = admin
    fields.update(_rights(body, kind, admin, DEFAULTS[kind], False))
    _name_free(fid, 0, name)
    try:
        m = accounts.add_member(fid, name, fields)
    except psycopg.errors.UniqueViolation as e:
        raise ApiError(409, "email_taken" if "email" in str(e) else "name_taken",
                       "email" if "email" in str(e) else "name")
    return _out(fid, m["id"])


def patch_member(member: Dict[str, Any], target_id: int, body: Dict[str, Any]) -> Dict[str, Any]:
    """Admins: name, email, relation, kind, admin status, rights of a member of the own family."""
    _need_admin(member)
    _only(body, ["name", "email", "role", "relation", "kind", "age", "is_admin"]
          + list(accounts.RIGHTS))
    fid = member["family_id"]
    target = _target(member, target_id)
    self_edit = target["id"] == member["id"]
    owner = target["is_owner"]
    if owner and not member["is_owner"]:
        # An admin cannot change the owner's rights, email or admin status.
        for k in ["email", "is_admin", "kind"] + list(accounts.RIGHTS):
            if k in body:
                raise ApiError(403, "owner_protected", k)

    fields: Dict[str, Any] = {}
    kind = target["kind"]
    start = {k: target[k] for k in accounts.RIGHTS}
    admin = bool(target["is_admin"]) or owner
    if "kind" in body:
        if body["kind"] not in KINDS:
            raise _bad("kind")
        if owner:
            raise ApiError(400, "owner_kind", "kind")
        if body["kind"] != kind:
            kind = body["kind"]
            if kind == "child":
                # Adult -> child: no admin; a child's rights, app and email stay.
                start = {**DEFAULTS["child"], "can_use_app": target["can_use_app"]}
                admin = False
                fields["is_admin"] = False
            else:
                start["can_see_all"] = True
        fields["kind"] = kind
    if "is_admin" in body:
        v = _bool(body, "is_admin")
        if owner and not v:
            raise ApiError(400, "own_rights" if self_edit else "owner_protected", "is_admin")
        if v and kind == "child":
            raise _bad("is_admin")
        if not owner:
            # Taken away: the rights stay on and can be changed one by one.
            admin = v
            fields["is_admin"] = v
    fields.update(_rights(body, kind, admin, start, owner and self_edit))
    if "email" in body:
        if self_edit:
            # Changing it here would unlink the member's own sign-in.
            raise ApiError(400, "own_email", "email")
        fields["email"] = _email(body)
    if "relation" in body or "role" in body:
        # Only the relation: rights and ownership never follow from it.
        fields["role"] = _relation(body, kind, target["role"])
    elif "kind" in body and target["role"] and target["role"] not in RELATIONS[kind] \
            and target["role"] not in ("brother", "sister"):
        fields["role"] = None          # «son» does not fit an adult any more
    if "age" in body:
        fields["age"] = _age(body)
    name = _name(body["name"]) if "name" in body else None
    # Checked before any write: a taken name must not leave a half-done change.
    if name is not None:
        _name_free(fid, target_id, name)

    try:
        accounts.update_member(fid, target_id, fields)
    except psycopg.errors.UniqueViolation:
        raise ApiError(409, "email_taken", "email")
    if name is not None:
        _rename(fid, target_id, name)
    return _out(fid, target_id)


def _removable(member: Dict[str, Any], target_id: int) -> Dict[str, Any]:
    _need_admin(member)
    target = _target(member, target_id)
    if target["is_owner"]:
        raise ApiError(403, "owner_protected")
    if target["id"] == member["id"]:
        raise ApiError(400, "remove_self")
    return target


def removal_preview(member: Dict[str, Any], target_id: int, today: Any) -> Dict[str, Any]:
    """GET /family/members/{id}/removal: what a removal would cancel."""
    _removable(member, target_id)
    return {"member_id": target_id,
            **accounts.removal_preview(member["family_id"], target_id, today)}


def remove_member(member: Dict[str, Any], target_id: int, today: Any) -> Dict[str, Any]:
    """DELETE /family/members/{id}: hidden, restorable for accounts.RESTORE_DAYS days."""
    _removable(member, target_id)
    counts = accounts.removal_preview(member["family_id"], target_id, today)
    if accounts.remove_member(member["family_id"], target_id, member["id"], today) is None:
        raise ApiError(404, "not_found")
    return {"removed": target_id, "cancelled": counts, "restore_days": accounts.RESTORE_DAYS}


def restore_member(member: Dict[str, Any], target_id: int) -> Dict[str, Any]:
    """POST /family/members/{id}/restore: the member and what was cancelled; not the sign-in."""
    _need_admin(member)
    try:
        m = accounts.restore_member(member["family_id"], target_id)
    except psycopg.errors.UniqueViolation:
        raise ApiError(409, "name_taken", "name")
    if m is None:
        raise ApiError(404, "not_found")
    return _out(member["family_id"], target_id)
