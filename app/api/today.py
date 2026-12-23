"""
GET /today and GET /calendar: the family's days for the app.

/today is the calendar of one day: one builder (days()), so the Home tab
and the Calendar tab cannot disagree (owner, 23.12).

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

from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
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
        "deadline": t["deadline"].isoformat() if t.get("deadline") else None,
        "urgent": bool(t.get("urgent")),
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
        "deadline": None,
        "urgent": False,
    }


def family_now(fam: Dict[str, Any]) -> datetime:
    """Now in the family's timezone: what "today" means for /today and marks."""
    return _now(ZoneInfo(fam["timezone"]))


def days(family_id: int, d1: date, d2: date) -> List[Dict[str, Any]]:
    """[{date, items}] for every day d1..d2, empty days included."""
    today = family_now(store.family(family_id)).date()
    tasks = list(store.tasks_between(family_id, d1, d2, statuses=("pending", "done"))) + \
        cv.rule_tasks_after_window(d1, d2, today, family_id)
    dailies = [t for t in store.undated_tasks(family_id) if t["list"] == "daily"]
    blocks = cv.blocks_for_range(d1, d2, family_id)

    out = []
    d = d1
    while d <= d2:
        # Dailies are on every day; done = marked on THAT day.
        marked = marked_habits(d, family_id) if dailies else frozenset()
        # (minute, blocks before tasks at the same time, id): calendar_view's order.
        rows = []
        for b in cv.blocks_on(d, blocks):
            rows.append((cv._m(b["time_start"]), 0, b["id"], _block_item(b)))
        for t in tasks:
            if t["date"] == d:
                rows.append((cv._minutes(t), 1, t.get("id") or 0,
                             task_item(t, t.get("status") == "done")))
        for t in dailies:
            rows.append((cv._minutes(t), 1, t["id"], task_item(t, t["id"] in marked)))
        rows.sort(key=lambda r: r[:3])
        out.append({"date": d.isoformat(), "items": [r[3] for r in rows]})
        d += timedelta(days=1)
    return out


def head(family_id: int) -> Tuple[Dict[str, Any], date]:
    """now and timezone (the app counts Next and the countdown from them), and today."""
    fam = store.family(family_id)
    now = family_now(fam)
    return {"now": now.replace(microsecond=0).isoformat(), "timezone": fam["timezone"]}, now.date()


def build(family_id: int) -> Dict[str, Any]:
    h, day = head(family_id)
    return {"date": day.isoformat(), **h, "items": days(family_id, day, day)[0]["items"]}


MAX_DAYS = 62


def calendar(family_id: int, d_from: Optional[str], d_to: Optional[str]) -> Dict[str, Any]:
    """GET /calendar: both dates included, at most MAX_DAYS days."""
    from api.auth import ApiError
    try:
        d1, d2 = date.fromisoformat(d_from), date.fromisoformat(d_to)
    except (TypeError, ValueError):
        raise ApiError(400, "bad_range")
    if d2 < d1 or (d2 - d1).days + 1 > MAX_DAYS:
        raise ApiError(400, "bad_range")
    h, _ = head(family_id)
    return {**h, "days": days(family_id, d1, d2)}
