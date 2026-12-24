#!/usr/bin/env python3
"""
GET/PATCH /settings, PATCH /me, GET /family, PATCH /family/members/{id}.

Token check replaced. No network.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_api_settings.py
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
        return cur.fetchone() if cur.description else None


# Вова=1 owner, Саша=2 (app, edit), Anna=5 other family.
for name, mail in [("Вова", "vova"), ("Саша", "sasha"), ("Anna", "anna")]:
    sql("UPDATE members SET email = %s WHERE name = %s", (mail + "@example.com", name))

# Token "<who>" signs in as <who>@example.com with uid "uid-<who>".
auth._decode = lambda tok: {"iss": auth.ISSUER, "sub": "uid-" + tok,
                            "email": tok + "@example.com", "email_verified": True}
client = TestClient(app)


def h(who):
    return {"Authorization": "Bearer " + who}


def patch(path, body, who="vova"):
    return client.patch(path, json=body, headers=h(who))


bot_before = sql("SELECT morning_digest, evening_digest FROM families WHERE id = 1")

print("\nAPI /settings")
r = client.get("/settings", headers=h("vova"))
check("значения по умолчанию", r.status_code == 200 and r.json() == {
    "language": None, "theme": "ostin", "week_start": "monday", "time_format": "24h",
    "notifications_on": True, "reminder_leads": [60, 10, 0], "morning_summary_on": True,
    "morning_summary_time": "08:00"}, f"{r.status_code} {r.text}")
check("GET ничего не записал", sql("SELECT count(*) FROM app_settings")[0] == 0)

r = patch("/settings", {"theme": "sky", "language": "ru"})
check("PATCH меняет только присланное", r.status_code == 200 and r.json()["theme"] == "sky"
      and r.json()["language"] == "ru" and r.json()["week_start"] == "monday", r.text)
r = patch("/settings", {"reminder_leads": [10, 30, 0], "morning_summary_time": "07:30",
                        "notifications_on": False, "time_format": "12h", "week_start": "sunday"})
check("остальные поля", r.status_code == 200 and r.json()["reminder_leads"] == [30, 10, 0]
      and r.json()["morning_summary_time"] == "07:30" and r.json()["notifications_on"] is False
      and r.json()["theme"] == "sky", r.text)
r = patch("/settings", {"week_start": "saturday"})
check("неделя с любого дня (суббота)", r.status_code == 200 and r.json()["week_start"] == "saturday",
      r.text)
r = patch("/settings", {"week_start": "funday"})
check("неизвестный день → 400", r.status_code == 400 and r.json().get("field") == "week_start", r.text)
r = patch("/settings", {"language": None})
check("language = null — снова язык телефона", r.status_code == 200 and r.json()["language"] is None)
check("настройки Саши свои", client.get("/settings", headers=h("sasha")).json()["theme"] == "ostin")

for name, body, field in [
        ("неизвестная тема → 400", {"theme": "dark"}, "theme"),
        ("неизвестный язык → 400", {"language": "it"}, "language"),
        ("неизвестное поле → 400", {"color": "red"}, "color"),
        ("минуты не из списка → 400", {"reminder_leads": [7]}, "reminder_leads"),
        ("повтор минут → 400", {"reminder_leads": [10, 10]}, "reminder_leads"),
        ("время 25:00 → 400", {"morning_summary_time": "25:00"}, "morning_summary_time"),
        ("флаг строкой → 400", {"notifications_on": "yes"}, "notifications_on")]:
    r = patch("/settings", body)
    check(name, r.status_code == 400 and r.json().get("field") == field, f"{r.status_code} {r.text}")
check("ошибка ничего не меняет", client.get("/settings", headers=h("vova")).json()["theme"] == "sky")
check("настройки бота не тронуты",
      sql("SELECT morning_digest, evening_digest FROM families WHERE id = 1") == bot_before
      and sql("SELECT count(*) FROM reminder_prefs")[0] == 0)
r = client.get("/settings")
check("без токена → 401", r.status_code == 401)

print("\nAPI /me, /family")
r = patch("/me", {"name": "Владимир"})
check("своё имя → 200", r.status_code == 200 and r.json()["member"]["name"] == "Владимир", r.text)
aliases = sql("SELECT aliases FROM members WHERE id = 1")[0]
check("старое имя в aliases", "Вова" in aliases and "Vova" in aliases, str(aliases))
r = patch("/me", {"name": "Вова"})
aliases = sql("SELECT aliases FROM members WHERE id = 1")[0]
check("вернуть имя: оно уходит из aliases", r.status_code == 200 and "Вова" not in aliases
      and "Владимир" in aliases, str(aliases))
r = patch("/me", {"name": "Саша"})
check("занятое имя → 409", r.status_code == 409 and r.json()["error"] == "name_taken", r.text)
r = patch("/me", {"name": "  "})
check("пустое имя → 400", r.status_code == 400, r.text)
r = patch("/me", {"email": "x@example.com"})
check("свой email через /me не меняется → 400", r.status_code == 400, r.text)

r = client.get("/family", headers=h("vova"))
vova = next((m for m in r.json().get("members", []) if m["id"] == 1), {})
check("владелец видит права и email", r.status_code == 200 and vova.get("email") == "vova@example.com"
      and vova.get("can_edit_tasks") is True and vova.get("in_app") is True, str(vova))
r = client.get("/family", headers=h("sasha"))
check("не владелец email не видит", r.status_code == 200
      and all("email" not in m for m in r.json()["members"]), r.text[:200])
check("только своя семья", [m["name"] for m in r.json()["members"]] == ["Вова", "Саша", "Сева", "Глеб"])

print("\nAPI /family/members/{id}")
r = patch("/family/members/3", {"can_use_app": True}, who="sasha")
check("не владелец → 403", r.status_code == 403, r.text)
r = patch("/family/members/3", {"can_use_app": True, "name": "Всеволод", "email": "seva@example.com"})
check("владелец: права, имя, email", r.status_code == 200 and r.json()["can_use_app"] is True
      and r.json()["name"] == "Всеволод" and r.json()["email"] == "seva@example.com", r.text)
check("старое имя Севы в aliases", "Сева" in sql("SELECT aliases FROM members WHERE id = 3")[0])
r = patch("/family/members/1", {"can_edit_tasks": False})
check("владелец не снимает свои права → 400", r.status_code == 400 and r.json()["error"] == "own_rights"
      and sql("SELECT can_edit_tasks FROM members WHERE id = 1")[0] is True, r.text)
r = patch("/family/members/1", {"email": "new@example.com"})
check("свой email владелец не меняет → 400", r.status_code == 400 and r.json()["error"] == "own_email")
r = patch("/family/members/5", {"can_use_app": False})
check("чужая семья → 404", r.status_code == 404, r.text)
r = patch("/family/members/2", {"email": "anna@example.com"})
check("email чужой семьи → 409", r.status_code == 409 and r.json()["error"] == "email_taken"
      and sql("SELECT email FROM members WHERE id = 2")[0] == "sasha@example.com", r.text)
r = patch("/family/members/2", {"email": "not-an-email"})
check("кривой email → 400", r.status_code == 400 and r.json().get("field") == "email", r.text)
r = patch("/family/members/2", {"email": "sasha2@example.com", "name": "Глеб"})
check("занятое имя → 409, email не изменился", r.status_code == 409
      and sql("SELECT email FROM members WHERE id = 2")[0] == "sasha@example.com", r.text)

check("Саша вошла в приложение", sql("SELECT count(*) FROM app_accounts WHERE member_id = 2")[0] == 1)
r = patch("/family/members/2", {"email": "sasha2@example.com"})
check("смена email → 200", r.status_code == 200 and r.json()["email"] == "sasha2@example.com", r.text)
check("старый вход Саши отвязан", sql("SELECT count(*) FROM app_accounts WHERE member_id = 2")[0] == 0)
r = client.get("/me", headers=h("sasha"))
check("со старым адресом больше не войти", r.status_code == 403
      and r.json()["error"] == "not_invited", f"{r.status_code} {r.text}")
r = client.get("/me", headers=h("sasha2"))
# Since invitations (migration 024) a typed address alone does not let
# its owner in: a typo would open the family to a stranger.
check("с новым адресом без приглашения — не войти", r.status_code == 403
      and r.json()["error"] == "not_invited", r.text)
# As if Sasha accepted an invitation to the new address.
sql("UPDATE members SET email_signs_in = TRUE WHERE id = 2")
r = client.get("/me", headers=h("sasha2"))
check("после приглашения — вход", r.status_code == 200 and r.json()["member"]["id"] == 2, r.text)
r = patch("/family/members/2", {"can_message_agent": False})
check("права без смены email — вход остаётся", r.status_code == 200
      and sql("SELECT count(*) FROM app_accounts WHERE member_id = 2")[0] == 1, r.text)

print("\nAPI /family/members/{id}: роль")
rights = sql("SELECT is_owner, can_use_app, can_get_reminders, can_message_agent, can_edit_tasks "
             "FROM members WHERE id = 2")
r = patch("/family/members/2", {"role": "grandparent"})
check("владелец меняет роль", r.status_code == 200 and r.json()["role"] == "grandparent", r.text)
check("роль не меняет права и владение", sql(
    "SELECT is_owner, can_use_app, can_get_reminders, can_message_agent, can_edit_tasks "
    "FROM members WHERE id = 2") == rights)
r = patch("/family/members/1", {"role": "other"})
check("свою роль владелец тоже меняет", r.status_code == 200 and r.json()["role"] == "other"
      and r.json()["is_owner"] is True, r.text)
r = patch("/family/members/2", {"role": "boss"})
check("неизвестная роль → 400", r.status_code == 400 and r.json().get("field") == "role", r.text)
r = patch("/family/members/3", {"role": "son"}, who="sasha2")
check("не владелец роль не меняет → 403", r.status_code == 403, r.text)

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
