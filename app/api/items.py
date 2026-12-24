"""
POST/DELETE /items/{kind}/{id}/done: tick a task or habit from the app.

The app is not linked to Telegram (owner, 23.12): nothing here sends or
edits Telegram messages. Digest keyboards are tidied by the bot itself
the next time it refreshes them.

  event, task  dated or undated task: POST = done (complete_task, as the
               ✅ button), DELETE = back to open (reopen_task). A daily
               task is a habit, whatever kind the app sent.
  habit        daily task: mark for today in the family's timezone; ?date=
               another day: future -> 400 bad_date, past -> 400 past_day.
               The task status never changes. date is ignored for other tasks.
  A dated task before today -> 400 past_day (done and undo alike).
  block        shift/school: nothing to tick -> 400 not_markable.

POST/DELETE /items/{kind}/{id}/urgent sets the urgent flag (same checks).
GET /tasks: the Tasks tab (tasks_tab).

Repeating a request is not an error: the result is the same item.
Errors: 404 not_found (unknown kind, no such item in YOUR family, or an
item the person may not see: permissions.can_see), 409 cancelled, 403
forbidden: done needs permissions.can_mark, urgent the right to change
tasks (permissions.can_edit).
"""

from datetime import date
from typing import Any, Dict, Optional

import permissions
from agent import store
from api.auth import ApiError
from api.today import family_now, task_item
from db import complete_task, marked_habits, reopen_task, set_habit_mark

KINDS = ("event", "task", "block")


def _habit_day(today: date, day: Optional[str]) -> date:
    """
    Day of a habit mark: today by default. A future day is 400 bad_date; a
    past day is 400 past_day (owner, 23.12): the past is not edited from
    the app. The bot and the agent are not limited by this.
    """
    if day is None:
        return today
    try:
        d = date.fromisoformat(day)
    except ValueError:
        raise ApiError(400, "bad_date")
    if d > today:
        raise ApiError(400, "bad_date")
    if d < today:
        raise ApiError(400, "past_day")
    return d


def _changeable(member: Dict[str, Any], kind: str, item_id: int, mark: bool) -> Dict[str, Any]:
    """The task behind /items/{kind}/{id}/..., after every check (shared by done and urgent)."""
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
    # What a child cannot see does not exist for them, also by id (A6).
    if not permissions.can_see(member, t):
        raise ApiError(404, "not_found")
    if not (permissions.can_mark(member, t) if mark else permissions.can_edit(member)):
        raise ApiError(403, "forbidden")
    return t


def _item(viewer: Dict[str, Any], item_id: int, day: Optional[date] = None) -> Dict[str, Any]:
    """The task as /today shows it: a habit's done is its mark on day."""
    fid = viewer["family_id"]
    t = store.get_task(fid, item_id)
    if t["list"] == "daily":
        d = day or family_now(store.family(fid)).date()
        return task_item(t, item_id in marked_habits(d, fid), viewer)
    return task_item(t, t["status"] == "done", viewer)


def set_done(member: Dict[str, Any], kind: str, item_id: int, on: bool,
             day: Optional[str] = None) -> Dict[str, Any]:
    t = _changeable(member, kind, item_id, mark=True)
    fid = member["family_id"]
    if t["list"] == "daily":
        d = _habit_day(family_now(store.family(fid)).date(), day)
        set_habit_mark(item_id, d, on, family_id=fid)
        return _item(member, item_id, d)
    if t["date"] is not None and t["date"] < family_now(store.family(fid)).date():
        raise ApiError(400, "past_day")
    # Both return None when there is nothing to change (already done /
    # already open): a repeat is fine, the item below shows the state.
    if on:
        complete_task(item_id, family_id=fid)
    else:
        reopen_task(item_id, family_id=fid)
    return _item(member, item_id)


def set_urgent(member: Dict[str, Any], kind: str, item_id: int, on: bool) -> Dict[str, Any]:
    """POST/DELETE /items/{kind}/{id}/urgent: same checks and rights as done."""
    _changeable(member, kind, item_id, mark=False)
    store.set_urgent(member["family_id"], item_id, on)
    return _item(member, item_id)


def tasks_tab(viewer: Dict[str, Any]) -> Dict[str, Any]:
    """
    GET /tasks: open tasks without a date (no dailies, no series), urgent
    first, then the usual order (deadline, id); and the same kind of
    tasks closed today in the family's timezone. Only what viewer may see.
    """
    family_id = viewer["family_id"]
    fam = store.family(family_id)
    now = family_now(fam)

    def plain(t: Dict[str, Any]) -> bool:
        return (t["list"] == "backlog" and not t.get("template_id")
                and permissions.can_see(viewer, t))

    todo = [t for t in store.undated_tasks(family_id) if plain(t)]
    todo.sort(key=lambda t: not t["urgent"])        # stable: keeps deadline, id
    done = [t for t in store.undated_tasks(family_id, statuses=("done",)) if plain(t)
            and t["completed_at"] and t["completed_at"].astimezone(now.tzinfo).date() == now.date()]
    return {"now": now.replace(microsecond=0).isoformat(), "timezone": fam["timezone"],
            "todo": [task_item(t, False, viewer) for t in todo],
            "done_today": [task_item(t, True, viewer) for t in done]}
