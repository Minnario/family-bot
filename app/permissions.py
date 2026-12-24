"""
Who may see, tick and change what. Shared by the Telegram buttons
(bot.py), the app API (api/items.py, api/today.py) and the agent, so all
follow one rule. Knows nothing about Telegram or HTTP.

Rights (docs/app-signup.md, part A):
  * Owner and admins: everything inside the family. Their app, chat,
    change, tick and see-all rights are always on (ADMIN_RIGHTS); only
    reminders stay a personal choice.
  * can_edit_tasks: change and tick any task of the family.
  * can_mark_done without can_edit_tasks: tick own and family items only,
    never someone else's (an adult like a child, owner 24.12).
  * can_see_all off (children only): the person sees only own and family
    items; what they cannot see they cannot tick or change either.

edit_refusal() is the Telegram buttons' rule and keeps the bot as it was
(owner, 24.12: no new rules in the bot): admins count as owners, and a
habit tick needs can_mark_done, which migration 022 gave to everyone who
could tick before (can_edit_tasks OR can_use_app).

Returns reason codes, never text: the bot words them in Russian, the API
sends them as error codes.
"""

from typing import Any, Dict, Optional

from db import get_task

# Reason codes.
NOT_MEMBER = "not_member"          # nobody behind this user yet
OTHER_FAMILY = "other_family"      # member of another family
HABIT_NOT_FOUND = "habit_not_found"
NO_HABIT_ACCESS = "no_habit_access"  # own habit, but no right to tick
OTHERS_HABIT = "others_habit"      # someone else's habit, no can_edit_tasks
NO_EDIT = "no_edit"                # task change without can_edit_tasks

# Always on for the owner and admins (owner, 24.12).
ADMIN_RIGHTS = ("can_use_app", "can_message_agent", "can_edit_tasks", "can_mark_done",
                "can_see_all")


def is_admin(member: Dict[str, Any]) -> bool:
    return bool(member["is_owner"] or member.get("is_admin"))


def can_edit(member: Dict[str, Any]) -> bool:
    """Change any task of the family."""
    return is_admin(member) or bool(member["can_edit_tasks"])


def sees_all(member: Dict[str, Any]) -> bool:
    return is_admin(member) or bool(member.get("can_see_all", True))


def _people(item: Dict[str, Any]):
    return {x for x in (item.get("member_id"), item.get("partner_member_id")) if x}


def is_own_or_family(member: Dict[str, Any], item: Dict[str, Any]) -> bool:
    """A family item (nobody named), or the member is one of its people."""
    people = _people(item)
    return not people or member["id"] in people


def can_see(member: Dict[str, Any], item: Dict[str, Any], block: bool = False) -> bool:
    """
    Task or block (block=True) row with member_id (and partner_member_id).
    A block always has a person: with can_see_all off only one's own.
    """
    if sees_all(member):
        return True
    if block:
        return item.get("member_id") == member["id"]
    return is_own_or_family(member, item)


def can_mark(member: Dict[str, Any], item: Dict[str, Any], block: bool = False) -> bool:
    """Tick this task or habit (a block has nothing to tick)."""
    if block or not can_see(member, item):
        return False
    if can_edit(member):
        return True
    return bool(member.get("can_mark_done")) and is_own_or_family(member, item)


def edit_refusal(member: Optional[Dict[str, Any]], family_id: int,
                 habit_id: Optional[int] = None) -> Optional[str]:
    """Telegram buttons: why this member may not change the task (or mark the habit), or None."""
    if member is None:
        return NOT_MEMBER
    if member["family_id"] != family_id:
        return OTHER_FAMILY
    if can_edit(member):
        return None
    if habit_id is not None:
        habit = get_task(habit_id, family_id=family_id)
        if habit is None:
            return HABIT_NOT_FOUND
        if habit["member_id"] in (None, member["id"]):
            return None if member.get("can_mark_done") else NO_HABIT_ACCESS
        return OTHERS_HABIT
    return NO_EDIT
