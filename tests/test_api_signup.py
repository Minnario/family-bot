#!/usr/bin/env python3
"""
docs/app-signup.md, part A: sign-up, families, admins, children's rights,
removing members, the common AI limit, families without Telegram.

Every new endpoint is also tried from the other family (point 8).
Token check replaced. No network, no cost.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_api_signup.py
"""

import asyncio
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

url = fresh_db()

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import auth, chatdb, signup, today  # noqa: E402
from api.main import app  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(f"  {'✓' if ok else '✗'} {name}" + ("" if ok else f": {detail}"))
    if not ok:
        failures.append(name)


def sql(q, args=()):
    with psycopg.connect(url, autocommit=True) as c:
        cur = c.execute(q, args)
        return cur.fetchall() if cur.description else None


def one(q, args=()):
    rows = sql(q, args)
    return rows[0] if rows else None


# Family 1: Вова=1 owner, Саша=2 adult, Сева=3 child, Глеб=4 child. Family 2: Anna=5 owner.
for name, mail in [("Вова", "vova"), ("Саша", "sasha"), ("Сева", "seva"), ("Anna", "anna")]:
    sql("UPDATE members SET email = %s WHERE name = %s", (mail + "@example.com", name))
sql("UPDATE members SET can_use_app = TRUE WHERE name = 'Сева'")

auth._decode = lambda tok: {"iss": auth.ISSUER, "sub": "uid-" + tok,
                            "email": tok + "@example.com", "email_verified": True}
DAY = date(2026, 12, 23)
today._now = lambda tz: datetime(2026, 12, 23, 10, 30, tzinfo=tz)
client = TestClient(app)


def h(who):
    return {"Authorization": "Bearer " + who}


def get(path, who):
    return client.get(path, headers=h(who))


def post(path, body, who):
    return client.post(path, json=body, headers=h(who))


def patch(path, body, who="vova"):
    return client.patch(path, json=body, headers=h(who))


def member(r, mid):
    return next((m for m in r.json()["members"] if m["id"] == mid), None)


print("\nМиграция 022 на данных семьи (тестовая база)")
rows = {r[0]: r[1:] for r in sql("SELECT name, kind::text, is_admin, can_mark_done FROM members")}
check("сыновья — дети, остальные взрослые", rows["Сева"][0] == "child" and rows["Глеб"][0] == "child"
      and rows["Вова"][0] == "adult" and rows["Саша"][0] == "adult", str(rows))
check("админом никто не стал", not any(r[1] for r in rows.values()), str(rows))

print("\nAPP_SIGNUP: закрыто по умолчанию")
os.environ.pop("APP_SIGNUP", None)
check("по умолчанию off", not signup.signup_allowed("new@example.com"))
os.environ["APP_SIGNUP"] = "list"
os.environ["APP_SIGNUP_LIST"] = "New@Example.com, other@example.com"
check("list: адрес из списка (регистр не важен)", signup.signup_allowed("new@example.com"))
check("list: чужой адрес нельзя", not signup.signup_allowed("stranger@example.com"))
os.environ["APP_SIGNUP"] = "open"
check("open до исправления замечания 6 работает как list",
      signup.signup_allowed("new@example.com") and not signup.signup_allowed("stranger@example.com"))
os.environ["APP_SIGNUP"] = "maybe"
check("неизвестное значение → off", not signup.signup_allowed("new@example.com"))
os.environ["APP_SIGNUP"] = "list"

print("\nGET /account")
r = get("/account", "new")
check("нет семьи: no_family, можно создать", r.status_code == 200 and r.json() == {
    "email": "new@example.com", "state": "no_family", "can_create_family": True,
    "can_delete_account": False}, r.text)
r = get("/account", "stranger")
check("не в списке: создать нельзя", r.json()["can_create_family"] is False, r.text)
r = get("/account", "sasha")
check("адрес участника, ещё не входил: invited", r.json()["state"] == "invited"
      and r.json()["can_create_family"] is False, r.text)
get("/me", "sasha")
check("после входа: member", get("/account", "sasha").json()["state"] == "member")
r = client.get("/account")
check("без токена → 401", r.status_code == 401, r.text)

print("\nPOST /family")
body = {"name": "Smiths", "my_name": "John", "relation": "father", "timezone": "Europe/London"}
r = post("/family", {**body, "timezone": "Mars/Base"}, "new")
check("неизвестный часовой пояс → 400", r.status_code == 400 and r.json()["field"] == "timezone", r.text)
r = post("/family", {**body, "relation": "son"}, "new")
check("relation не взрослого → 400", r.status_code == 400 and r.json()["field"] == "relation", r.text)
r = post("/family", body, "stranger")
check("не в списке → 403 signup_closed", r.status_code == 403
      and r.json()["error"] == "signup_closed", r.text)
r = post("/family", body, "seva")
check("приглашённый (адрес у участника) → 409 invited", r.status_code == 409
      and r.json()["error"] == "invited", r.text)
r = post("/family", body, "new")
NEW_FID = r.json().get("family", {}).get("id") if r.status_code == 200 else None
me = r.json().get("member", {}) if r.status_code == 200 else {}
check("семья создана, ответ как /me", r.status_code == 200 and r.json()["family"]["name"] == "Smiths"
      and r.json()["family"]["timezone"] == "Europe/London" and me.get("is_owner") is True
      and me.get("is_admin") is True and me.get("kind") == "adult" and me.get("relation") == "father"
      and me.get("role") == "father" and me.get("can_see_all") is True, r.text)
trial = one("SELECT trial_ends_at - created_at FROM families WHERE id = %s", (NEW_FID,))
check("пробный период 7 дней", trial and abs(trial[0] - timedelta(days=7)) < timedelta(minutes=1),
      str(trial))
r2 = post("/family", {**body, "name": "Again"}, "new")
check("повтор тем же входом → та же семья", r2.status_code == 200
      and r2.json()["family"]["id"] == NEW_FID
      and one("SELECT count(*) FROM families")[0] == 3, r2.text)
check("GET /account: member", get("/account", "new").json()["state"] == "member")
check("/me работает", get("/me", "new").status_code == 200)
JOHN = me.get("id")

print("\nPOST /family/members")
r = post("/family/members", {"name": "Lily", "kind": "child", "relation": "daughter"}, "new")
LILY = r.json().get("id")
check("ребёнок: смотрит, ничего не отмечает и не пишет", r.status_code == 200
      and r.json()["kind"] == "child" and r.json()["can_mark_done"] is False
      and r.json()["can_edit_tasks"] is False and r.json()["can_message_agent"] is False
      and r.json()["can_see_all"] is True and r.json()["is_admin"] is False, r.text)
r = post("/family/members", {"name": "Kate", "kind": "adult", "relation": "partner",
                             "email": "kate@example.com"}, "new")
KATE = r.json().get("id")
check("взрослый: партнёр, права взрослого", r.status_code == 200 and r.json()["relation"] == "partner"
      and r.json()["can_edit_tasks"] is True and r.json()["email"] == "kate@example.com", r.text)
r = client.get("/me", headers=h("kate"))
check("вписанный адрес без приглашения не впускает (миграция 024)",
      r.status_code == 403 and r.json()["error"] == "not_invited", r.text)
# As if Kate accepted an invitation (tests/test_api_invitations.py).
sql("UPDATE members SET email_signs_in = TRUE WHERE id = %s", (KATE,))
r = post("/family/members", {"name": "Tom", "kind": "child", "is_admin": True}, "new")
check("ребёнок-админ → 400", r.status_code == 400 and r.json()["field"] == "is_admin", r.text)
r = post("/family/members", {"name": "Tom", "kind": "kid"}, "new")
check("неизвестный kind → 400", r.status_code == 400 and r.json()["field"] == "kind", r.text)
r = post("/family/members", {"name": "Tom", "kind": "child", "relation": "partner"}, "new")
check("relation не для ребёнка → 400", r.status_code == 400, r.text)
r = post("/family/members", {"name": "lily", "kind": "child"}, "new")
check("имя занято → 409", r.status_code == 409 and r.json()["error"] == "name_taken", r.text)
r = post("/family/members", {"name": "Tom", "kind": "adult", "email": "anna@example.com"}, "new")
check("адрес из другой семьи → 409 email_taken", r.status_code == 409
      and r.json()["error"] == "email_taken", r.text)
r = post("/family/members", {"name": "Tom", "kind": "adult", "can_see_all": False}, "new")
check("взрослый без «видеть всех» → 400", r.status_code == 400
      and r.json()["field"] == "can_see_all", r.text)
r = post("/family/members", {"name": "Tom", "kind": "adult"}, "kate")
check("не админ (Kate) добавить не может → 403", r.status_code == 403, r.text)

print("\nPATCH: админы, владелец, ребёнок")
r = patch(f"/family/members/{KATE}", {"is_admin": True}, "new")
check("владелец делает Kate админом: права админа включены", r.status_code == 200
      and r.json()["is_admin"] is True and all(r.json()[k] for k in (
          "can_use_app", "can_message_agent", "can_edit_tasks", "can_mark_done", "can_see_all")), r.text)
r = patch(f"/family/members/{KATE}", {"can_edit_tasks": False}, "new")
check("право админа не выключить → 400 admin_rights", r.status_code == 400
      and r.json() == {"error": "admin_rights", "field": "can_edit_tasks"}, r.text)
r = patch(f"/family/members/{KATE}", {"can_get_reminders": False}, "new")
check("напоминания — личный выбор и у админа", r.status_code == 200
      and r.json()["can_get_reminders"] is False, r.text)
r = post("/family/members", {"name": "Grandpa", "kind": "adult", "relation": "grandparent"}, "kate")
GRANDPA = r.json().get("id")
check("админ Kate добавляет участника", r.status_code == 200, r.text)
for field, v in [("can_edit_tasks", False), ("is_admin", False), ("email", "x@example.com"),
                 ("kind", "child")]:
    r = patch(f"/family/members/{JOHN}", {field: v}, "kate")
    check(f"админ не меняет владельцу {field} → 403", r.status_code == 403
          and r.json()["error"] == "owner_protected", r.text)
r = patch(f"/family/members/{JOHN}", {"relation": "partner"}, "kate")
check("админ меняет владельцу relation", r.status_code == 200 and r.json()["relation"] == "partner",
      r.text)
r = patch(f"/family/members/{JOHN}", {"kind": "child"}, "new")
check("kind владельца не меняется → 400", r.status_code == 400 and r.json()["error"] == "owner_kind",
      r.text)
r = patch(f"/family/members/{JOHN}", {"can_see_all": False}, "new")
check("владелец себе права не выключит → 400 own_rights", r.status_code == 400
      and r.json()["error"] == "own_rights", r.text)
r = patch(f"/family/members/{KATE}", {"is_admin": False}, "new")
check("админство снято: права остались", r.status_code == 200 and r.json()["is_admin"] is False
      and r.json()["can_edit_tasks"] is True, r.text)
r = patch(f"/family/members/{KATE}", {"can_edit_tasks": False}, "new")
check("…и меняются по одному", r.status_code == 200 and r.json()["can_edit_tasks"] is False, r.text)
r = patch(f"/family/members/{GRANDPA}", {"kind": "child"}, "new")
check("взрослый → ребёнок: права ребёнка, relation без пары сброшен", r.status_code == 200
      and r.json()["kind"] == "child" and r.json()["can_edit_tasks"] is False
      and r.json()["is_admin"] is False and r.json()["relation"] is None, r.text)
r = patch(f"/family/members/{LILY}", {"can_see_all": False}, "new")
check("ребёнку выключили «видеть всех» → чат тоже выключен", r.status_code == 200
      and r.json()["can_see_all"] is False and r.json()["can_message_agent"] is False, r.text)
r = patch(f"/family/members/{LILY}", {"can_message_agent": True}, "new")
check("чат при выключенном «видеть всех» → 400 can_message_agent", r.status_code == 400
      and r.json() == {"error": "bad_value", "field": "can_message_agent"}, r.text)
r = patch(f"/family/members/{LILY}", {"can_see_all": False, "can_message_agent": True}, "new")
check("оба сразу → 400 can_message_agent", r.status_code == 400
      and r.json()["field"] == "can_message_agent", r.text)
r = patch(f"/family/members/{LILY}", {"kind": "adult"}, "new")
check("ребёнок → взрослый: видит всех", r.status_code == 200 and r.json()["can_see_all"] is True, r.text)
patch(f"/family/members/{LILY}", {"kind": "child", "relation": "daughter"}, "new")
r = patch(f"/family/members/{LILY}", {"is_admin": True}, "new")
check("ребёнок не админ → 400", r.status_code == 400 and r.json()["field"] == "is_admin", r.text)
r = patch(f"/family/members/{LILY}", {"relation": "brother"}, "new")
check("старое значение не предлагается новым → 400", r.status_code == 400, r.text)
r = patch("/family/members/3", {"relation": "brother"}, "vova")
check("у Севы было son: brother новым значением → 400", r.status_code == 400, r.text)
sql("UPDATE members SET role = 'brother' WHERE id = 3")
r = patch("/family/members/3", {"relation": "brother", "age": 9}, "vova")
check("brother у Севы остаётся допустимым", r.status_code == 200 and r.json()["relation"] == "brother"
      and r.json()["age"] == 9, r.text)
r = patch(f"/family/members/{LILY}", {"is_admin": True}, "kate")
check("не админ (Kate) PATCH → 403", r.status_code == 403, r.text)

print("\nРебёнок без «видеть всех»: /today, /calendar, /tasks, отметки, чат")
# Family 1: Сева (3) with the app, see-all off; tasks of Вова, Сева, family, shared.
r = patch("/family/members/3", {"can_see_all": False, "can_mark_done": True}, "vova")
check("Севе выключено «видеть всех», отмечать можно", r.status_code == 200
      and r.json()["can_see_all"] is False, r.text)


def task(title, family=1, **f):
    row = {"family_id": family, "title": title, "list": "scheduled", "date": DAY,
           "time_mode": "allday"}
    row.update(f)
    cols, marks = ", ".join(row), ", ".join(["%s"] * len(row))
    return one(f"INSERT INTO tasks ({cols}) VALUES ({marks}) RETURNING id", tuple(row.values()))[0]


t_vova = task("Vova-secret", member_id=1)
t_seva = task("Seva-own", member_id=3)
t_home = task("Home-task")
t_shared = task("Shared-pool", member_id=1, partner_member_id=3)
t_undated_vova = task("Vova-undated", list="backlog", date=None, time_mode="undated", member_id=1)
t_undated_home = task("Home-undated", list="backlog", date=None, time_mode="undated")
sql("""INSERT INTO blocks (family_id, member_id, kind, date, time_start, time_end)
       VALUES (1, 1, 'work', %s, '08:00', '17:00'), (1, 3, 'school', %s, '09:00', '15:00')""",
    (DAY, DAY))


def titles(items):
    return {i["title"] or i["block_kind"] for i in items}


r = get("/today", "seva")
seen = titles(r.json()["items"])
check("/today: своё, общее и вдвоём — да; чужое и чужие смены — нет", r.status_code == 200
      and {"Seva-own", "Home-task", "Shared-pool", "school"} <= seen
      and "Vova-secret" not in seen and "work" not in seen, str(seen))
check("без пометок «что-то скрыто»", all(set(i) >= {"can_mark"} for i in r.json()["items"]))
r = get(f"/calendar?from={DAY}&to={DAY}", "seva")
seen = titles(r.json()["days"][0]["items"])
check("/calendar — так же", "Vova-secret" not in seen and "work" not in seen and "Seva-own" in seen,
      str(seen))
r = get("/tasks", "seva")
seen = titles(r.json()["todo"])
check("/tasks: только своё и общее", "Home-undated" in seen and "Vova-undated" not in seen, str(seen))
r = client.post(f"/items/event/{t_vova}/done", headers=h("seva"))
check("чужое скрытое по id → 404", r.status_code == 404, r.text)
r = client.post(f"/items/event/{t_home}/done", headers=h("seva"))
check("общее с can_mark_done → отмечено", r.status_code == 200 and r.json()["done"] is True, r.text)
r = get("/today", "vova")
items = {i["title"]: i for i in r.json()["items"] if i["kind"] != "block"}
check("владелец видит всё, can_mark везде", "Vova-secret" in items
      and all(i["can_mark"] for i in items.values()), str(items.keys()))
check("смена — can_mark false", all(not i["can_mark"] for i in r.json()["items"] if i["kind"] == "block"))
sql("UPDATE members SET email = 'gleb@example.com', can_use_app = TRUE WHERE id = 4")
r = get("/today", "gleb")
items = {i["title"]: i for i in r.json()["items"] if i["kind"] != "block"}
check("ребёнок по умолчанию (Глеб) видит всё и ничего не отмечает", "Vova-secret" in items
      and not any(i["can_mark"] for i in items.values()), str(items))
r = client.post(f"/items/event/{t_seva}/done", headers=h("gleb"))
check("Глеб без can_mark_done → 403", r.status_code == 403, r.text)
r = get("/chat", "seva")
check("чат при выключенном «видеть всех» → 403 (и читать)", r.status_code == 403, r.text)
r = client.post("/chat", json={"text": "привет", "client_id": "c1"}, headers=h("seva"))
check("…и писать", r.status_code == 403, r.text)

print("\nУдаление и возврат участника")
fid = NEW_FID
sql("""INSERT INTO tasks (family_id, title, list, date, time_mode, member_id, status) VALUES
       (%(f)s, 'L-past', 'scheduled', '2026-12-01', 'allday', %(l)s, 'done'),
       (%(f)s, 'L-future', 'scheduled', '2026-12-28', 'allday', %(l)s, 'pending'),
       (%(f)s, 'L-undated', 'backlog', NULL, 'undated', %(l)s, 'pending'),
       (%(f)s, 'L-with-John', 'scheduled', '2026-12-29', 'allday', %(l)s, 'pending')""",
    {"f": fid, "l": LILY})
sql("UPDATE tasks SET partner_member_id = %s WHERE title = 'L-with-John'", (JOHN,))
sql("""INSERT INTO task_templates (family_id, member_id, title, weekdays, time_mode)
       VALUES (%s, %s, 'L-series', '{0,2}', 'allday')""", (fid, LILY))
sql("""INSERT INTO blocks (family_id, member_id, kind, weekdays, time_start, time_end)
       VALUES (%s, %s, 'school', '{0,1,2,3,4}', '09:00', '15:00')""", (fid, LILY))
r = get(f"/family/members/{LILY}/removal", "new")
check("что будет отменено", r.status_code == 200 and r.json() == {
    "member_id": LILY, "tasks": 2, "shared_tasks": 1, "series": 1, "blocks": 1, "goals": 0}, r.text)
check("владельца не удалить → 403", client.delete(f"/family/members/{JOHN}", headers=h("kate"))
      .status_code == 403)
check("владелец — себя тоже нет → 403", client.delete(f"/family/members/{JOHN}", headers=h("new"))
      .status_code == 403)
check("не админ (Kate) удалить не может → 403",
      client.delete(f"/family/members/{LILY}", headers=h("kate")).status_code == 403)
sql("UPDATE members SET email = 'lily@example.com' WHERE id = %s", (LILY,))
sql("UPDATE members SET can_use_app = TRUE WHERE id = %s", (LILY,))
get("/me", "lily")
r = client.delete(f"/family/members/{LILY}", headers=h("new"))
check("удалена", r.status_code == 200 and r.json()["removed"] == LILY
      and r.json()["restore_days"] == 30, r.text)
st = {t: s for t, s in sql("SELECT title, status::text FROM tasks WHERE family_id = %s", (fid,))}
check("будущие и без даты отменены, прошлые остались", st["L-future"] == "cancelled"
      and st["L-undated"] == "cancelled" and st["L-past"] == "done", str(st))
check("общее дело осталось у John", one("SELECT member_id, partner_member_id, status::text FROM tasks "
                                        "WHERE title = 'L-with-John'") == (JOHN, None, "pending"))
check("серия на паузе, школа убрана",
      one("SELECT active FROM task_templates WHERE title = 'L-series'")[0] is False
      and one("SELECT count(*) FROM blocks WHERE member_id = %s", (LILY,))[0] == 0)
r = get("/family", "new")
check("в /family её нет, но есть в removed", member(r, LILY) is None
      and [x["id"] for x in r.json()["removed"]] == [LILY], r.text)
check("её вход отвязан", get("/me", "lily").status_code == 403
      and get("/account", "lily").json()["state"] == "no_family")
r = post("/family/members", {"name": "Lily", "kind": "child"}, "new")
check("имя удалённой свободно для нового участника", r.status_code == 200, r.text)
r = client.post(f"/family/members/{LILY}/restore", headers=h("new"))
check("вернуть при занятом имени → 409", r.status_code == 409 and r.json()["error"] == "name_taken",
      r.text)
new_lily = one("SELECT id FROM members WHERE name = 'Lily' AND removed_at IS NULL "
               "AND family_id = %s", (fid,))[0]
client.delete(f"/family/members/{new_lily}", headers=h("new"))
r = client.post(f"/family/members/{LILY}/restore", headers=h("kate"))
check("вернуть может только админ", r.status_code == 403, r.text)
patch(f"/family/members/{KATE}", {"is_admin": True}, "new")
r = client.delete(f"/family/members/{KATE}", headers=h("kate"))
check("админ себя не удалит → 400 remove_self", r.status_code == 400
      and r.json()["error"] == "remove_self", r.text)
r = client.post(f"/family/members/{LILY}/restore", headers=h("kate"))
check("админ вернул", r.status_code == 200 and r.json()["name"] == "Lily", r.text)
st = {t: s for t, s in sql("SELECT title, status::text FROM tasks WHERE family_id = %s", (fid,))}
check("вернулось отменённое", st["L-future"] == "pending" and st["L-undated"] == "pending", str(st))
check("общее снова вдвоём", one("SELECT member_id, partner_member_id FROM tasks "
                                "WHERE title = 'L-with-John'") == (LILY, JOHN))
check("серия и школа вернулись",
      one("SELECT active FROM task_templates WHERE title = 'L-series'")[0] is True
      and one("SELECT count(*) FROM blocks WHERE member_id = %s", (LILY,))[0] == 1)
check("вход не вернулся", get("/me", "lily").status_code == 403
      and one("SELECT email FROM members WHERE id = %s", (LILY,))[0] is None)
client.delete(f"/family/members/{LILY}", headers=h("new"))
sql("UPDATE member_removals SET removed_at = NOW() - INTERVAL '31 days' WHERE member_id = %s", (LILY,))
sql("UPDATE members SET removed_at = NOW() - INTERVAL '31 days' WHERE id = %s", (LILY,))
r = client.post(f"/family/members/{LILY}/restore", headers=h("new"))
check("через 30 дней не вернуть → 404", r.status_code == 404, r.text)

print("\nДве семьи: другая семья недоступна ни одним запросом")
for method, path, req in [("PATCH", f"/family/members/{KATE}", {"name": "Hacked"}),
                           ("GET", f"/family/members/{KATE}/removal", None),
                           ("DELETE", f"/family/members/{KATE}", None),
                           ("POST", f"/family/members/{LILY}/restore", None)]:
    r = client.request(method, path, json=req, headers=h("vova"))
    check(f"Вова (семья 1): {method} {path} → 404", r.status_code == 404, f"{r.status_code} {r.text}")
r = post("/family/members", {"name": "Spy", "kind": "adult"}, "vova")
check("POST /family/members — только в свою семью", r.status_code == 200
      and one("SELECT family_id FROM members WHERE name = 'Spy'")[0] == 1, r.text)
r = get("/family", "new")
check("/family новой семьи — без людей семьи 1", {m["name"] for m in r.json()["members"]}
      & {"Вова", "Саша", "Spy"} == set(), r.text)
r = post("/family", {**body, "name": "Takeover"}, "vova")
check("POST /family участником → своя же семья, ничего не создано", r.status_code == 200
      and r.json()["family"]["id"] == 1 and one("SELECT count(*) FROM families")[0] == 3, r.text)
r = client.post(f"/items/event/{t_vova}/done", headers=h("new"))
check("отметка дела семьи 1 из новой семьи → 404", r.status_code == 404, r.text)

print("\nОбщий дневной лимит ИИ для новых семей")
os.environ["APP_AI_NEW_FAMILIES_PER_DAY"] = "1"
mid, wait = chatdb.admit(fid, JOHN, "a", "a", "x1", 600)
check("первое сообщение новой семьи проходит", mid and wait is None, f"{mid} {wait}")
mid2, wait2 = chatdb.admit(2, 5, "b", "b", "x2", 600)
check("семья без пробного периода (как у владельца) не считается", mid2 and wait2 is None)
sql("UPDATE families SET trial_ends_at = NOW() + INTERVAL '3 days' WHERE id = 2")
mid3, wait3 = chatdb.admit(2, 5, "c", "c", "x3", 600)
check("вторая новая семья упирается в общий лимит", mid3 is None and wait3 and wait3 > 0,
      f"{mid3} {wait3}")
mid4, _ = chatdb.admit(1, 1, "d", "d", "x4", 600)
check("семья владельца — свои лимиты, общий не мешает", mid4 is not None)
os.environ["APP_AI_NEW_FAMILIES_PER_DAY"] = "oops"
from api import limits  # noqa: E402
check("плохое значение → по умолчанию 200", limits.new_families_per_day() == 200)
sql("UPDATE families SET trial_ends_at = NULL WHERE id = 2")

print("\nСемья без Telegram: планировщик не падает, серии разворачиваются")
import scheduler  # noqa: E402
import db  # noqa: E402


class Bot:
    sent = []

    async def send_message(self, chat_id, text, **kw):
        Bot.sent.append(chat_id)
        raise AssertionError("nothing to send")


now = datetime(2026, 12, 23, 8, 0, tzinfo=timezone.utc)
sent = asyncio.run(scheduler.family_digests(Bot(), now)) + asyncio.run(
    scheduler.family_reminders(Bot(), now)) + asyncio.run(scheduler.family_dayparts(Bot(), now))
check("ничего не отправлено, ошибок нет", sent == 0 and Bot.sent == [], str(Bot.sent))
sql("INSERT INTO task_templates (family_id, member_id, title, weekdays, time_mode) "
    "VALUES (%s, %s, 'J-series', '{0,2}', 'allday')", (fid, JOHN))
db.expand_templates(date(2026, 12, 28), 7)
n = one("SELECT count(*) FROM tasks t JOIN task_templates tt ON tt.id = t.template_id "
        "WHERE tt.title = 'J-series'")[0]
check("серия John (пн, ср) — 2 дела за неделю", n == 2, str(n))

print("\nАгент: род и роль, без «детей по умолчанию»")
from agent import tools as T  # noqa: E402
ctx = T.Ctx.build(fid, JOHN, datetime(2026, 12, 23, 10, 0))
fam = T.get_family(ctx)
people_ = {m["name"]: m for m in fam["members"]}
check("kind у каждого, relation — если есть", people_["Kate"]["kind"] == "adult"
      and people_["Kate"]["relation"] == "partner" and "relation" not in people_.get("Spy", {"x": 1})
      and "Lily" not in people_, str(fam["members"]))
ctx = T.Ctx.build(fid, KATE, datetime(2026, 12, 23, 10, 0))
check("админ меняет дела в агенте", ctx.can_edit())

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
