#!/usr/bin/env python3
"""
GET /calendar and habit marks on a given day.

Token check replaced, fixed "now" (Wed 23.12.2026 10:30, Europe/Dublin).

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_api_calendar.py
"""

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

url = fresh_db()

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import auth, today  # noqa: E402
from api.main import app  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(f"  {'✓' if ok else '✗'} {name}" + ("" if ok else f": {detail}"))
    if not ok:
        failures.append(name)


def sql(q, args=()):
    with psycopg.connect(url, autocommit=True) as c:
        cur = c.execute(q, args)
        return cur.fetchone() if cur.description else None


sql("UPDATE members SET email = 'vova@example.com' WHERE name = 'Вова'")
sql("UPDATE members SET email = 'anna@example.com' WHERE name = 'Anna'")
auth._decode = lambda tok: {"iss": auth.ISSUER, "sub": "uid-" + tok,
                            "email": tok + "@example.com", "email_verified": True}
today._now = lambda tz: datetime(2026, 12, 23, 10, 30, tzinfo=tz)
client = TestClient(app)
H = {"Authorization": "Bearer vova"}


def task(title, family=1, **f):
    row = {"family_id": family, "title": title, "list": "scheduled", "time_mode": "allday"}
    row.update(f)
    cols, marks = ", ".join(row), ", ".join(["%s"] * len(row))
    return sql(f"INSERT INTO tasks ({cols}) VALUES ({marks}) RETURNING id", tuple(row.values()))[0]


def cal(d1, d2, who="vova"):
    return client.get(f"/calendar?from={d1}&to={d2}", headers={"Authorization": "Bearer " + who})


def day_of(body, d):
    return next((x["items"] for x in body["days"] if x["date"] == d), None)


t_past = task("вчерашнее", date="2026-12-22", time_mode="exact", time_start="09:00",
              member_id=1, status="done")
t_today = task("сегодняшнее", date="2026-12-23", time_mode="exact", time_start="18:00",
               deadline="2026-12-24")
task("завтрашнее", date="2026-12-24", time_mode="daypart", daypart="morning", member_id=3)
habit = task("читать", list="daily", time_mode="undated", member_id=1)
task("Anna secret", family=2, date="2026-12-23", member_id=5)
sql("""INSERT INTO blocks (family_id, member_id, kind, weekdays, time_start, time_end)
       VALUES (1, 1, 'work', '{2}', '08:00', '17:00')""")           # Wednesdays
# A weekly rule with no tasks: beyond the 14-day window it shows as id null.
sql("""INSERT INTO task_templates (family_id, title, weekdays, time_mode, time_start, member_id)
       VALUES (1, 'теннис', '{2}', 'exact', '19:00', 3)""")

# Created before the tested days; the "since" rule has its own checks below.
sql("UPDATE tasks SET created_at = '2026-11-01 00:00+00'")
sql("UPDATE blocks SET created_at = '2026-11-01 00:00+00'")

print("\nAPI /calendar")

r = cal("2026-12-22", "2026-12-24")
check("три дня → 200", r.status_code == 200 and [d["date"] for d in r.json()["days"]]
      == ["2026-12-22", "2026-12-23", "2026-12-24"], f"{r.status_code} {r.text[:300]}")
body = r.json()
check("now и timezone", body.get("now") == "2026-12-23T10:30:00+00:00"
      and body.get("timezone") == "Europe/Dublin", str(body.get("now")))
d22 = [i["title"] for i in day_of(body, "2026-12-22")]
check("прошедший день виден, с выполненным делом", "вчерашнее" in d22, str(d22))
check("выполненное в прошлом: done = true",
      next(i for i in day_of(body, "2026-12-22") if i["title"] == "вчерашнее")["done"] is True)
check("ежедневные в каждом дне", all(any(i["title"] == "читать" for i in day_of(body, d))
                                     for d in ("2026-12-22", "2026-12-23", "2026-12-24")))
check("смена только по средам", [i["kind"] for i in day_of(body, "2026-12-23")].count("block") == 1
      and not any(i["kind"] == "block" for i in day_of(body, "2026-12-22")))
check("чужая семья не видна", not any(i["title"] == "Anna secret"
                                      for d in body["days"] for i in d["items"]))
check("deadline в пункте",
      next(i for i in day_of(body, "2026-12-23") if i["title"] == "сегодняшнее")["deadline"]
      == "2026-12-24")

r_today = client.get("/today", headers=H).json()
check("/today = тот же день календаря", r_today["items"] == day_of(body, "2026-12-23"),
      f"\n      today: {r_today['items']}\n      cal:   {day_of(body, '2026-12-23')}")

r = cal("2026-12-24", "2026-12-26", "anna")
check("пустые дни — с пустым списком", r.status_code == 200
      and [d["items"] for d in r.json()["days"]] == [[], [], []], r.text[:300])

r = cal("2027-01-20", "2027-01-20")
far = day_of(r.json(), "2027-01-20") or []
tennis = next((i for i in far if i["title"] == "теннис"), {})
check("серия за окном 14 дней: id null, series", tennis.get("id") is None
      and tennis.get("series") is True and tennis.get("start") == "19:00", str(far))

# --- habit marks: today only from the app (owner, 23.12)
sql("INSERT INTO habit_marks (task_id, mark_date) VALUES (%s, '2026-12-22')", (habit,))
body = cal("2026-12-22", "2026-12-23").json()
h22 = next(i for i in day_of(body, "2026-12-22") if i["title"] == "читать")
h23 = next(i for i in day_of(body, "2026-12-23") if i["title"] == "читать")
check("done привычки — по своему дню", h22["done"] is True and h23["done"] is False,
      f"{h22['done']} {h23['done']}")
r = client.post(f"/items/task/{habit}/done", headers=H)
check("без date — сегодня", r.status_code == 200 and day_of(
    cal("2026-12-23", "2026-12-23").json(), "2026-12-23")[-1]["done"] is True, r.text)
r = client.post(f"/items/task/{habit}/done?date=2026-12-23", headers=H)
check("date = сегодня — можно", r.status_code == 200 and r.json()["done"] is True, r.text)
for method in ("POST", "DELETE"):
    r = client.request(method, f"/items/task/{habit}/done?date=2026-12-22", headers=H)
    check(f"{method} привычки за вчера → 400 past_day",
          r.status_code == 400 and r.json() == {"error": "past_day"}, f"{r.status_code} {r.text}")
check("вчерашняя отметка не тронута",
      sql("SELECT count(*) FROM habit_marks WHERE task_id = %s AND mark_date = '2026-12-22'",
          (habit,))[0] == 1)
for method in ("POST", "DELETE"):
    r = client.request(method, f"/items/event/{t_past}/done", headers=H)
    check(f"{method} дела со вчерашней датой → 400 past_day",
          r.status_code == 400 and r.json() == {"error": "past_day"}, f"{r.status_code} {r.text}")
check("вчерашнее дело осталось выполненным",
      sql("SELECT status::text FROM tasks WHERE id = %s", (t_past,))[0] == "done")
r = client.post(f"/items/task/{habit}/done?date=2026-12-24", headers=H)
check("будущий день → 400 bad_date", r.status_code == 400 and r.json() == {"error": "bad_date"},
      f"{r.status_code} {r.text}")
r = client.post(f"/items/task/{habit}/done?date=24.12", headers=H)
check("плохая дата → 400", r.status_code == 400, f"{r.status_code} {r.text}")
r = client.post(f"/items/event/{t_today}/done?date=2026-12-01", headers=H)
check("date у обычного дела не мешает", r.status_code == 200 and r.json()["done"] is True, r.text)

# --- the past: min_date, and dailies / weekday blocks only since creation
body = cal("2026-08-25", "2026-09-02").json()
check("min_date = 1-е число три месяца назад", body.get("min_date") == "2026-09-01", str(body.get("min_date")))
check("/today тоже отдаёт min_date",
      client.get("/today", headers=H).json().get("min_date") == "2026-09-01")
old = [d for d in body["days"] if d["date"] < "2026-09-01"]
check("дни до min_date пустые", old and all(d["items"] == [] for d in old), str(old)[:200])
# Created 23.12 06:00 UTC: Dublin (UTC in winter) and Tokyo both say 23.12.
sql("UPDATE tasks SET created_at = '2026-12-23 06:00+00' WHERE id = %s", (habit,))
sql("UPDATE blocks SET created_at = '2026-12-23 08:00+00' WHERE kind = 'work'")
body = cal("2026-12-16", "2026-12-23").json()
has = {d["date"]: [i["title"] for i in d["items"]] for d in body["days"]}
check("привычка — с дня создания",
      "читать" not in has["2026-12-22"] and "читать" in has["2026-12-23"], str(has))
blk = {d["date"]: [i["kind"] for i in d["items"]].count("block") for d in body["days"]}
check("блок по дням недели — с дня создания", blk["2026-12-16"] == 0 and blk["2026-12-23"] == 1,
      str(blk))
# 22.12 23:30 UTC is still 22.12 in Dublin, but already 23.12 in Tokyo.
sql("UPDATE tasks SET created_at = '2026-12-22 23:30+00' WHERE id = %s", (habit,))
in_dublin = [i["title"] for i in day_of(cal("2026-12-22", "2026-12-22").json(), "2026-12-22")]
sql("UPDATE families SET timezone = 'Asia/Tokyo' WHERE id = 1")
in_tokyo = [i["title"] for i in day_of(cal("2026-12-22", "2026-12-22").json(), "2026-12-22")]
check("день создания — по времени семьи", "читать" in in_dublin and "читать" not in in_tokyo,
      f"Dublin {in_dublin}, Tokyo {in_tokyo}")
sql("UPDATE families SET timezone = 'Europe/Dublin' WHERE id = 1")

# --- bad ranges
for name, q in [("62 дня можно", "from=2026-12-01&to=2027-01-31")]:
    r = client.get("/calendar?" + q, headers=H)
    check(name, r.status_code == 200 and len(r.json()["days"]) == 62, f"{r.status_code}")
for name, q in [("63 дня → 400", "from=2026-12-01&to=2027-02-01"),
                ("from > to → 400", "from=2026-12-24&to=2026-12-22"),
                ("плохой формат → 400", "from=22.12.2026&to=2026-12-24"),
                ("без дат → 400", "")]:
    r = client.get("/calendar?" + q, headers=H)
    check(name, r.status_code == 400 and r.json() == {"error": "bad_range"},
          f"{r.status_code} {r.text}")
r = client.get("/calendar?from=2026-12-22&to=2026-12-24")
check("без токена → 401", r.status_code == 401)

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
