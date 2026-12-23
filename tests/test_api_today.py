#!/usr/bin/env python3
"""
GET /today: the family's day for the Home tab.

Fixed "now" (Wed 23.12.2026 10:30, Europe/Dublin), token check replaced,
so no network and no dependence on the real clock.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_api_today.py
"""

import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

url = fresh_db()

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import auth, today  # noqa: E402
from api.main import app  # noqa: E402

DAY = "2026-12-23"  # Wednesday, weekday 2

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

CLAIMS = {
    "vova": {"iss": auth.ISSUER, "sub": "uid-vova", "email": "vova@example.com",
             "email_verified": True},
    "anna": {"iss": auth.ISSUER, "sub": "uid-anna", "email": "anna@example.com",
             "email_verified": True},
}
auth._decode = lambda tok: dict(CLAIMS[tok])
today._now = lambda tz: datetime(2026, 12, 23, 10, 30, 15, tzinfo=tz)
client = TestClient(app)


def get(who):
    return client.get("/today", headers={"Authorization": "Bearer " + who})


print("\nAPI /today")

r = client.get("/today")
check("без токена → 401", r.status_code == 401 and r.json() == {"error": "no_token"},
      f"{r.status_code} {r.text}")

r = get("anna")
check("пустой день → 200, пустой список", r.status_code == 200 and r.json()["items"] == [],
      f"{r.status_code} {r.text}")
body = r.json()
check("now в таймзоне семьи", body.get("now") == "2026-12-23T10:30:15+00:00", str(body.get("now")))
check("дата сегодня", body.get("date") == DAY, str(body.get("date")))

# --- Family 1: Вова=1, Саша=2, Сева=3, Глеб=4. Anna=5 in family 2.
tpl = sql("""INSERT INTO task_templates (family_id, title, weekdays, time_mode, time_start, time_end,
                                         member_id)
             VALUES (1, 'бассейн', '{2}', 'range', '09:00', '10:00', 3) RETURNING id""")[0]


def task(title, **f):
    row = {"family_id": 1, "title": title, "list": "scheduled", "date": DAY,
           "time_mode": "allday"}
    row.update(f)
    cols = ", ".join(row)
    marks = ", ".join(["%s"] * len(row))
    return sql(f"INSERT INTO tasks ({cols}) VALUES ({marks}) RETURNING id", tuple(row.values()))[0]


t_gym = task("зарядка", time_mode="exact", time_start="07:00", member_id=1, status="done")
t_pool = task("бассейн", time_mode="range", time_start="09:00", time_end="10:00",
              member_id=3, partner_member_id=1, template_id=tpl)
t_meet = task("встреча", time_mode="exact", time_start="18:00")
t_teeth = task("чистить зубы", time_mode="daypart", daypart="evening", member_id=4)
t_bread = task("купить хлеб")
task("отменённое", time_mode="exact", time_start="12:00", status="cancelled")
task("завтрашнее", date="2026-12-24")
t_read = task("читать", list="daily", date=None, time_mode="undated", member_id=3)
t_vit = task("витамины", list="daily", date=None, time_mode="daypart", daypart="morning")
sql("INSERT INTO habit_marks (task_id, mark_date) VALUES (%s, %s)", (t_read, DAY))

b_work = sql("""INSERT INTO blocks (family_id, member_id, kind, weekdays, time_start, time_end)
                VALUES (1, 1, 'work', '{2}', '08:00', '17:00') RETURNING id""")[0]
b_school = sql("""INSERT INTO blocks (family_id, member_id, kind, title, date, time_start, time_end)
                  VALUES (1, 3, 'school', 'Школа', %s, '08:30', '14:00') RETURNING id""", (DAY,))[0]
sql("""INSERT INTO blocks (family_id, member_id, kind, weekdays, time_start, time_end)
       VALUES (1, 1, 'sleep', '{0,1,2,3,4,5,6}', '23:00', '07:00')""")

# Other family's task today must not leak into family 1.
sql("""INSERT INTO tasks (family_id, title, list, date, time_mode, time_start, member_id)
       VALUES (2, 'Anna secret', 'scheduled', %s, 'exact', '11:00', 5)""", (DAY,))

# Dailies and weekday blocks show from the day they were created; the test's
# "today" is fixed, so their creation is pinned before it.
sql("UPDATE tasks SET created_at = '2026-11-01 00:00+00'")
sql("UPDATE blocks SET created_at = '2026-11-01 00:00+00'")

r = get("vova")
check("семья 1 → 200", r.status_code == 200, f"{r.status_code} {r.text}")
items = r.json()["items"]
by_title = {i["title"]: i for i in items}
titles = [i["title"] for i in items]

expected = ["зарядка", None, "Школа", "бассейн", "встреча", "витамины", "чистить зубы",
            "купить хлеб", "читать"]
check("порядок: время, блок раньше дела, части дня, остальные", titles == expected, str(titles))
check("чужая семья не видна", "Anna secret" not in titles, str(titles))
check("отменённое и завтрашнее не видны",
      "отменённое" not in titles and "завтрашнее" not in titles, str(titles))
check("сон не показывается", all(i.get("block_kind") != "sleep" for i in items))

gym = by_title.get("зарядка", {})
check("выполненная задача: done = true, прошедшее не скрыто",
      gym.get("done") is True and gym.get("kind") == "event" and gym.get("start") == "07:00",
      str(gym))

pool = by_title.get("бассейн", {})
check("серия: series = true", pool.get("series") is True, str(pool))
check("событие со временем: event, start/end",
      pool.get("kind") == "event" and pool.get("start") == "09:00" and pool.get("end") == "10:00",
      str(pool))
check("участник и напарник", pool.get("members") == [{"id": 3, "name": "Сева"},
                                                     {"id": 1, "name": "Вова"}], str(pool))
check("разовое дело: series = false, done = false",
      by_title["встреча"]["series"] is False and by_title["встреча"]["done"] is False)
check("общее дело: members пустой", by_title["встреча"]["members"] == [])

teeth = by_title.get("чистить зубы", {})
check("без времени: task, part_of_day, start = null",
      teeth.get("kind") == "task" and teeth.get("part_of_day") == "evening"
      and teeth.get("start") is None, str(teeth))
check("без времени и части дня: part_of_day = null",
      by_title["купить хлеб"]["part_of_day"] is None and by_title["купить хлеб"]["kind"] == "task")

check("ежедневное отмечено сегодня: done = true, series = true",
      by_title["читать"]["done"] is True and by_title["читать"]["series"] is True,
      str(by_title["читать"]))
check("ежедневное не отмечено: done = false", by_title["витамины"]["done"] is False)

work = next((i for i in items if i["kind"] == "block" and i["id"] == b_work), {})
check("смена по дням недели: block, series = true, done = false",
      work.get("block_kind") == "work" and work.get("series") is True and work.get("done") is False
      and work.get("start") == "08:00" and work.get("end") == "17:00", str(work))
school = next((i for i in items if i["kind"] == "block" and i["id"] == b_school), {})
check("школа на дату: series = false", school.get("series") is False, str(school))

ids = {i["id"] for i in items if i["kind"] != "block"}
check("id дел на месте", {t_gym, t_pool, t_meet, t_teeth, t_bread, t_read, t_vit} == ids, str(ids))

r = get("anna")
check("другая семья видит только своё",
      [i["title"] for i in r.json()["items"]] == ["Anna secret"], r.text)

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
