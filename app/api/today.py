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

Who asks matters (docs/app-signup.md, A6): every item has can_mark for
that person (permissions.can_mark), and a child with can_see_all off gets
only own and family items: other people's tasks, shifts and busy times
are left out completely, with no "something hidden" mark.

Python 3.9: no "X | Y" annotations.
"""

from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import calendar_view as cv
import permissions
from agent import store
from db import marked_habits


def _now(tz: ZoneInfo) -> datetime:
    """Replaced in tests."""
    return datetime.now(tz)


def _hm(t: Any) -> Optional[str]:
    return t.strftime("%H:%M") if t else None


def task_item(t: Dict[str, Any], done: bool, viewer: Dict[str, Any]) -> Dict[str, Any]:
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
        "can_mark": permissions.can_mark(viewer, t),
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
        "can_mark": False,
    }


def family_now(fam: Dict[str, Any]) -> datetime:
    """Now in the family's timezone: what "today" means for /today and marks."""
    return _now(ZoneInfo(fam["timezone"]))


def min_date(today: date) -> date:
    """
    First day the app shows: the 1st of the month three months back
    (23.12.2026 -> 2026-09-01). Earlier days come back empty (owner, 23.12:
    the calendar was full of dailies back to 2025, before the app existed).
    """
    m = today.month - 3
    return date(today.year + (m <= 0) * -1, m + 12 if m <= 0 else m, 1)


def _since(row: Dict[str, Any], tz: ZoneInfo) -> date:
    """Day a daily or a weekday block was created, in the family's timezone."""
    return row["created_at"].astimezone(tz).date()


def days(viewer: Dict[str, Any], d1: date, d2: date) -> List[Dict[str, Any]]:
    """[{date, items}] for every day d1..d2, empty days included, as `viewer` may see them."""
    family_id = viewer["family_id"]
    fam = store.family(family_id)
    tz = ZoneInfo(fam["timezone"])
    today = family_now(fam).date()
    first = min_date(today)
    tasks = list(store.tasks_between(family_id, d1, d2, statuses=("pending", "done"))) + \
        cv.rule_tasks_after_window(d1, d2, today, family_id)
    dailies = [t for t in store.undated_tasks(family_id) if t["list"] == "daily"]
    blocks = cv.blocks_for_range(d1, d2, family_id)
    if not permissions.sees_all(viewer):
        tasks = [t for t in tasks if permissions.can_see(viewer, t)]
        dailies = [t for t in dailies if permissions.can_see(viewer, t)]
        blocks = [b for b in blocks if permissions.can_see(viewer, b, block=True)]

    out = []
    d = d1
    while d <= d2:
        if d < first:
            out.append({"date": d.isoformat(), "items": []})
            d += timedelta(days=1)
            continue
        # Dailies and weekday blocks (school, sleep) only from the day they
        # were created; done of a daily = marked on THAT day.
        day_dailies = [t for t in dailies if _since(t, tz) <= d]
        marked = marked_habits(d, family_id) if day_dailies else frozenset()
        # (minute, blocks before tasks at the same time, id): calendar_view's order.
        rows = []
        for b in cv.blocks_on(d, blocks):
            if b["date"] is None and _since(b, tz) > d:
                continue
            rows.append((cv._m(b["time_start"]), 0, b["id"], _block_item(b)))
        for t in tasks:
            if t["date"] == d:
                rows.append((cv._minutes(t), 1, t.get("id") or 0,
                             task_item(t, t.get("status") == "done", viewer)))
        for t in day_dailies:
            rows.append((cv._minutes(t), 1, t["id"], task_item(t, t["id"] in marked, viewer)))
        rows.sort(key=lambda r: r[:3])
        out.append({"date": d.isoformat(), "items": [r[3] for r in rows]})
        d += timedelta(days=1)
    return out


def head(family_id: int) -> Tuple[Dict[str, Any], date]:
    """now, timezone (the app counts Next and the countdown from them),
    min_date (the first day with content), and today."""
    fam = store.family(family_id)
    now = family_now(fam)
    return {"now": now.replace(microsecond=0).isoformat(), "timezone": fam["timezone"],
            "min_date": min_date(now.date()).isoformat()}, now.date()


def build(viewer: Dict[str, Any]) -> Dict[str, Any]:
    h, day = head(viewer["family_id"])
    return {"date": day.isoformat(), **h, "items": days(viewer, day, day)[0]["items"]}


MAX_DAYS = 62


def two_years_ahead(today: date) -> date:
    """The last day /calendar may show; 29 February falls back to the 28th."""
    try:
        return today.replace(year=today.year + 2)
    except ValueError:
        return today.replace(year=today.year + 2, day=28)


def calendar(viewer: Dict[str, Any], d_from: Optional[str], d_to: Optional[str]) -> Dict[str, Any]:
    """GET /calendar: both dates included, at most MAX_DAYS days."""
    from api.auth import ApiError
    try:
        d1, d2 = date.fromisoformat(d_from), date.fromisoformat(d_to)
    except (TypeError, ValueError):
        raise ApiError(400, "bad_range")
    if d2 < d1 or (d2 - d1).days + 1 > MAX_DAYS:
        raise ApiError(400, "bad_range")
    h, today = head(viewer["family_id"])
    # Review 23.12, finding 11: a range near 9999-12-31 overflowed (500).
    if d2 > two_years_ahead(today):
        raise ApiError(400, "bad_range")
    return {**h, "days": days(viewer, d1, d2)}
