#!/usr/bin/env python3
"""
POST/DELETE /items/{kind}/{id}/done: tick tasks and habits from the app.

Token check replaced, fixed "now" (Wed 23.12.2026 10:30, Europe/Dublin).
No network, no Telegram.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_api_items.py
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

DAY = "2026-12-23"

# The app is not linked to Telegram (owner, 23.12). The agent's modules load
# the library (shared code), so the check is that no bot is ever created.
import telegram  # noqa: E402

BOTS = []
_bot_init = telegram.Bot.__init__


def _spy(self, *a, **k):
    BOTS.append(a)
    _bot_init(self, *a, **k)


telegram.Bot.__init__ = _spy
failures = []


def check(name, ok, detail=""):
    print(f"  {'✓' if ok else '✗'} {name}" + ("" if ok else f": {detail}"))
    if not ok:
        failures.append(name)


def sql(q, args=()):
    with psycopg.connect(url, autocommit=True) as c:
        cur = c.execute(q, args)
        return cur.fetchone() if cur.description else None


# Вова=1 owner, Сева=3: in the app, but may not edit tasks. Anna=5, family 2.
sql("UPDATE members SET email = 'vova@example.com' WHERE name = 'Вова'")
# can_mark_done: as migration 022 gives it to who has the app.
sql("UPDATE members SET email = 'seva@example.com', can_use_app = TRUE, can_mark_done = TRUE, "
    "can_edit_tasks = FALSE WHERE name = 'Сева'")
sql("UPDATE members SET email = 'anna@example.com' WHERE name = 'Anna'")

auth._decode = lambda tok: {"iss": auth.ISSUER, "sub": "uid-" + tok,
                            "email": tok + "@example.com", "email_verified": True}
today._now = lambda tz: datetime(2026, 12, 23, 10, 30, tzinfo=tz)
client = TestClient(app)


def task(title, family=1, **f):
    row = {"family_id": family, "title": title, "list": "scheduled", "date": DAY,
           "time_mode": "allday"}
    row.update(f)
    cols, marks = ", ".join(row), ", ".join(["%s"] * len(row))
    return sql(f"INSERT INTO tasks ({cols}) VALUES ({marks}) RETURNING id", tuple(row.values()))[0]


t_pool = task("бассейн", time_mode="exact", time_start="09:00", member_id=3, partner_member_id=1)
t_cancel = task("отменённое", status="cancelled")
h_seva = task("читать", list="daily", date=None, time_mode="undated", member_id=3)
h_vova = task("зарядка", list="daily", date=None, time_mode="undated", member_id=1)
t_anna = task("Anna secret", family=2, member_id=5)
b_work = sql("""INSERT INTO blocks (family_id, member_id, kind, weekdays, time_start, time_end)
                VALUES (1, 1, 'work', '{2}', '08:00', '17:00') RETURNING id""")[0]


def call(method, who, kind, iid):
    h = {"Authorization": "Bearer " + who} if who else {}
    return client.request(method, f"/items/{kind}/{iid}/done", headers=h)


def status(tid):
    return sql("SELECT status::text, completed_at IS NOT NULL FROM tasks WHERE id = %s", (tid,))


def marks(tid):
    return sql("SELECT count(*) FROM habit_marks WHERE task_id = %s AND mark_date = %s",
               (tid, DAY))[0]


# Dailies and weekday blocks show from the day they were created; the test's
# "today" is fixed, so their creation is pinned before it.
sql("UPDATE tasks SET created_at = '2026-11-01 00:00+00'")
sql("UPDATE blocks SET created_at = '2026-11-01 00:00+00'")

print("\nAPI /items/…/done")

# --- task: tick, repeat, undo, repeat undo
r = call("POST", "vova", "event", t_pool)
check("отметить → 200, done = true", r.status_code == 200 and r.json().get("done") is True,
      f"{r.status_code} {r.text}")
check("в базе done и время закрытия", status(t_pool) == ("done", True), str(status(t_pool)))
item = r.json()
check("ответ в формате /today",
      item.get("id") == t_pool and item.get("kind") == "event" and item.get("start") == "09:00"
      and item.get("members") == [{"id": 3, "name": "Сева"}, {"id": 1, "name": "Вова"}]
      and set(item) >= {"title", "end", "part_of_day", "series"}, str(item))
r = call("POST", "vova", "event", t_pool)
check("повторная отметка — не ошибка", r.status_code == 200 and r.json()["done"] is True,
      f"{r.status_code} {r.text}")
r = client.get("/today", headers={"Authorization": "Bearer vova"})
pool = next((i for i in r.json()["items"] if i["kind"] != "block" and i["id"] == t_pool), {})
check("/today видит отметку", pool.get("done") is True, str(pool))

r = call("DELETE", "vova", "event", t_pool)
check("отменить → 200, done = false", r.status_code == 200 and r.json().get("done") is False,
      f"{r.status_code} {r.text}")
check("в базе снова pending, время закрытия стёрто", status(t_pool) == ("pending", False),
      str(status(t_pool)))
r = call("DELETE", "vova", "task", t_pool)
check("повторная отмена — не ошибка (kind task тоже годится)",
      r.status_code == 200 and r.json()["done"] is False, f"{r.status_code} {r.text}")

# --- habit
r = call("POST", "seva", "task", h_seva)
check("своя привычка: отметить → done = true",
      r.status_code == 200 and r.json().get("done") is True and marks(h_seva) == 1,
      f"{r.status_code} {r.text}")
check("статус привычки не меняется", status(h_seva)[0] == "pending", str(status(h_seva)))
r = call("POST", "seva", "task", h_seva)
check("повторная отметка привычки — одна отметка",
      r.status_code == 200 and r.json()["done"] is True and marks(h_seva) == 1, r.text)
r = call("DELETE", "seva", "task", h_seva)
check("снять отметку → done = false", r.status_code == 200 and r.json()["done"] is False
      and marks(h_seva) == 0, r.text)
r = call("DELETE", "seva", "task", h_seva)
check("повторное снятие — не ошибка", r.status_code == 200 and marks(h_seva) == 0, r.text)

# --- permissions (permissions.can_mark). Since 24.12 (docs/app-signup.md,
# answer 3): can_mark_done without can_edit_tasks ticks own and family
# items, tasks too, never someone else's.
t_vova = task("отчёт Вовы", time_mode="exact", time_start="11:00", member_id=1)
r = call("POST", "seva", "event", t_vova)
check("без can_edit_tasks чужое дело не закрыть → 403",
      r.status_code == 403 and r.json() == {"error": "forbidden"} and status(t_vova)[0] == "pending",
      f"{r.status_code} {r.text}")
r = call("POST", "seva", "event", t_pool)
check("своё дело (вдвоём с Вовой) с can_mark_done → закрыто", r.status_code == 200
      and status(t_pool)[0] == "done" and r.json()["can_mark"] is True, f"{r.status_code} {r.text}")
call("DELETE", "seva", "event", t_pool)
r = call("POST", "seva", "task", h_vova)
check("чужую привычку без can_edit_tasks → 403",
      r.status_code == 403 and marks(h_vova) == 0, f"{r.status_code} {r.text}")
r = call("POST", "vova", "task", h_seva)
check("владелец отмечает чужую привычку", r.status_code == 200 and marks(h_seva) == 1, r.text)

# --- errors
r = call("POST", "vova", "block", b_work)
check("block → 400 not_markable", r.status_code == 400 and r.json() == {"error": "not_markable"},
      f"{r.status_code} {r.text}")
r = call("POST", "vova", "event", t_anna)
check("чужая семья → 404", r.status_code == 404 and r.json() == {"error": "not_found"}
      and status(t_anna)[0] == "pending", f"{r.status_code} {r.text}")
r = call("DELETE", "anna", "task", h_seva)
check("чужая привычка из другой семьи → 404", r.status_code == 404 and marks(h_seva) == 1,
      f"{r.status_code} {r.text}")
r = call("POST", "vova", "event", 999999)
check("нет такого → 404", r.status_code == 404, f"{r.status_code} {r.text}")
r = call("POST", "vova", "meeting", t_pool)
check("неизвестный kind → 404", r.status_code == 404, f"{r.status_code} {r.text}")
r = call("POST", "vova", "task", t_cancel)
check("отменённое дело → 409 cancelled",
      r.status_code == 409 and r.json() == {"error": "cancelled"}
      and status(t_cancel)[0] == "cancelled", f"{r.status_code} {r.text}")
r = call("POST", None, "event", t_pool)
check("без токена → 401", r.status_code == 401 and r.json() == {"error": "no_token"},
      f"{r.status_code} {r.text}")

check("API не создаёт бота Telegram", not BOTS, str(BOTS))

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
