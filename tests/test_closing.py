#!/usr/bin/env python3
"""
Deleting an account, handing a family over, closing and restoring it,
deleting it for real after 30 days (night 24.12, step 4). Two families:
the other one keeps every row. Token check replaced, no network.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_closing.py
"""

import sys
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

url = fresh_db()

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import db  # noqa: E402
import jobs  # noqa: E402
import push  # noqa: E402
import router  # noqa: E402
from agent import store  # noqa: E402
from api import accounts, auth  # noqa: E402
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


ACC = {"vova": ("vova@example.com", 1), "sasha": ("sasha@example.com", 2),
       "anna": ("anna@example.com", 5)}


def decode(tok):
    return {"iss": auth.ISSUER, "sub": "uid-" + tok, "email": ACC[tok][0], "email_verified": True}


auth._decode = decode
for tok, (mail, mid) in ACC.items():
    sql("UPDATE members SET email = %s WHERE id = %s", (mail, mid))
    sql("INSERT INTO app_accounts (firebase_uid, email, member_id) VALUES (%s, %s, %s)",
        ("uid-" + tok, mail, mid))
sql("UPDATE members SET can_use_app = TRUE, can_edit_tasks = TRUE WHERE id = 2")
client = TestClient(app)


def h(who):
    return {"Authorization": "Bearer " + who}


# Family 2 gets a bit of everything, to see that nothing of it changes.
sql("""INSERT INTO tasks (family_id, member_id, title, list, date, time_mode) VALUES
       (2, 5, 'yoga', 'scheduled', '2026-12-20', 'allday')""")
sql("INSERT INTO task_templates (family_id, member_id, title, weekdays, time_mode) VALUES (2, 5, 'run', '{0}', 'allday')")
sql("INSERT INTO blocks (family_id, member_id, kind, date, time_start, time_end) "
    "VALUES (2, 5, 'work', '2026-12-20', '09:00', '17:00')")
sql("INSERT INTO family_notes (family_id, member_id, text) VALUES (2, 5, 'note')")
sql("INSERT INTO devices (token, account_id, platform) SELECT 'ExpoPushToken[anna-0000000001]', id, "
    "'ios' FROM app_accounts WHERE member_id = 5")
sql("INSERT INTO devices (token, account_id, platform) SELECT 'ExpoPushToken[sasha-000000001]', id, "
    "'android' FROM app_accounts WHERE member_id = 2")
for fid in (1, 2):
    sql("INSERT INTO task_templates (family_id, member_id, title, weekdays, time_mode) "
        "VALUES (%s, NULL, 'series', '{0,1,2,3,4,5,6}', 'allday')", (fid,))
TABLES = [r[0] for r in sql("""SELECT table_name FROM information_schema.columns
                                WHERE column_name = 'family_id' AND table_schema = 'public'
                                ORDER BY table_name""")]


def family2_rows():
    out = {t: sql(f"SELECT count(*) FROM {t} WHERE family_id = 2")[0][0] for t in TABLES}
    # The series of family 2 is expanded in between: those tasks are new on purpose.
    out["tasks"] = sql("SELECT count(*) FROM tasks WHERE family_id = 2 AND template_id IS NULL")[0][0]
    out["members"] = sql("SELECT array_agg(row(m.*)::text ORDER BY id) FROM members m "
                         "WHERE family_id = 2")[0][0]
    out["accounts"] = sql("SELECT count(*) FROM app_accounts WHERE member_id = 5")[0][0]
    out["devices"] = sql("SELECT count(*) FROM devices d JOIN app_accounts a ON a.id = d.account_id "
                         "WHERE a.member_id = 5")[0][0]
    return out


before = family2_rows()

def can_delete(who):
    return client.get("/account", headers=h(who)).json().get("can_delete_account")


print("DELETE /account:")
check("can_delete_account: false for the owner, true for a member",
      (can_delete("vova"), can_delete("sasha")) == (False, True))
r = client.delete("/account", headers=h("vova"))
check("the owner: 409 owner_must_choose", r.status_code == 409 and
      r.json()["error"] == "owner_must_choose", r.text)
r = client.delete("/account", headers=h("sasha"))
check("a member: ok", r.status_code == 200 and r.json() == {"ok": True}, r.text)
m = sql("SELECT email, removed_at, name FROM members WHERE id = 2")[0]
check("stays in the family, no email", m == (None, None, "Саша"), str(m))
check("no sign-in, no phones", sql("SELECT count(*) FROM app_accounts WHERE member_id = 2") == [(0,)]
      and sql("SELECT count(*) FROM devices WHERE token LIKE 'ExpoPushToken[sasha%%'") == [(0,)])
check("the old token no longer enters", client.get("/me", headers=h("sasha")).status_code == 403)
check("no family any more: can_delete_account false", can_delete("sasha") is False)

print("\nPOST /family/owner:")
sql("INSERT INTO members (family_id, name, sort_order, is_admin, can_use_app, email) "
    "VALUES (1, 'Бабушка', 9, TRUE, TRUE, 'gran@example.com')")
GRAN = sql("SELECT id FROM members WHERE name = 'Бабушка'")[0][0]
ACC["gran"] = ("gran@example.com", GRAN)
r = client.post("/family/owner", json={"member_id": GRAN}, headers=h("vova"))
check("an admin who has not joined: 409 not_joined", r.status_code == 409 and
      r.json()["error"] == "not_joined", r.text)
r = client.post("/family/owner", json={"member_id": 2}, headers=h("vova"))
check("not an admin: 409 not_admin", r.status_code == 409 and r.json()["error"] == "not_admin")
r = client.post("/family/owner", json={"member_id": 5}, headers=h("vova"))
check("a member of another family: 404", r.status_code == 404, r.text)
sql("INSERT INTO app_accounts (firebase_uid, email, member_id) VALUES ('uid-gran', %s, %s)",
    ("gran@example.com", GRAN))
r = client.post("/family/owner", json={"member_id": GRAN}, headers=h("gran"))
check("not the owner: 403", r.status_code == 403, r.text)
r = client.post("/family/owner", json={"member_id": GRAN}, headers=h("vova"))
check("to a joined admin: ok", r.status_code == 200, r.text)
roles = sql("SELECT id, is_owner, is_admin FROM members WHERE id IN (1, %s) ORDER BY id", (GRAN,))
check("the new owner, the old one an admin", roles == [(1, False, True), (GRAN, True, True)],
      str(roles))
r = client.post("/family/owner", json={"member_id": 1}, headers=h("gran"))
check("and back", r.status_code == 200 and sql("SELECT is_owner FROM members WHERE id = 1") ==
      [(True,)], r.text)

print("\nDELETE /family:")
store.link_chat(-100, 1, is_main=True)
store.link_chat(-200, 2, is_main=True)
sql("UPDATE members SET telegram_user_id = 111 WHERE id = 1")
r = client.request("DELETE", "/family", json={"confirm": "Test Family"}, headers=h("gran"))
check("an admin: 403", r.status_code == 403, r.text)
r = client.request("DELETE", "/family", json={"confirm": "Test"}, headers=h("vova"))
check("a wrong name: 400", r.status_code == 400 and r.json().get("field") == "confirm", r.text)
r = client.request("DELETE", "/family", json={}, headers=h("vova"))
check("no confirm: 400", r.status_code == 400)
sql("INSERT INTO invitations (family_id, member_id, email, token_hash, expires_at) "
    "VALUES (1, %s, 'gran@example.com', 'h1', NOW() + INTERVAL '7 days')", (GRAN,))
r = client.request("DELETE", "/family", json={"confirm": " Test Family "}, headers=h("vova"))
check("the owner with the name: closed", r.status_code == 200 and r.json()["closed"] is True
      and r.json()["can_restore"] is True, r.text)
for who in ("vova", "gran"):
    r = client.get("/today", headers=h(who))
    check(f"{who}: /today -> 403 family_closed", r.status_code == 403 and
          r.json()["error"] == "family_closed", r.text)
r = client.post("/family", json={"name": "X", "my_name": "Y", "timezone": "Europe/Dublin"},
                headers=h("gran"))
check("POST /family (a repeat) shows nothing of it: 403", r.status_code == 403 and
      r.json()["error"] == "family_closed", r.text)
r = client.post("/chat", json={"text": "hi", "client_id": "c1"}, headers=h("vova"))
check("the AI: 403 family_closed", r.status_code == 403, r.text)
acc = client.get("/account", headers=h("gran")).json()
check("GET /account says so (and who may restore)",
      acc["state"] == "member" and acc["family_closed"]["closed"] and
      acc["family_closed"]["can_restore"] is False, str(acc))
check("can_delete_account in a closed family: true, for the owner too",
      (can_delete("vova"), can_delete("gran")) == (True, True))
check("invitations cancelled", sql("SELECT count(*) FROM invitations WHERE family_id = 1 "
                                   "AND cancelled_at IS NULL") == [(0,)])
check("the bot: chat and private chat unknown",
      router.resolve_family(-100, 111) is None and router.resolve_family(111, 111) is None)
check("the other family's chat still works", router.resolve_family(-200, None) == 2)


class Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append(chat_id)

        class M:
            message_id = 1
        return M()


import asyncio  # noqa: E402
import scheduler  # noqa: E402
bot = Bot()
asyncio.run(scheduler.family_digests(bot, datetime(2026, 12, 21, 8, 0, tzinfo=timezone.utc)))
check("the bot's digest: only the open family", bot.sent == [-200], str(bot.sent))
made = jobs.expand_all(date(2026, 12, 21))
check("series: only the open family", 1 not in made and made.get(2, 0) > 0, str(made))
check("no push planned for it", [f["id"] for f in push._families_with_devices()] == [2])
r = client.request("DELETE", "/devices", json={"token": "ExpoPushToken[x]"}, headers=h("vova"))
check("DELETE /devices works in a closed family (sign-out)", r.status_code == 200, r.text)
r = client.delete("/account", headers=h("gran"))
check("DELETE /account works in a closed family", r.status_code == 200, r.text)

print("\nPOST /family/restore:")
r = client.post("/family/restore", headers=h("vova"))
check("the owner within 30 days: open again", r.status_code == 200 and
      client.get("/today", headers=h("vova")).status_code == 200, r.text)
check("the bot knows the chat again", router.resolve_family(-100, 111) == 1)
check("its series are expanded at once", sql(
    "SELECT count(*) FROM tasks WHERE family_id = 1 AND template_id IS NOT NULL")[0][0] > 0)
r = client.post("/family/restore", headers=h("vova"))
check("again: the same answer", r.status_code == 200)
client.request("DELETE", "/family", json={"confirm": "Test Family"}, headers=h("vova"))
sql("UPDATE families SET closed_at = NOW() - INTERVAL '31 days' WHERE id = 1")
r = client.post("/family/restore", headers=h("vova"))
check("after 30 days: 410 too_late", r.status_code == 410 and r.json()["error"] == "too_late",
      r.text)

print("\nThe owner of a closed family deletes the sign-in (owner, 26.12):")
sql("UPDATE families SET closed_at = NOW() - INTERVAL '29 days' WHERE id = 1")
closed_at = sql("SELECT closed_at FROM families WHERE id = 1")
sql("INSERT INTO devices (token, account_id, platform) SELECT 'ExpoPushToken[vova-0000000001]', id, "
    "'ios' FROM app_accounts WHERE member_id = 1")
r = client.delete("/account", headers=h("vova"))
check("ok", r.status_code == 200 and r.json() == {"ok": True}, r.text)
check("no sign-in, no phone, no email; still the owner in the family",
      sql("SELECT count(*) FROM app_accounts WHERE member_id = 1") == [(0,)]
      and sql("SELECT count(*) FROM devices WHERE token LIKE 'ExpoPushToken[vova%%'") == [(0,)]
      and sql("SELECT email, is_owner FROM members WHERE id = 1") == [(None, True)])
check("the family is closed since the same time",
      sql("SELECT closed_at FROM families WHERE id = 1") == closed_at)
acc = client.get("/account", headers=h("vova")).json()
check("GET /account: no_family", acc["state"] == "no_family" and "family_closed" not in acc, acc)
r = client.post("/family/restore", headers=h("vova"))
check("restoring is over: 403 not_invited", r.status_code == 403
      and r.json()["error"] == "not_invited", r.text)
check("a restore that waited for the deletion does not open the family",
      accounts.restore_family(1) is False
      and sql("SELECT closed_at FROM families WHERE id = 1") == closed_at)
check("not deleted before 30 days", jobs.purge_closed() == []
      and sql("SELECT count(*) FROM families WHERE id = 1") == [(1,)])
sql("UPDATE families SET closed_at = NOW() - INTERVAL '31 days' WHERE id = 1")

print("\nDeleted for real by jobs.py:")
# Family 2 changed meanwhile on its own (a chat linked, a digest sent):
# compare from here, and the first snapshot minus those.
before_purge = family2_rows()
gone = jobs.purge_closed()
check("family 1 deleted", gone == [1] and sql("SELECT count(*) FROM families WHERE id = 1") == [(0,)])
left = [t for t in TABLES if sql(f"SELECT count(*) FROM {t} WHERE family_id = 1")[0][0]]
check("no row of it left in any table with family_id", not left, str(left))
check("no member, account or device of it left",
      sql("SELECT count(*) FROM app_accounts a LEFT JOIN members m ON m.id = a.member_id "
          "WHERE m.id IS NULL") == [(0,)] and
      sql("SELECT count(*) FROM members WHERE family_id = 1") == [(0,)])
after = family2_rows()
check("the other family keeps every row", after == before_purge,
      str({k: (before_purge[k], after[k]) for k in after if before_purge[k] != after[k]}))
own = ("digest_log", "family_chats")
check("closing and restoring family 1 changed nothing of family 2",
      {k: v for k, v in after.items() if k not in own} ==
      {k: v for k, v in before.items() if k not in own})
check("its owner still signs in", client.get("/me", headers=h("anna")).status_code == 200)

print()
if failures:
    print(f"ПРОВАЛ: {len(failures)}")
    sys.exit(1)
print("ВСЁ ПРОШЛО")
