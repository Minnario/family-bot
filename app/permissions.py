"""
Who may close tasks and mark habits. Shared by the Telegram buttons
(bot.py) and the app API (api/items.py), so both follow one rule.

Spec, «Семья»: «Менять и удалять дела — только взрослые». Owner or
can_edit_tasks may change any task of the family.

Habit marks are softer (Vova, 18.12): your own habit and a family habit
(no person) — any member with can_use_app; someone else's habit — only
with can_edit_tasks, like every other change.

Returns a reason code, never text: the bot words it in Russian, the API
sends it as an error code. Knows nothing about Telegram or HTTP.
"""

from typing import Any, Dict, Optional

from db import get_task

# Reason codes.
NOT_MEMBER = "not_member"          # nobody behind this user yet
OTHER_FAMILY = "other_family"      # member of another family
HABIT_NOT_FOUND = "habit_not_found"
NO_HABIT_ACCESS = "no_habit_access"  # own habit, but no can_use_app
OTHERS_HABIT = "others_habit"      # someone else's habit, no can_edit_tasks
NO_EDIT = "no_edit"                # task change without can_edit_tasks


def edit_refusal(member: Optional[Dict[str, Any]], family_id: int,
                 habit_id: Optional[int] = None) -> Optional[str]:
    """Why this member may not change the task (or mark the habit), or None."""
    if member is None:
        return NOT_MEMBER
    if member["family_id"] != family_id:
        return OTHER_FAMILY
    if member["is_owner"] or member["can_edit_tasks"]:
        return None
    if habit_id is not None:
        habit = get_task(habit_id, family_id=family_id)
        if habit is None:
            return HABIT_NOT_FOUND
        if habit["member_id"] in (None, member["id"]):
            return None if member["can_use_app"] else NO_HABIT_ACCESS
        return OTHERS_HABIT
    return NO_EDIT
