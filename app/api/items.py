"""
POST/DELETE /items/{kind}/{id}/done: tick a task or habit from the app.

The app is not linked to Telegram (owner, 23.12): nothing here sends or
edits Telegram messages. Digest keyboards are tidied by the bot itself
the next time it refreshes them.

  event, task  dated or undated task: POST = done (complete_task, as the
               ✅ button), DELETE = back to open (reopen_task). A daily
               task is a habit, whatever kind the app sent.
  habit        daily task: mark for today in the family's timezone
               (habit_marks); the task status never changes.
  block        shift/school: nothing to tick -> 400 not_markable.

Repeating a request is not an error: the result is the same item.
Errors: 404 not_found (unknown kind, no such item in YOUR family),
409 cancelled, 403 forbidden (permissions.edit_refusal, same rule as
the Telegram buttons).
"""

from typing import Any, Dict

import permissions
from agent import store
from api.auth import ApiError
from api.today import family_now, task_item
from db import complete_task, marked_habits, reopen_task, set_habit_mark

KINDS = ("event", "task", "block")


def set_done(member: Dict[str, Any], kind: str, item_id: int, on: bool) -> Dict[str, Any]:
    if kind not in KINDS:
        raise ApiError(404, "not_found")
    if kind == "block":
        raise ApiError(400, "not_markable")
    fid = member["family_id"]
    t = store.get_task(fid, item_id)
    if t is None:
        raise ApiError(404, "not_found")
    if t["status"] == "cancelled":
        raise ApiError(409, "cancelled")
    habit = t["list"] == "daily"
    if permissions.edit_refusal(member, fid, item_id if habit else None):
        raise ApiError(403, "forbidden")

    if habit:
        day = family_now(store.family(fid)).date()
        set_habit_mark(item_id, day, on, family_id=fid)
        return task_item(t, item_id in marked_habits(day, fid))

    # Both return None when there is nothing to change (already done /
    # already open): a repeat is fine, the item below shows the state.
    if on:
        complete_task(item_id, family_id=fid)
    else:
        reopen_task(item_id, family_id=fid)
    t = store.get_task(fid, item_id)
    return task_item(t, t["status"] == "done")
