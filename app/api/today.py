"""
GET /today: the family's day for the Home tab.

Same sources and order as the Telegram calendar and digests
(calendar_view.render_range): dated tasks incl. series, rule tasks past the
expansion window, dailies, and shifts/school. No new queries, so the app
and the bot never disagree about what is on today.

Differences from the Telegram view, on purpose:
  * the whole day, including what already started: the app picks Next
    and the countdown itself from "now";
  * done tasks are included (done = true), so the day can be ticked off.

kind:
  event  task with a clock time: can be Next, has a countdown
  task   task without a clock time (part of day or none), dailies
  block  shift, school, other busy time; never Next (owner, 23.12)

Python 3.9: no "X | Y" annotations.
"""

from datetime import date, datetime
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import calendar_view as cv
from agent import store
from db import marked_habits


def _now(tz: ZoneInfo) -> datetime:
    """Replaced in tests."""
    return datetime.now(tz)


def _hm(t: Any) -> Optional[str]:
    return t.strftime("%H:%M") if t else None


def task_item(t: Dict[str, Any], done: bool) -> Dict[str, Any]:
    members = []
    if t.get("member_id"):
        members.append({"id": t["member_id"], "name": t["member"]})
    if t.get("partner_member_id"):
        members.append({"id": t["partner_member_id"], "name": t["partner"]})
    return {
        "id": t.get("id"),
        "kind": "event" if t.get("time_start") else "task",
        "title": t["title"],
        "start": _hm(t.get("time_start")),
        "end": _hm(t.get("time_end")),
        "part_of_day": None if t.get("time_start") else t.get("daypart"),
        "members": members,
        "done": done,
        "series": bool(t.get("template_id")) or t.get("list") == "daily",
    }


def _block_item(b: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": b["id"],
        "kind": "block",
        "block_kind": b["kind"],
        # No title = the kind says it all ("work", "school").
        "title": b.get("title"),
        "start": _hm(b["time_start"]),
        "end": _hm(b["time_end"]),
        "part_of_day": None,
        "members": [{"id": b["member_id"], "name": b["member"]}],
        "done": False,
        "series": b.get("date") is None,
    }


def family_now(fam: Dict[str, Any]) -> datetime:
    """Now in the family's timezone: what "today" means for /today and marks."""
    return _now(ZoneInfo(fam["timezone"]))


def build(family_id: int) -> Dict[str, Any]:
    fam = store.family(family_id)
    now = family_now(fam)
    day: date = now.date()

    tasks = list(store.tasks_between(family_id, day, day, statuses=("pending", "done"))) + \
        cv.rule_tasks_after_window(day, day, day, family_id)
    dailies = [t for t in store.undated_tasks(family_id) if t["list"] == "daily"]
    marked = marked_habits(day, family_id)
    blocks = cv.blocks_on(day, cv.blocks_for_range(day, day, family_id))

    # (minute, blocks before tasks at the same time, id): calendar_view's order.
    rows = []
    for b in blocks:
        rows.append((cv._m(b["time_start"]), 0, b["id"], _block_item(b)))
    for t in tasks:
        rows.append((cv._minutes(t), 1, t.get("id") or 0,
                     task_item(t, t.get("status") == "done")))
    for t in dailies:
        rows.append((cv._minutes(t), 1, t["id"], task_item(t, t["id"] in marked)))
    rows.sort(key=lambda r: r[:3])

    return {
        "date": day.isoformat(),
        "now": now.replace(microsecond=0).isoformat(),
        "timezone": fam["timezone"],
        "items": [r[3] for r in rows],
    }
