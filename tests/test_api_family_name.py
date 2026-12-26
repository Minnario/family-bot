#!/usr/bin/env python3
"""
PATCH /family {name}: the owner and admins rename their own family, other
adults and children get 403, the other family never changes. Token check
replaced, no network.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_api_family_name.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

url = fresh_db()

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import auth  # noqa: E402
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


# Family 1: Вова owner, Саша admin, Рита an adult with every right but not
# an admin, Глеб a child with the app. Family 2: Anna, owner.
sql("""INSERT INTO members (family_id, name, role, sort_order, can_use_app, can_get_reminders,
                            can_message_agent, can_edit_tasks, can_mark_done)
       VALUES (1, 'Рита', 'relative', 5, TRUE, TRUE, TRUE, TRUE, TRUE)""")
sql("UPDATE members SET is_admin = TRUE WHERE name = 'Саша'")
sql("UPDATE members SET can_use_app = TRUE, can_edit_tasks = TRUE WHERE name = 'Глеб'")
for name, mail in [("Вова", "vova"), ("Саша", "sasha"), ("Рита", "rita"), ("Глеб", "gleb"),
                   ("Anna", "anna")]:
    sql("UPDATE members SET email = %s WHERE name = %s", (mail + "@example.com", name))
auth._decode = lambda tok: {"iss": auth.ISSUER, "sub": "uid-" + tok,
                            "email": tok + "@example.com", "email_verified": True}
client = TestClient(app)


def h(who):
    return {"Authorization": "Bearer " + who}


def patch(who, body):
    return client.patch("/family", json=body, headers=h(who))


def names():
    return dict(sql("SELECT id, name FROM families ORDER BY id"))


def rest():
    """Every column of both families but the name: a rename touches nothing else."""
    return sql("SELECT to_jsonb(f) - 'name' FROM families f ORDER BY id")


others = rest()

print("\nВладелец и админ")
r = patch("vova", {"name": "Семья Вовы"})
check("владелец → 200, новое имя", r.status_code == 200
      and r.json()["family"]["name"] == "Семья Вовы", r.text)
check("ответ как GET /family", r.json() == client.get("/family", headers=h("vova")).json(), r.text)
check("/me показывает новое имя",
      client.get("/me", headers=h("vova")).json()["family"]["name"] == "Семья Вовы")
r = patch("sasha", {"name": "  Дом   О'Нил-2  "})
check("админ → 200, лишние пробелы убраны", r.status_code == 200
      and r.json()["family"]["name"] == "Дом О'Нил-2", r.text)
check("ответ админу как GET /family", r.json() == client.get("/family", headers=h("sasha")).json())
check("семья 2 не изменилась", names() == {1: "Дом О'Нил-2", 2: "Other Family"}, names())

print("\nОбычный взрослый, ребёнок, без входа")
before = names()
for who in ("rita", "gleb"):
    check(f"{who}: вход есть", client.get("/family", headers=h(who)).status_code == 200)
    r = patch(who, {"name": "Взлом"})
    check(f"{who} → 403 forbidden", r.status_code == 403 and "forbidden" in r.text, r.text)
    check(f"{who}: неверное тело — тоже 403", patch(who, {"name": ""}).status_code == 403)
check("без токена → 401", client.patch("/family", json={"name": "Взлом"}).status_code == 401)
check("имена не изменились", names() == before, names())

print("\nПроверка имени")
for title, body, field in [
        ("пустое", {"name": ""}, "name"), ("пробелы", {"name": "   "}, "name"),
        ("41 символ", {"name": "я" * 41}, "name"), ("null", {"name": None}, "name"),
        ("число", {"name": 5}, "name"), ("без имени", {}, "name"),
        ("перенос строки", {"name": "Дом\nВовы"}, "name"), ("скобка", {"name": "[Дом]"}, "name"),
        ("чужой id", {"name": "Взлом", "id": 2}, "id"),
        ("family_id", {"name": "Взлом", "family_id": 2}, "family_id"),
        ("часовой пояс", {"name": "Дом", "timezone": "Europe/Kyiv"}, "timezone")]:
    r = patch("vova", body)
    check(f"{title} → 400, поле {field}", r.status_code == 400 and f'"{field}"' in r.text, r.text)
r = patch("vova", ["x"])
check("не объект → 422 bad_request", r.status_code == 422 and "bad_request" in r.text, r.text)
check("имена не изменились", names() == before, names())
for n in (1, 40):
    r = patch("vova", {"name": "я" * n})
    check(f"длина {n} → 200", r.status_code == 200 and names()[1] == "я" * n, r.text)

print("\nДве семьи")
r = patch("anna", {"name": "я" * 40})
check("Anna меняет свою, одинаковые имена можно", r.status_code == 200
      and [m["name"] for m in r.json()["members"]] == ["Anna"], r.text)
r = patch("anna", {"name": "Anna Home"})
check("семья 1 не изменилась", names() == {1: "я" * 40, 2: "Anna Home"}, names())
check("кроме имени в семьях ничего не изменилось", rest() == others)

print("\nЗакрытая семья")
patch("vova", {"name": "Новый Дом"})
r = client.request("DELETE", "/family", json={"confirm": "я" * 40}, headers=h("vova"))
check("старое имя не закрывает семью", r.status_code == 400, r.text)
r = client.request("DELETE", "/family", json={"confirm": "Новый Дом"}, headers=h("vova"))
check("новое закрывает", r.status_code == 200, r.text)
r = patch("vova", {"name": "Взлом"})
check("в закрытой → 403 family_closed", r.status_code == 403 and "family_closed" in r.text, r.text)
check("семья 2 работает", patch("anna", {"name": "Anna Home 2"}).status_code == 200)
check("имена", names() == {1: "Новый Дом", 2: "Anna Home 2"}, names())

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
