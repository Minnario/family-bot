"""
Push notifications to the app (night 24.12, step 2). Run by jobs.py
every minute, only with APP_PUSH=on.

What a person gets: the same moments as the bot's reminders and digests,
by the same rules, on their own phone:
  * a reminder before an item with a clock time: the item's own list,
    else the person's app setting (items with one time), else the bot's
    rule (agent/reminders.py: the person's, the family's, the default);
  * the morning summary (the person's app setting, else the family's
    digest time) and the evening one (the family's), only if there is
    something in it;
  * one ping at the start of the afternoon and the evening for items
    without a clock time, like the bot;
  * no reminder or daypart ping in quiet hours (quiet.py: the family's
    and the person's own). Summaries come at the time the person or the
    family chose, as the bot's digests do, quiet hours or not.
    A stage that falls into them (a shift at 07:00, "an hour before" at
    06:00) comes once the evening before instead, half an hour before
    the quiet hours start (review 24.12, 11).

Who: a member with can_get_reminders and the app, notifications on in
the app, and a phone. Only own and family items (nobody named): a
person never hears about someone else's tasks or shifts. Items done or
habits ticked today get nothing.

Exactly once: each notification is a row in push_outbox with a unique
key per person, written before sending. `queued` -> `sending` (committed
before the call to Expo) -> `sent`. A row left in `sending` by a crash is
never retried (at most once); a `queued` one is sent after a restart,
unless it is more than LATE_MIN minutes late. Planning looks LATE_MIN
minutes back, so a restart within that time loses nothing.

Expo is behind one function (_post), replaced by a fake in tests.
Receipts are read RECEIPT_AFTER_MIN minutes later; a token Expo calls
DeviceNotRegistered is deleted.

Python 3.9: no "X | Y" annotations.
"""

import logging
import os
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

import quiet
from agent import reminders as R
from agent import store
from api import today as T
from db import connect, marked_habits

log = logging.getLogger("push")

EXPO_SEND = "https://exp.host/--/api/v2/push/send"
EXPO_RECEIPTS = "https://exp.host/--/api/v2/push/getReceipts"

# More than this after its time, a notification is not sent at all.
LATE_MIN = 15
# The evening-before notice: this long before the quiet hours start.
EVE_BEFORE_MIN = 30
# Expo keeps receipts about a day; they are ready within ~15 minutes.
RECEIPT_AFTER_MIN = 15
# Expo takes at most 100 messages per request and 1000 receipt ids.
BATCH = 100
RECEIPT_BATCH = 1000
# Bot's daypart pings (scheduler.DAYPART_START): not imported, scheduler
# pulls in the Telegram library.
DAYPART_START = {"afternoon": time(12, 0), "evening": time(17, 0)}

LANGS = ("en", "ru", "uk", "fr", "es", "de")


class PushError(Exception):
    """Expo did not take the request. retry: it surely never left (connect failed)."""

    def __init__(self, msg: str, retry: bool = False):
        super().__init__(msg)
        self.retry = retry


# ------------------------------------------------------------------
# Texts: short, the item's title and time. Six app languages.
# ------------------------------------------------------------------

TEXTS: Dict[str, Dict[str, str]] = {
    "en": {"now": "{time} · now", "lead": "{time} · in {dur}", "min": "{n} min", "h": "{n} h",
           "tomorrow": "Tomorrow at {time}", "today": "Today at {time}",
           "morning": "Today", "evening": "Still open today",
           "afternoon": "This afternoon", "evening_part": "This evening", "more": "+{n}",
           "work": "Work", "school": "School", "other": "Busy"},
    "ru": {"now": "{time} · сейчас", "lead": "{time} · через {dur}", "min": "{n} мин", "h": "{n} ч",
           "tomorrow": "Завтра в {time}", "today": "Сегодня в {time}",
           "morning": "Сегодня", "evening": "Не сделано сегодня",
           "afternoon": "Днём", "evening_part": "Вечером", "more": "+{n}",
           "work": "Работа", "school": "Школа", "other": "Занят"},
    "uk": {"now": "{time} · зараз", "lead": "{time} · через {dur}", "min": "{n} хв", "h": "{n} год",
           "tomorrow": "Завтра о {time}", "today": "Сьогодні о {time}",
           "morning": "Сьогодні", "evening": "Не зроблено сьогодні",
           "afternoon": "Удень", "evening_part": "Увечері", "more": "+{n}",
           "work": "Робота", "school": "Школа", "other": "Зайнятий"},
    "fr": {"now": "{time} · maintenant", "lead": "{time} · dans {dur}", "min": "{n} min",
           "h": "{n} h", "tomorrow": "Demain à {time}", "today": "Aujourd'hui à {time}",
           "morning": "Aujourd'hui", "evening": "Encore à faire aujourd'hui",
           "afternoon": "Cet après-midi", "evening_part": "Ce soir", "more": "+{n}",
           "work": "Travail", "school": "École", "other": "Occupé"},
    "es": {"now": "{time} · ahora", "lead": "{time} · en {dur}", "min": "{n} min", "h": "{n} h",
           "tomorrow": "Mañana a las {time}", "today": "Hoy a las {time}",
           "morning": "Hoy", "evening": "Pendiente hoy",
           "afternoon": "Esta tarde", "evening_part": "Esta noche", "more": "+{n}",
           "work": "Trabajo", "school": "Escuela", "other": "Ocupado"},
    "de": {"now": "{time} · jetzt", "lead": "{time} · in {dur}", "min": "{n} Min.",
           "h": "{n} Std.", "tomorrow": "Morgen um {time}", "today": "Heute um {time}",
           "morning": "Heute", "evening": "Heute noch offen",
           "afternoon": "Heute Nachmittag", "evening_part": "Heute Abend", "more": "+{n}",
           "work": "Arbeit", "school": "Schule", "other": "Beschäftigt"},
}


def _clock(hm: str, fmt: str) -> str:
    """"16:05" in the person's format: 24h as is, 12h "4:05 PM"."""
    if fmt != "12h":
        return hm
    h, m = int(hm[:2]), int(hm[3:])
    return f"{(h % 12) or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def _dur(minutes: int, tx: Dict[str, str]) -> str:
    h, m = divmod(int(minutes), 60)
    parts = ([tx["h"].format(n=h)] if h else []) + ([tx["min"].format(n=m)] if m else [])
    return " ".join(parts) or tx["min"].format(n=0)


def _name(item: Dict[str, Any], tx: Dict[str, str]) -> str:
    return item.get("title") or tx.get(item.get("block_kind") or "other", tx["other"])


def _list(items: List[Dict[str, Any]], tx: Dict[str, str], fmt: str, keep: int = 3) -> str:
    parts = [(f"{_clock(i['start'], fmt)} " if i.get("start") else "") + _name(i, tx)
             for i in items[:keep]]
    if len(items) > keep:
        parts.append(tx["more"].format(n=len(items) - keep))
    return " · ".join(parts)


def render(payload: Dict[str, Any], lang: str, fmt: str = "24h") -> Tuple[str, str]:
    """(title, body) of one notification in this language."""
    tx = TEXTS.get(lang) or TEXTS["en"]
    kind = payload["type"]
    if kind in ("reminder", "eve"):
        item = payload["item"]
        at = _clock(item["start"], fmt)
        if kind == "eve":
            body = tx["tomorrow" if payload["tomorrow"] else "today"].format(time=at)
        elif payload["lead"] == 0:
            body = tx["now"].format(time=at)
        else:
            body = tx["lead"].format(time=at, dur=_dur(payload["lead"], tx))
        return _name(item, tx), body
    title = {"morning": tx["morning"], "evening": tx["evening"],
             "afternoon": tx["afternoon"], "evening_part": tx["evening_part"]}[
        payload.get("part") or kind]
    return title, _list(payload["items"], tx, fmt)


# ------------------------------------------------------------------
# Who gets push, and their settings
# ------------------------------------------------------------------

def recipients(fid: int) -> List[Dict[str, Any]]:
    """Members who may get push now: reminders on, the app, notifications on, a phone."""
    with connect() as c:
        return c.execute("""
            SELECT m.*, (s.member_id IS NOT NULL) AS has_settings,
                   s.language AS app_language, coalesce(s.time_format, '24h') AS time_format,
                   s.reminder_leads AS app_leads, s.morning_summary_on, s.morning_summary_time
              FROM members m
              JOIN families f ON f.id = m.family_id
              LEFT JOIN app_settings s ON s.member_id = m.id
             WHERE m.family_id = %s AND m.removed_at IS NULL AND m.can_get_reminders
               AND (m.is_owner OR m.can_use_app) AND coalesce(s.notifications_on, TRUE)
               AND f.closed_at IS NULL
               AND EXISTS (SELECT 1 FROM app_accounts a JOIN devices d ON d.account_id = a.id
                            WHERE a.member_id = m.id)
             ORDER BY m.id
        """, (fid,)).fetchall()


def _families_with_devices() -> List[Dict[str, Any]]:
    with connect() as c:
        return c.execute("""
            SELECT DISTINCT f.* FROM families f
              JOIN members m ON m.family_id = f.id
              JOIN app_accounts a ON a.member_id = m.id
              JOIN devices d ON d.account_id = a.id
             WHERE f.closed_at IS NULL ORDER BY f.id
        """).fetchall()


# Sees everything in the family: the items are read once per family and
# then cut per person to own and family ones (today.days does the rest).
def _family_viewer(fid: int) -> Dict[str, Any]:
    return {"id": 0, "family_id": fid, "is_owner": True, "is_admin": True,
            "can_edit_tasks": True, "can_mark_done": True, "can_see_all": True}


def _mine(member_id: int, item: Dict[str, Any]) -> bool:
    """Own or family item: nobody named, or this person is one of its people."""
    ids = [p["id"] for p in item.get("members") or []]
    return not ids or member_id in ids


def _extra(fid: int, items: Iterable[Dict[str, Any]]) -> Dict[Tuple[str, int], Dict[str, Any]]:
    """created_at, the task's own reminder list and its person, for (task|block, id)."""
    tids = [i["id"] for i in items if i["kind"] != "block" and i.get("id")]
    bids = [i["id"] for i in items if i["kind"] == "block" and i.get("id")]
    out: Dict[Tuple[str, int], Dict[str, Any]] = {}
    with connect() as c:
        for r in c.execute("""SELECT id, created_at, reminder_leads, member_id, list FROM tasks
                               WHERE family_id = %s AND id = ANY(%s)""", (fid, tids)).fetchall():
            out[("task", r["id"])] = r
        for r in c.execute("""SELECT id, created_at, member_id FROM blocks
                               WHERE family_id = %s AND id = ANY(%s)""", (fid, bids)).fetchall():
            out[("block", r["id"])] = r
    return out


def _leads(person: Dict[str, Any], item: Dict[str, Any], extra: Dict[str, Any],
           prefs: List[Dict[str, Any]]) -> List[int]:
    """The bot's order (agent/reminders.py), with the person's app setting for one-time items."""
    if item["kind"] == "block":
        return R.leads_for(prefs, person["id"], "range")
    own = extra.get("reminder_leads")
    if own is not None:
        return sorted({int(x) for x in own}, reverse=True)
    kind = R.applies_to(item.get("end"))
    if kind == "point" and person["has_settings"] and person["app_leads"] is not None:
        return sorted({int(x) for x in person["app_leads"]}, reverse=True)
    return R.leads_for(prefs, person["id"], kind)


# ------------------------------------------------------------------
# Planning: what is due now for each person
# ------------------------------------------------------------------

Row = Dict[str, Any]


def _at(day: date, hm: str, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time(int(hm[:2]), int(hm[3:])), tzinfo=tz)


def _quiet_start(due: datetime, window: Tuple[int, int]) -> datetime:
    """When the quiet window that `due` falls in began (maybe the day before)."""
    s, e = window
    m = due.hour * 60 + due.minute
    start = datetime.combine(due.date(), time(s // 60, s % 60), tzinfo=due.tzinfo)
    if s > e and m < e:          # across midnight, after it: began yesterday
        start -= timedelta(days=1)
    return start


def _item_ref(item: Dict[str, Any], day: date) -> Dict[str, Any]:
    """What the app needs to open the item, and what the text shows."""
    return {"kind": item["kind"], "id": item["id"], "date": day.isoformat(),
            "title": item.get("title"), "block_kind": item.get("block_kind"),
            "start": item.get("start")}


def plan_family(fam: Dict[str, Any], now_utc: datetime) -> List[Row]:
    """Outbox rows due now for every person of the family who may get push."""
    fid = fam["id"]
    people = recipients(fid)
    if not people:
        return []
    tz = ZoneInfo(fam["timezone"])
    # Aware datetimes with the same tzinfo compare by wall clock in Python:
    # wrong on the night the clocks change. Every comparison below is done
    # on UTC values (review 24.12); local ones only build the times.
    now = now_utc.astimezone(timezone.utc)
    today = now_utc.astimezone(tz).date()
    back = now - timedelta(minutes=LATE_MIN)

    def utc(local: datetime) -> datetime:
        return local.astimezone(timezone.utc)

    def minute(t: datetime) -> int:
        """Minute of the day in the family's time zone (for quiet hours)."""
        loc = t.astimezone(tz)
        return loc.hour * 60 + loc.minute
    days = T.days(_family_viewer(fid), today, today + timedelta(days=1))
    day_items = [(date.fromisoformat(d["date"]), [i for i in d["items"]
                                                  if i.get("id") and not i["done"]])
                 for d in days]
    extra = _extra(fid, [i for _, items in day_items for i in items])
    prefs = store.reminder_prefs(fid)
    rows: List[Row] = []

    def add(person, key, due, payload, status="queued"):
        rows.append({"family_id": fid, "member_id": person["id"], "key": key,
                     "due_at": due, "payload": payload, "status": status})

    for person in people:
        windows = quiet.ranges(fid, person["id"])
        for day, items in day_items:
            for item in items:
                if not item.get("start") or not _mine(person["id"], item):
                    continue
                ex = extra.get(("block" if item["kind"] == "block" else "task", item["id"]))
                if ex is None:
                    continue
                start = utc(_at(day, item["start"], tz))
                created = utc(ex["created_at"])
                ref = _item_ref(item, day)
                src = "block" if item["kind"] == "block" else "task"
                base = f"{src}:{item['id']}:{day}:{item['start']}"
                stages = [(lead, start - timedelta(minutes=lead))
                          for lead in _leads(person, item, ex, prefs)]
                loud = [(lead, due) for lead, due in stages
                        if quiet.hit(minute(due), windows) is None]
                hushed = [(lead, due) for lead, due in stages if (lead, due) not in loud]
                # Regular stages: the latest one in the last LATE_MIN minutes,
                # never one from before the item existed; earlier ones in the
                # window are marked skipped so they never come after it.
                ready = sorted([(due, lead) for lead, due in loud
                                if back < due <= now and due >= created], reverse=True)
                for n, (due, lead) in enumerate(ready):
                    add(person, f"{base}:{lead}", due,
                        {"type": "reminder", "lead": lead, "item": ref},
                        "queued" if n == 0 else "skipped")
                # Stages in quiet hours: one notice the evening before.
                future = [due for _, due in hushed if due > now]
                if not future:
                    continue
                first = min(future)
                qstart = utc(_quiet_start(first.astimezone(tz), quiet.hit(minute(first), windows)))
                notice = qstart - timedelta(minutes=EVE_BEFORE_MIN)
                if any(notice <= due < start for _, due in loud):
                    continue      # a loud stage comes anyway before the item
                due = max(notice, created)
                if due <= now < qstart and now - due <= timedelta(minutes=LATE_MIN):
                    add(person, f"{base}:eve", due,
                        {"type": "eve", "tomorrow": day > due.astimezone(tz).date(), "item": ref})

        today_items = [i for i in day_items[0][1] if _mine(person["id"], i)]
        # Morning and evening summaries (the bot's digests).
        if person["has_settings"]:
            morning = person["morning_summary_time"] if person["morning_summary_on"] else None
        else:
            morning = fam["morning_digest"]
        for kind, at, items in (("morning", morning, today_items),
                                ("evening", fam["evening_digest"],
                                 [i for i in today_items if i["kind"] != "block"])):
            if at is None:
                continue
            due = utc(datetime.combine(today, at, tzinfo=tz))
            if not due <= now < due + timedelta(minutes=LATE_MIN):
                continue
            add(person, f"{kind}:{today}", due,
                {"type": kind, "items": [_item_ref(i, today) for i in items]},
                "queued" if items else "skipped")
        # Start of the afternoon and the evening: items without a clock time.
        for part, at in DAYPART_START.items():
            due = utc(datetime.combine(today, at, tzinfo=tz))
            if not due <= now < due + timedelta(minutes=LATE_MIN):
                continue
            items = [i for i in today_items if not i.get("start") and i.get("part_of_day") == part]
            if quiet.hit(at.hour * 60 + at.minute, windows) is not None:
                continue
            add(person, f"daypart:{part}:{today}", due,
                {"type": "daypart", "part": "afternoon" if part == "afternoon" else "evening_part",
                 "items": [_item_ref(i, today) for i in items]},
                "queued" if items else "skipped")
    return rows


def enqueue(rows: List[Row]) -> int:
    """Write the rows; a key already there (sent, queued or skipped) stays as it is."""
    import json
    added = 0
    with connect() as c:
        for r in rows:
            added += c.execute("""
                INSERT INTO push_outbox (family_id, member_id, key, due_at, payload, status)
                VALUES (%s, %s, %s, %s, %s::jsonb, %s)
                ON CONFLICT (member_id, key) DO NOTHING
            """, (r["family_id"], r["member_id"], r["key"], r["due_at"],
                  json.dumps(r["payload"], ensure_ascii=False), r["status"])).rowcount
    return added


# ------------------------------------------------------------------
# Sending
# ------------------------------------------------------------------

def _post(url: str, payload: Any) -> Dict[str, Any]:
    """The only call to Expo. Replaced in tests: no real push leaves a test."""
    import requests
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    token = os.environ.get("EXPO_ACCESS_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        r = requests.post(url, json=payload, headers=headers, timeout=20)
    except requests.exceptions.ConnectTimeout as exc:
        raise PushError(f"expo: {exc}", retry=True)
    except requests.exceptions.ConnectionError as exc:
        # Refused before anything was sent is safe to retry; a dropped
        # connection is not known to be either: at most once wins.
        raise PushError(f"expo: {exc}", retry="refused" in str(exc).lower())
    except requests.RequestException as exc:
        raise PushError(f"expo: {exc}")
    if r.status_code >= 500:
        raise PushError(f"expo {r.status_code}", retry=False)
    if r.status_code != 200:
        raise PushError(f"expo {r.status_code}: {r.text[:200]}")
    try:
        return r.json()
    except ValueError:
        # A 200 with an HTML page (a proxy in between): sent or not is unknown.
        raise PushError("expo: not JSON")


def _devices(member_id: int) -> List[Dict[str, Any]]:
    """The person's phones, if they may still get push (checked again at sending)."""
    with connect() as c:
        return c.execute("""
            SELECT d.token, coalesce(s.language, d.language, 'en') AS language,
                   coalesce(s.time_format, '24h') AS time_format
              FROM devices d
              JOIN app_accounts a ON a.id = d.account_id
              JOIN members m ON m.id = a.member_id
              JOIN families f ON f.id = m.family_id
              LEFT JOIN app_settings s ON s.member_id = m.id
             WHERE m.id = %s AND m.removed_at IS NULL AND m.can_get_reminders
               AND (m.is_owner OR m.can_use_app) AND coalesce(s.notifications_on, TRUE)
               AND f.closed_at IS NULL
             ORDER BY d.id
        """, (member_id,)).fetchall()


def _still_open(row: Dict[str, Any]) -> bool:
    """A queued reminder for an item done (or a habit ticked) meanwhile is not sent."""
    p = row["payload"]
    if p["type"] not in ("reminder", "eve") or p["item"]["kind"] == "block":
        return True
    item = p["item"]
    with connect() as c:
        t = c.execute("SELECT status, list FROM tasks WHERE id = %s AND family_id = %s",
                      (item["id"], row["family_id"])).fetchone()
    if t is None or t["status"] != "pending":
        return False
    if t["list"] == "daily":
        return item["id"] not in marked_habits(date.fromisoformat(item["date"]), row["family_id"])
    return True


def _claim(now_utc: datetime, limit: int = 500) -> List[Row]:
    """Queued rows due by now: too late ones -> late, the rest -> sending (committed)."""
    with connect() as c:
        rows = c.execute("""
            SELECT * FROM push_outbox WHERE status = 'queued' AND due_at <= %s
             ORDER BY due_at, id LIMIT %s FOR UPDATE SKIP LOCKED
        """, (now_utc, limit)).fetchall()
        late = [r["id"] for r in rows if now_utc - r["due_at"] > timedelta(minutes=LATE_MIN)]
        go = [r for r in rows if r["id"] not in late]
        if late:
            c.execute("UPDATE push_outbox SET status = 'late' WHERE id = ANY(%s)", (late,))
        if go:
            c.execute("UPDATE push_outbox SET status = 'sending' WHERE id = ANY(%s)",
                      ([r["id"] for r in go],))
    return go


def _finish(row_id: int, status: str) -> None:
    with connect() as c:
        c.execute("UPDATE push_outbox SET status = %s, sent_at = NOW() WHERE id = %s",
                  (status, row_id))


def _drop_tokens(tokens: Iterable[str]) -> None:
    tokens = list(tokens)
    if tokens:
        with connect() as c:
            c.execute("DELETE FROM devices WHERE token = ANY(%s)", (tokens,))
        log.info("push: %d dead tokens removed", len(tokens))


def send_due(now_utc: datetime) -> int:
    """Send what is due; returns how many notifications went out."""
    rows = _claim(now_utc)
    try:
        return _send_rows(rows)
    finally:
        # Whatever went wrong above, no claimed row stays 'sending' unless it
        # may really have reached Expo: those that never got that far are
        # 'failed' (review 24.12: one bad row lost the whole batch silently).
        if rows:
            try:
                with connect() as c:
                    c.execute("""UPDATE push_outbox SET status = 'failed'
                                  WHERE id = ANY(%s) AND status = 'sending'
                                    AND NOT (payload ? 'posted')""", ([r["id"] for r in rows],))
            except Exception:
                log.exception("push: claimed rows not closed")


def _send_rows(rows: List[Row]) -> int:
    msgs: List[Tuple[int, str, Dict[str, Any]]] = []      # (row id, token, message)
    for r in rows:
        try:
            if not _still_open(r):
                _finish(r["id"], "skipped")
                continue
            devices = _devices(r["member_id"])
            if not devices:
                _finish(r["id"], "nobody")
                continue
            p = r["payload"]
            data = {"type": p["type"]}
            if p["type"] in ("reminder", "eve"):
                data.update({"screen": "item", "item_kind": p["item"]["kind"],
                             "item_id": p["item"]["id"], "date": p["item"]["date"]})
            else:
                data.update({"screen": "today"})
            built = []
            for d in devices:
                title, body = render(p, d["language"], d["time_format"])
                built.append((r["id"], d["token"], {"to": d["token"], "title": title,
                                                    "body": body, "data": data,
                                                    "sound": "default", "priority": "high"}))
            msgs.extend(built)
        except Exception:
            log.exception("push row %s not prepared", r["id"])
            _finish(r["id"], "failed")
    ok_rows, failed_rows, retry_rows, dead = set(), set(), set(), []
    tickets: List[Tuple[str, str]] = []
    for i in range(0, len(msgs), BATCH):
        part = msgs[i:i + BATCH]
        # The rows of THIS batch, just before it goes: if the process dies
        # during the call they stay 'sending' for good (Expo may have them).
        # Rows of later batches are not marked and become 'failed' instead.
        with connect() as c:
            c.execute("""UPDATE push_outbox SET payload = payload || '{"posted": true}'::jsonb
                          WHERE id = ANY(%s)""", (sorted({rid for rid, _, _ in part}),))
        try:
            answer = _post(EXPO_SEND, [m for _, _, m in part])
            tickets_of = answer.get("data") if isinstance(answer, dict) else None
            if not isinstance(tickets_of, list) or not all(isinstance(t, dict) for t in tickets_of):
                raise PushError("expo: unexpected answer")
        except PushError as exc:
            log.warning("push: %s", exc)
            (retry_rows if exc.retry else failed_rows).update(rid for rid, _, _ in part)
            continue
        for (rid, token, _), t in zip(part, tickets_of):
            if t.get("status") == "ok":
                ok_rows.add(rid)
                if t.get("id"):
                    tickets.append((t["id"], token))
            else:
                failed_rows.add(rid)
                if (t.get("details") or {}).get("error") == "DeviceNotRegistered":
                    dead.append(token)
    with connect() as c:
        for rid in {r for r, _, _ in msgs}:
            if rid in ok_rows:
                status = "sent"
            elif rid in retry_rows and rid not in failed_rows:
                status = "queued"         # never left: the next tick tries again
            else:
                status = "failed"
            # Back to the queue: it never left, so it is not "posted" either.
            c.execute("UPDATE push_outbox SET status = %s, sent_at = CASE WHEN %s = 'sent' "
                      "THEN NOW() ELSE sent_at END, payload = CASE WHEN %s = 'queued' "
                      "THEN payload - 'posted' ELSE payload END WHERE id = %s",
                      (status, status, status, rid))
        for tid, token in tickets:
            c.execute("INSERT INTO push_tickets (ticket_id, token) VALUES (%s, %s) "
                      "ON CONFLICT DO NOTHING", (tid, token))
    _drop_tokens(dead)
    return len(ok_rows)


def read_receipts(now_utc: datetime) -> int:
    """Receipts of tickets older than RECEIPT_AFTER_MIN; dead tokens go. Returns tokens dropped."""
    with connect() as c:
        c.execute("DELETE FROM push_tickets WHERE created_at < %s",
                  (now_utc - timedelta(days=1),))
        rows = c.execute("""SELECT ticket_id, token FROM push_tickets WHERE created_at <= %s
                             ORDER BY created_at LIMIT %s""",
                         (now_utc - timedelta(minutes=RECEIPT_AFTER_MIN), RECEIPT_BATCH)).fetchall()
    if not rows:
        return 0
    try:
        answer = _post(EXPO_RECEIPTS, {"ids": [r["ticket_id"] for r in rows]})
    except PushError as exc:
        log.warning("push receipts: %s", exc)
        return 0
    got = answer.get("data") or {}
    dead = [r["token"] for r in rows
            if (got.get(r["ticket_id"]) or {}).get("status") == "error"
            and ((got[r["ticket_id"]].get("details") or {}).get("error") == "DeviceNotRegistered")]
    with connect() as c:
        # Receipts not ready yet are asked again next time (until a day old).
        c.execute("DELETE FROM push_tickets WHERE ticket_id = ANY(%s)",
                  ([r["ticket_id"] for r in rows if r["ticket_id"] in got],))
    _drop_tokens(dead)
    return len(dead)


def tick(now_utc: Optional[datetime] = None) -> int:
    """One minute of push: plan every family (one failing never stops the rest), send, receipts."""
    now_utc = now_utc or datetime.now(timezone.utc)
    for fam in _families_with_devices():
        try:
            enqueue(plan_family(fam, now_utc))
        except Exception:
            log.exception("push plan of family %s failed", fam["id"])
    sent = send_due(now_utc)
    try:
        read_receipts(now_utc)
    except Exception:
        log.exception("push receipts failed")
    return sent
