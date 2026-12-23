#!/usr/bin/env python3
"""
GET /tasks, POST/DELETE /items/{kind}/{id}/urgent, and the agent's urgent flag.

Token check replaced, fixed "now" (Wed 23.12.2026 10:30, Europe/Dublin).
Agent tools are called directly, no model.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_api_tasks.py
"""

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

url = fresh_db()

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from agent import tools as T  # noqa: E402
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
sql("UPDATE members SET email = 'seva@example.com', can_use_app = TRUE, can_edit_tasks = FALSE "
    "WHERE name = 'Сева'")
sql("UPDATE members SET email = 'anna@example.com' WHERE name = 'Anna'")
auth._decode = lambda tok: {"iss": auth.ISSUER, "sub": "uid-" + tok,
                            "email": tok + "@example.com", "email_verified": True}
today._now = lambda tz: datetime(2026, 12, 23, 10, 30, tzinfo=tz)
client = TestClient(app)
H = {"Authorization": "Bearer vova"}


def task(title, family=1, **f):
    row = {"family_id": family, "title": title, "list": "backlog", "time_mode": "undated"}
    row.update(f)
    cols, marks = ", ".join(row), ", ".join(["%s"] * len(row))
    return sql(f"INSERT INTO tasks ({cols}) VALUES ({marks}) RETURNING id", tuple(row.values()))[0]


t_a = task("купить лампочки", deadline="2026-12-28")
t_b = task("починить кран")
t_c = task("страховка", member_id=1)
task("датированное", list="scheduled", date="2026-12-23", time_mode="allday")
task("читать", list="daily")
task("отменённое", status="cancelled")
t_done = task("вынести ёлку", status="done", completed_at="2026-12-23 09:00+00")
task("вчерашнее закрытое", status="done", completed_at="2026-12-22 22:00+00")
t_anna = task("Anna secret", family=2, member_id=5)
b_work = sql("""INSERT INTO blocks (family_id, member_id, kind, weekdays, time_start, time_end)
                VALUES (1, 1, 'work', '{2}', '08:00', '17:00') RETURNING id""")[0]

print("\nAPI /tasks")


def tab(who="vova"):
    return client.get("/tasks", headers={"Authorization": "Bearer " + who})


r = tab()
body = r.json()
todo = [i["title"] for i in body.get("todo", [])]
check("todo: дела без даты, без ежедневных, серий, отменённых",
      r.status_code == 200 and todo == ["купить лампочки", "починить кран", "страховка"],
      f"{r.status_code} {todo}")
check("done_today: закрытые сегодня, вчерашние нет",
      [i["title"] for i in body.get("done_today", [])] == ["вынести ёлку"], str(body.get("done_today")))
check("пункт с urgent и deadline", body["todo"][0].get("urgent") is False
      and body["todo"][0].get("deadline") == "2026-12-28", str(body["todo"][0]))
check("чужая семья не видна", "Anna secret" not in todo)

r = client.post(f"/items/task/{t_c}/urgent", headers=H)
check("отметить срочным → 200, urgent = true", r.status_code == 200 and r.json()["urgent"] is True,
      f"{r.status_code} {r.text}")
r = client.post(f"/items/task/{t_c}/urgent", headers=H)
check("повторно — не ошибка", r.status_code == 200 and r.json()["urgent"] is True)
check("срочное первым", [i["title"] for i in tab().json()["todo"]]
      == ["страховка", "купить лампочки", "починить кран"], str(tab().json()["todo"]))
r = client.delete(f"/items/task/{t_c}/urgent", headers=H)
check("снять срочность", r.status_code == 200 and r.json()["urgent"] is False, r.text)
check("порядок вернулся", [i["title"] for i in tab().json()["todo"]]
      == ["купить лампочки", "починить кран", "страховка"])

r = client.post(f"/items/task/{t_a}/done", headers=H)
# complete_task writes the real NOW(); the test's "now" is fixed, so pin it.
sql("UPDATE tasks SET completed_at = '2026-12-23 10:29+00' WHERE id = %s", (t_a,))
check("закрыть дело из todo → в done_today", r.status_code == 200
      and "купить лампочки" in [i["title"] for i in tab().json()["done_today"]], r.text)

r = client.post(f"/items/block/{b_work}/urgent", headers=H)
check("block → 400", r.status_code == 400, f"{r.status_code} {r.text}")
r = client.post(f"/items/task/{t_anna}/urgent", headers=H)
check("чужая семья → 404", r.status_code == 404
      and sql("SELECT urgent FROM tasks WHERE id = %s", (t_anna,))[0] is False, r.text)
r = client.post(f"/items/task/{t_b}/urgent", headers={"Authorization": "Bearer seva"})
check("без права менять дела → 403", r.status_code == 403, f"{r.status_code} {r.text}")
cancelled = sql("SELECT id FROM tasks WHERE title = 'отменённое'")[0]
r = client.post(f"/items/task/{cancelled}/urgent", headers=H)
check("отменённое → 409", r.status_code == 409, f"{r.status_code} {r.text}")
r = client.get("/tasks")
check("без токена → 401", r.status_code == 401)
r = client.post(f"/items/task/{t_done}/urgent", headers=H)
check("срочность у закрытого дела тоже меняется", r.status_code == 200 and r.json()["urgent"] is True)

print("\nАгент: urgent")
ctx = T.Ctx.build(1, 1, datetime(2026, 12, 23, 10, 30))
out = T.create_task(ctx, "продлить паспорт", urgent=True)
check("create_task с urgent", out.get("task", {}).get("urgent") is True, str(out))
tid = out["task"]["id"]
out = T.update_task(ctx, tid, urgent=False)
check("update_task снимает urgent", "urgent" not in out["task"]
      and sql("SELECT urgent FROM tasks WHERE id = %s", (tid,))[0] is False, str(out))
out = T.update_task(ctx, t_b, urgent=True)
check("update_task ставит urgent", out["task"].get("urgent") is True, str(out))
out = T.create_task(ctx, "продлить паспорт", urgent=True)
check("«срочно» про существующее дело — оно становится срочным",
      out.get("existing") and sql("SELECT urgent FROM tasks WHERE id = %s", (tid,))[0] is True,
      str(out))
out = T.create_task(ctx, "позвонить маме")
check("без слова «срочно» — не срочное",
      sql("SELECT urgent FROM tasks WHERE id = %s", (out["task"]["id"],))[0] is False)

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
