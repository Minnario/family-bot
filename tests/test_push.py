#!/usr/bin/env python3
"""
Push notifications (night 24.12, step 2): devices, the bot's rules of
time, own and family items only, once (also after a restart), never
more than 15 minutes late, dead tokens, six languages. Expo is a fake.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_push.py

Thursday 17.12.2026; Dublin in winter = UTC.
"""

import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

url = fresh_db()

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import push  # noqa: E402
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


def at(h, m=0, day=17):
    return datetime(2026, 12, day, h, m, tzinfo=timezone.utc)


ACCOUNTS = {"vova": ("vova@example.com", 1), "sasha": ("sasha@example.com", 2),
            "anna": ("anna@example.com", 5)}


def decode(tok):
    return {"iss": auth.ISSUER, "sub": "uid-" + tok, "email": ACCOUNTS[tok][0],
            "email_verified": True}


auth._decode = decode
for tok, (mail, mid) in ACCOUNTS.items():
    sql("UPDATE members SET email = %s WHERE id = %s", (mail, mid))
    sql("INSERT INTO app_accounts (firebase_uid, email, member_id) VALUES (%s, %s, %s)",
        ("uid-" + tok, mail, mid))
sql("INSERT INTO app_settings (member_id, language) VALUES (1, 'ru')")
sql("INSERT INTO family_rules (family_id, kind, time_start, time_end) "
    "VALUES (1, 'quiet_hours', '23:00', '07:00')")
client = TestClient(app)


def h(who):
    return {"Authorization": "Bearer " + who}


TOK = {"vova": "ExponentPushToken[vova-phone-0001]", "sasha": "ExponentPushToken[sasha-phone-001]",
       "anna": "ExpoPushToken[anna-phone-00001]"}

sent = []          # messages Expo got
answers = []       # scripted answers: a function(messages) -> data, or None for ok
receipts = {}      # ticket id -> receipt


def fake_post(u, payload):
    if u == push.EXPO_RECEIPTS:
        return {"data": {i: receipts[i] for i in payload["ids"] if i in receipts}}
    fn = answers.pop(0) if answers else None
    if fn is not None:
        return fn(payload)
    sent.extend(payload)
    return {"data": [{"status": "ok", "id": f"t-{len(sent) - len(payload) + n}"}
                     for n in range(len(payload))]}


push._post = fake_post


def tick(t):
    before = len(sent)
    push.tick(t)
    return sent[before:]


print("Devices:")
r = client.post("/devices", json={"token": "nope", "platform": "ios"}, headers=h("vova"))
check("bad token -> 400 bad_token", r.status_code == 400 and r.json() == {
    "error": "bad_token", "field": "token"}, r.text)
r = client.post("/devices", json={"token": TOK["vova"], "platform": "web"}, headers=h("vova"))
check("bad platform -> 400", r.status_code == 400 and r.json()["error"] == "bad_platform")
r = client.post("/devices", json={"token": TOK["vova"], "platform": "ios", "language": "xx"},
                headers=h("vova"))
check("bad language -> 400", r.status_code == 400 and r.json()["error"] == "bad_language")
check("no sign-in -> 401", client.post("/devices", json={"token": TOK["vova"],
                                                          "platform": "ios"}).status_code == 401)
for who, plat in (("vova", "ios"), ("sasha", "android"), ("anna", "ios")):
    r = client.post("/devices", json={"token": TOK[who], "platform": plat, "language": "en"},
                    headers=h(who))
    check(f"{who} registers a phone", r.status_code == 200 and r.json() == {"ok": True}, r.text)
# The same phone, another person signs in: it is theirs now.
client.post("/devices", json={"token": TOK["vova"], "platform": "ios"}, headers=h("anna"))
own = sql("SELECT a.member_id FROM devices d JOIN app_accounts a ON a.id = d.account_id "
          "WHERE d.token = %s", (TOK["vova"],))
check("the phone belongs to the account that registered it last", own == [(5,)], str(own))
client.post("/devices", json={"token": TOK["vova"], "platform": "ios"}, headers=h("vova"))
r = client.request("DELETE", "/devices", json={"token": TOK["vova"]}, headers=h("anna"))
check("another account cannot remove it", r.status_code == 200 and
      sql("SELECT count(*) FROM devices WHERE token = %s", (TOK["vova"],)) == [(1,)])

print("\nReminders: own and family items, the bot's stages:")
sql("""INSERT INTO tasks (id, family_id, member_id, title, list, date, time_mode, time_start, created_at)
       VALUES (101, 1, 1, 'теннис', 'scheduled', '2026-12-17', 'exact', '16:00', '2026-12-01'),
              (102, 1, 2, 'кружок Саши', 'scheduled', '2026-12-17', 'exact', '16:00', '2026-12-01'),
              (103, 1, NULL, 'ужин у бабушки', 'scheduled', '2026-12-17', 'exact', '16:00', '2026-12-01'),
              (104, 2, 5, 'чужое', 'scheduled', '2026-12-17', 'exact', '16:00', '2026-12-01'),
              (105, 1, 1, 'уже сделано', 'scheduled', '2026-12-17', 'exact', '16:00', '2026-12-01')""")
sql("UPDATE tasks SET status = 'done' WHERE id = 105")
got = tick(at(15))
by = {}
for m in got:
    by.setdefault(m["to"], []).append(m)
vova = sorted(m["title"] for m in by.get(TOK["vova"], []))
check("Vova: his and the family's, not Sasha's, not done", vova == ["теннис", "ужин у бабушки"],
      str(vova))
check("Sasha: hers and the family's",
      sorted(m["title"] for m in by.get(TOK["sasha"], [])) == ["кружок Саши", "ужин у бабушки"])
check("Anna (other family): only her own",
      [m["title"] for m in by.get(TOK["anna"], [])] == ["чужое"])
m = next(m for m in by[TOK["vova"]] if m["title"] == "теннис")
check("Russian from the app setting, time and lead", m["body"] == "16:00 · через 1 ч", m["body"])
check("Sasha's phone language (en)",
      by[TOK["sasha"]][0]["body"] == "16:00 · in 1 h", by[TOK["sasha"]][0]["body"])
check("data: item id, kind, screen, date", m["data"] == {
    "type": "reminder", "screen": "item", "item_kind": "event", "item_id": 101,
    "date": "2026-12-17"}, str(m["data"]))
check("the next minute: nothing again", tick(at(15, 1)) == [])
got = tick(at(15, 50))
check("10 minutes before", any(m["title"] == "теннис" and m["body"] == "16:00 · через 10 мин"
                               for m in got), str(got))
got = tick(at(16))
check("at the start", any(m["title"] == "теннис" and m["body"] == "16:00 · сейчас" for m in got))

print("\nRestarts: once, never late:")
sql("""INSERT INTO tasks (id, family_id, member_id, title, list, date, time_mode, time_start, created_at)
       VALUES (110, 1, 1, 'врач', 'scheduled', '2026-12-17', 'exact', '18:00', '2026-12-01'),
              (111, 1, 1, 'аптека', 'scheduled', '2026-12-17', 'exact', '19:00', '2026-12-01'),
              (112, 1, 1, 'почта', 'scheduled', '2026-12-17', 'exact', '20:00', '2026-12-01')""")
# Planned at 17:00, then the process died before sending.
for fam in push._families_with_devices():
    push.enqueue(push.plan_family(fam, at(17)))
got = tick(at(17, 9))
check("queued before a restart: sent after it (9 min late)",
      [m["title"] for m in got if m["to"] == TOK["vova"]] == ["врач"], str(got))
check("and only once", tick(at(17, 10)) == [])
# Down from 17:55 to 18:20: the 18:00 stage of 'аптека' is over 15 minutes late.
got = tick(at(18, 16))
check("more than 15 minutes late: not sent", not any(m["title"] == "аптека" for m in got), str(got))
# A crash after the row went to 'sending' (Expo may have got it): never again.
for fam in push._families_with_devices():
    push.enqueue(push.plan_family(fam, at(19)))
sql("UPDATE push_outbox SET status = 'sending' WHERE key LIKE 'task:112:%%'")
check("a row left 'sending' is not sent again", not any(
    m["title"] == "почта" for m in tick(at(19, 1))))
# Down 20:29–20:41: stages 30 (20:30) and 20 (20:40) both missed: only the latest.
sql("INSERT INTO reminder_prefs (family_id, member_id, applies_to, leads) VALUES (1, 1, 'point', '{30,20,0}')")
sql("""INSERT INTO tasks (id, family_id, member_id, title, list, date, time_mode, time_start, created_at)
       VALUES (113, 1, 1, 'бассейн', 'scheduled', '2026-12-17', 'exact', '21:00', '2026-12-01')""")
sql("DELETE FROM app_settings WHERE member_id = 1")
got = [m for m in tick(at(20, 41)) if m["title"] == "бассейн"]
check("two missed stages in the window: only the latest one", len(got) == 1 and
      got[0]["body"] == "21:00 · in 20 min", str(got))
check("the earlier one never comes later", not any(m["title"] == "бассейн"
                                                   for m in tick(at(20, 42))))
sql("DELETE FROM reminder_prefs")
sql("INSERT INTO app_settings (member_id, language) VALUES (1, 'ru')")

print("\nTwo ticks at the same moment (two job processes): one message:")
sql("""INSERT INTO tasks (id, family_id, member_id, title, list, date, time_mode, time_start, created_at)
       VALUES (120, 1, 1, 'созвон', 'scheduled', '2026-12-17', 'exact', '22:00', '2026-12-01')""")
barrier = threading.Barrier(2)


def run():
    barrier.wait()
    push.tick(at(21))


before = len(sent)
ts = [threading.Thread(target=run) for _ in range(2)]
for t in ts:
    t.start()
for t in ts:
    t.join()
check("sent once", [m["title"] for m in sent[before:]].count("созвон") == 1,
      str([m["title"] for m in sent[before:]]))

print("\nA shift at 07:00 tomorrow: 'an hour before' is in quiet hours -> the evening before:")
sql("""INSERT INTO blocks (family_id, member_id, kind, date, time_start, time_end, created_at)
       VALUES (1, 1, 'work', '2026-12-18', '07:00', '15:00', '2026-12-01')""")
got = [m for m in tick(at(22, 30)) if m["to"] == TOK["vova"]]
check("at 22:30 (half an hour before quiet hours): once",
      [(m["title"], m["body"]) for m in got] == [("Работа", "Завтра в 07:00")], str(got))
check("not again at 22:31", tick(at(22, 31)) == [])
check("nothing at 06:00 (quiet)", tick(at(6, 0, 18)) == [])
got = [m for m in tick(at(7, 0, 18)) if m["to"] == TOK["vova"]]
check("Sasha gets nothing about Vova's shift", not any(m["to"] == TOK["sasha"] and
                                                       m["title"] == "Работа" for m in sent))

print("\nSummaries:")
sql("""INSERT INTO tasks (id, family_id, member_id, title, list, date, time_mode, time_start, created_at)
       VALUES (130, 1, 1, 'зубной', 'scheduled', '2026-12-18', 'exact', '11:00', '2026-12-01'),
              (131, 1, 2, 'Сашино', 'scheduled', '2026-12-18', 'exact', '12:00', '2026-12-01')""")
sql("INSERT INTO app_settings (member_id, morning_summary_time) VALUES (2, '07:30')")
got = tick(at(7, 30, 18))
check("the person's own summary time (Sasha 07:30): only Sasha",
      [(m["to"], m["title"]) for m in got] == [(TOK["sasha"], "Today")], str(got))
got = tick(at(8, 0, 18))
check("morning summary at the family's 08:00: own items, the shift too",
      len(got) == 1 and got[0]["to"] == TOK["vova"] and got[0]["title"] == "Сегодня"
      and "зубной" in got[0]["body"] and "Работа" in got[0]["body"]
      and "Сашино" not in got[0]["body"] and got[0]["data"]["screen"] == "today", str(got))
got = [m for m in tick(at(21, 0, 18)) if m["to"] == TOK["vova"]]
check("evening: still open, no shifts",
      len(got) == 1 and "зубной" in got[0]["body"] and "Работа" not in got[0]["body"], str(got))

print("\nWho gets nothing:")
sql("""INSERT INTO tasks (id, family_id, member_id, title, list, date, time_mode, time_start, created_at)
       VALUES (140, 1, 2, 'тихо', 'scheduled', '2026-12-18', 'exact', '16:00', '2026-12-01')""")
sql("UPDATE members SET can_get_reminders = FALSE WHERE id = 2")
check("can_get_reminders off", not any(m["title"] == "тихо" for m in tick(at(15, 0, 18))))
sql("UPDATE members SET can_get_reminders = TRUE WHERE id = 2")
sql("UPDATE app_settings SET notifications_on = FALSE WHERE member_id = 2")
check("notifications off in the app", not any(m["title"] == "тихо" for m in tick(at(15, 50, 18))))
sql("UPDATE app_settings SET notifications_on = TRUE WHERE member_id = 2")
sql("""INSERT INTO tasks (id, family_id, member_id, title, list, time_mode, time_start, carry_over, created_at)
       VALUES (141, 1, 1, 'зарядка', 'daily', 'exact', '17:00', FALSE, '2026-12-01')""")
sql("INSERT INTO habit_marks (task_id, mark_date) VALUES (141, '2026-12-18')")
check("a habit ticked today", not any(m["title"] == "зарядка" for m in tick(at(16, 0, 18))))
r = client.patch("/family/members/2", json={"can_use_app": False}, headers=h("vova"))
check("losing the app removes the phones", r.status_code == 200 and
      sql("SELECT count(*) FROM devices WHERE token = %s", (TOK["sasha"],)) == [(0,)], r.text)
client.patch("/family/members/2", json={"can_use_app": True}, headers=h("vova"))

print("\nExpo errors:")
client.post("/devices", json={"token": TOK["sasha"], "platform": "android"}, headers=h("sasha"))
sql("""INSERT INTO tasks (id, family_id, member_id, title, list, date, time_mode, time_start, created_at)
       VALUES (150, 1, 2, 'мёртвый', 'scheduled', '2026-12-19', 'exact', '16:00', '2026-12-01'),
              (151, 1, 2, 'квитанция', 'scheduled', '2026-12-19', 'exact', '17:00', '2026-12-01')""")
answers.append(lambda p: {"data": [{"status": "error", "message": "gone",
                                    "details": {"error": "DeviceNotRegistered"}} for _ in p]})
tick(at(15, 0, 19))
check("DeviceNotRegistered in the ticket: token removed",
      sql("SELECT count(*) FROM devices WHERE token = %s", (TOK["sasha"],)) == [(0,)])
client.post("/devices", json={"token": TOK["sasha"], "platform": "android"}, headers=h("sasha"))
got = tick(at(16, 0, 19))
tid = sql("SELECT ticket_id FROM push_tickets WHERE token = %s", (TOK["sasha"],))[-1][0]
receipts[tid] = {"status": "error", "details": {"error": "DeviceNotRegistered"}}
sql("UPDATE push_tickets SET created_at = %s", (at(16, 0, 19),))
tick(at(16, 10, 19))
check("receipt before 15 minutes: not read yet",
      sql("SELECT count(*) FROM devices WHERE token = %s", (TOK["sasha"],)) == [(1,)])
tick(at(16, 16, 19))
check("receipt says DeviceNotRegistered: token removed",
      sql("SELECT count(*) FROM devices WHERE token = %s", (TOK["sasha"],)) == [(0,)])


def refused(p):
    raise push.PushError("connection refused", retry=True)


client.post("/devices", json={"token": TOK["sasha"], "platform": "android"}, headers=h("sasha"))
answers.append(refused)
tick(at(17, 0, 19))
check("Expo unreachable: queued again", sql(
    "SELECT status FROM push_outbox WHERE key = 'task:151:2026-12-19:17:00:0'") == [("queued",)],
    str(sql("SELECT key, status FROM push_outbox WHERE key LIKE 'task:151:%%'")))
check("and sent on the next tick", any(m["title"] == "квитанция" for m in tick(at(17, 1, 19))))

print("\nOne family's failure does not stop the others:")
real = push.plan_family


def broken(fam, now):
    if fam["id"] == 1:
        raise RuntimeError("bad data")
    return real(fam, now)


push.plan_family = broken
sql("""INSERT INTO tasks (id, family_id, member_id, title, list, date, time_mode, time_start, created_at)
       VALUES (160, 2, 5, 'Anna yoga', 'scheduled', '2026-12-20', 'exact', '10:00', '2026-12-01')""")
try:
    got = tick(at(9, 0, 20))
finally:
    push.plan_family = real
check("family 2 still gets its push", any(m["title"] == "Anna yoga" for m in got), str(got))

print("\nA bad row or a bad answer loses nothing else:")
sql("""INSERT INTO tasks (id, family_id, member_id, title, list, date, time_mode, time_start, created_at)
       VALUES (170, 2, 5, 'Anna A', 'scheduled', '2026-12-20', 'exact', '12:00', '2026-12-01'),
              (171, 2, 5, 'Anna B', 'scheduled', '2026-12-20', 'exact', '12:00', '2026-12-01')""")
for fam in push._families_with_devices():
    push.enqueue(push.plan_family(fam, at(11, 0, 20)))
sql("UPDATE push_outbox SET payload = '{\"type\": \"weird\"}' WHERE key LIKE 'task:170:%%'")
got = tick(at(11, 0, 20))
check("the broken row failed, the other one went", any(m["title"] == "Anna B" for m in got) and
      sql("SELECT status FROM push_outbox WHERE key LIKE 'task:170:%%'") == [("failed",)], str(got))
sql("""INSERT INTO tasks (id, family_id, member_id, title, list, date, time_mode, time_start, created_at)
       VALUES (172, 2, 5, 'Anna C', 'scheduled', '2026-12-20', 'exact', '14:00', '2026-12-01')""")


def not_json(p):
    raise push.PushError("expo: not JSON")


answers.append(not_json)
tick(at(13, 0, 20))
check("a non-JSON answer: failed, not stuck in 'sending'",
      sql("SELECT status FROM push_outbox WHERE key LIKE 'task:172:%%'") == [("failed",)],
      str(sql("SELECT key, status FROM push_outbox WHERE key LIKE 'task:172:%%'")))


def crash(p):
    raise RuntimeError("bug after posting")


sql("""INSERT INTO tasks (id, family_id, member_id, title, list, date, time_mode, time_start, created_at)
       VALUES (173, 2, 5, 'Anna D', 'scheduled', '2026-12-20', 'exact', '15:00', '2026-12-01')""")
answers.append(crash)
try:
    tick(at(14, 0, 20))
except RuntimeError:
    pass
check("a crash during the call: stays 'sending' (Expo may have it), never sent again",
      sql("SELECT status FROM push_outbox WHERE key LIKE 'task:173:%%'") == [("sending",)] and
      not any(m["title"] == "Anna D" for m in tick(at(14, 1, 20))))

# Two batches; the second answer is garbage: the first is sent, the second failed,
# nothing stays 'sending'.
push.BATCH = 1
sql("""INSERT INTO tasks (id, family_id, member_id, title, list, date, time_mode, time_start, created_at)
       VALUES (174, 2, 5, 'Anna E', 'scheduled', '2026-12-20', 'exact', '17:00', '2026-12-01'),
              (175, 2, 5, 'Anna F', 'scheduled', '2026-12-20', 'exact', '17:00', '2026-12-01')""")
answers.extend([None, lambda p: {"data": "oops"}])
tick(at(16, 0, 20))
st = dict(sql("SELECT key, status FROM push_outbox WHERE key LIKE 'task:174:%%' OR key LIKE 'task:175:%%'"))
check("two batches, the second answer bad: one sent, one failed, none stuck",
      sorted(st.values()) == ["failed", "sent"], str(st))
push.BATCH = 100

print("\nSix languages:")
p = {"type": "reminder", "lead": 90, "item": {"kind": "event", "id": 1, "date": "2026-12-17",
                                             "title": "Swim", "start": "16:05"}}
outs = {lang: push.render(p, lang) for lang in push.LANGS}
check("every language renders", all(t == "Swim" and "16:05" in b for t, b in outs.values()),
      str(outs))
check("German", outs["de"][1] == "16:05 · in 1 Std. 30 Min.", outs["de"][1])
check("12-hour clock", push.render(p, "en", "12h")[1] == "4:05 PM · in 1 h 30 min")
blk = {"type": "eve", "tomorrow": True, "item": {"kind": "block", "id": 2, "date": "x",
                                                 "title": None, "block_kind": "school",
                                                 "start": "08:00"}}
check("a block without a title: its kind", push.render(blk, "fr") == ("École", "Demain à 08:00"))
day = {"type": "morning", "items": [{"title": f"t{i}", "start": None} for i in range(5)]}
check("summary: three and +2", push.render(day, "es") == ("Hoy", "t0 · t1 · t2 · +2"))

print()
if failures:
    print(f"ПРОВАЛ: {len(failures)}")
    sys.exit(1)
print("ВСЁ ПРОШЛО")
