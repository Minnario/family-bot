#!/usr/bin/env python3
"""
docs/delete-now.md: a confirmed deletion of a person or a family is final.

A person: their own tasks never become family ones, tasks for two stay
for the other. A family: gone at once, its people can still sign in, a new
family gets the old trial, no more than 3 a day. A deletion in the middle
of a chat turn or of the nightly series breaks nothing. Fake model, token
check replaced, no network.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_delete_now.py
"""

import os
import sys
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).parent))
from testdb import ROOT, fresh_db  # noqa: E402

url = fresh_db()

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import db  # noqa: E402
import jobs  # noqa: E402
import push  # noqa: E402
from agent import loop, store, tools  # noqa: E402
import mailer  # noqa: E402
from api import accounts, auth, chat, chatdb, limits  # noqa: E402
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
    return sql(q, args)[0][0]


UNVERIFIED = set()
auth._decode = lambda tok: {"iss": auth.ISSUER, "sub": "uid-" + tok, "email": tok + "@example.com",
                            "email_verified": tok not in UNVERIFIED}
os.environ["APP_SIGNUP"] = "list"
os.environ["APP_SIGNUP_LIST"] = "vova@example.com,new@example.com"
client = TestClient(app)


def h(who):
    return {"Authorization": "Bearer " + who}


def req(method, path, who, body=None):
    return client.request(method, path, headers=h(who), **({} if body is None else {"json": body}))


# Family 1: Вова=1 (owner), Саша=2, Сева=3, Глеб=4. Family 2: Anna=5.
for name, mail in [("Вова", "vova"), ("Саша", "sasha"), ("Anna", "anna")]:
    sql("UPDATE members SET email = %s WHERE name = %s", (mail + "@example.com", name))
for who in ("vova", "sasha", "anna"):
    req("GET", "/me", who)
sql("UPDATE members SET is_admin = TRUE, telegram_user_id = 222 WHERE id = 2")
sql("UPDATE members SET telegram_user_id = 111 WHERE id = 1")
store.link_chat(-100, 1, is_main=True)
store.link_chat(-200, 2, is_main=True)

# --- every reference to members is looked at ----------------------------
print("\nForeign keys to members")
SET_NULL = {f"{t}.{c}" for t, c in sql("""
    SELECT conrelid::regclass::text, a.attname FROM pg_constraint k
      JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = k.conkey[1]
     WHERE k.contype = 'f' AND k.confrelid = 'members'::regclass AND k.confdeltype = 'n'""")}
# Handled in accounts._delete_member, or only "who did it" of a row that stays.
KNOWN = {"tasks.member_id", "tasks.partner_member_id", "task_templates.member_id",
         "pending_actions.member_id", "agent_messages.member_id", "app_chat_messages.member_id",
         "goals.lead_member_id", "family_notes.created_by", "invitations.invited_by",
         "members.removed_by", "member_removals.removed_by", "families.closed_by"}
check("no new SET NULL reference: add it to accounts._delete_member first", SET_NULL == KNOWN,
      str(SET_NULL ^ KNOWN))

# --- a person ------------------------------------------------------------
print("\nDELETE /family/members/2 (Саша)")
D = date.today()
TASK = """INSERT INTO tasks (family_id, member_id, partner_member_id, title, list, date, time_mode,
                             status) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"""
for mid, partner, title, day, status in [
        (2, None, "own past", D - timedelta(days=9), "done"),
        (2, None, "own future", D + timedelta(days=9), "pending"),
        (2, None, "own cancelled", D, "cancelled"),
        (2, None, "own undated", None, "pending"),
        (2, 1, "with vova past", D - timedelta(days=5), "done"),
        (1, 2, "vova with her", D + timedelta(days=5), "pending"),
        (1, None, "vova only", D, "pending"), (None, None, "family", D, "pending")]:
    sql(TASK, (1, mid, partner, title, "scheduled" if day else "backlog", day,
               "allday" if day else "undated", status))
sql(TASK, (2, 5, None, "anna own", "scheduled", D, "allday", "pending"))
for mid, title in ((2, "her series"), (1, "his series")):
    sql("INSERT INTO task_templates (family_id, member_id, title, weekdays, time_mode) "
        "VALUES (1, %s, %s, '{0,1,2,3,4,5,6}', 'allday')", (mid, title))
db.expand_templates(D, 3, family_id=1)
sql("INSERT INTO goals (family_id, title, member_id, lead_member_id, per_week, duration_min) VALUES "
    "(1, 'her goal', 2, NULL, 2, 30), (1, 'seva goal', 3, 2, 2, 30)")
sql("INSERT INTO blocks (family_id, member_id, kind, date, time_start, time_end) "
    "VALUES (1, 2, 'work', %s, '09:00', '17:00')", (D,))
sql("INSERT INTO family_notes (family_id, member_id, text, created_by) VALUES "
    "(1, 2, 'about her', 1), (1, 4, 'about gleb', 2), (1, NULL, 'about all', 2)")
sql("INSERT INTO family_rules (family_id, member_id, kind, weekdays) VALUES (1, 2, 'no_day', '{6}')")
sql("INSERT INTO pauses (family_id, scope_person, reason) VALUES (1, 'sasha', 'ill'), (1, 'gleb', 'x')")
sql("""INSERT INTO pending_actions (family_id, member_id, kind, payload, summary) VALUES
       (1, 1, 'add_blocks', '{"member_id": 2, "shifts": []}', 'shifts for her'),
       (1, 1, 'apply_plan', '{"sessions": [{"member_id": 3, "lead_id": 2}]}', 'plan with her'),
       (1, 2, 'cancel_tasks', '{"task_ids": []}', 'asked by her'),
       (1, 1, 'add_blocks', '{"member_id": 3, "shifts": [{"n": 2}]}', 'for seva')""")
for mid, who in ((2, "her"), (1, "his")):
    uid = chatdb.insert_user(1, mid, f"{who} app", f"{who} app", f"c-{who}", status="answered")
    chatdb.insert_reply(1, uid, f"answer {who}", f"answer {who}", [], [], [])
    store.save_turn(1, -100, mid, f"{who} tg", f"tg answer {who}")
LOG = [(-100, "old tg", {"agent": True, "member": "Sasha", "usd": 1}),
       (0, "old app", {"agent": True, "app": True, "family_id": 1, "member": "Саша", "usd": 1}),
       (0, "her app", {"agent": True, "app": True, "family_id": 1, "error": "agent_timeout"}),
       (222, "private, failed", {"agent": True, "error": "timeout"}),
       (-100, "new tg", {"agent": True, "member": "Саша", "member_id": 2, "usd": 1})]
KEEP = [(-100, "vova tg", {"agent": True, "member": "Вова"}),
        (-100, "another Sasha now", {"agent": True, "member": "Саша", "member_id": 99}),
        (-200, "family 2's Sasha", {"agent": True, "member": "Саша"}),
        (0, "her app", {"agent": True, "app": True, "family_id": 2, "error": "agent_timeout"})]
for row in LOG + KEEP:
    db.log_message(*row)
sql("INSERT INTO devices (token, account_id, platform) SELECT 'ExpoPushToken[sasha-000000001]', id, "
    "'ios' FROM app_accounts WHERE member_id = 2")
sql("INSERT INTO push_tickets (ticket_id, token) VALUES ('t', 'ExpoPushToken[sasha-000000001]')")


def family2():
    out = {}
    for t, in sql("SELECT table_name FROM information_schema.columns WHERE column_name = 'family_id' "
                  "AND table_schema = 'public' ORDER BY 1"):
        out[t] = sql(f"SELECT x::text FROM {t} x WHERE family_id = 2 ORDER BY 1")
    return out


other = family2()
r = req("GET", "/family/members/2/removal", "vova")
check("preview: past tasks too, cancelled ones not", r.status_code == 200 and r.json() == {
    "member_id": 2, "tasks": 6, "past_tasks": 1, "shared_tasks": 2, "series": 1, "blocks": 1,
    "goals": 1, "notes": 1, "messages": 2}, r.text)
family_before = one("SELECT count(*) FROM tasks WHERE family_id = 1 AND member_id IS NULL")
check("another family's admin: 404", req("DELETE", "/family/members/2", "anna").status_code == 404)
r = req("DELETE", "/family/members/2", "vova")
check("deleted", r.status_code == 200 and r.json()["removed"] == 2 and r.json()["restore_days"] == 0,
      r.text)
check("the row is gone", one("SELECT count(*) FROM members WHERE id = 2") == 0)
check("no own task became a family one", one(
    "SELECT count(*) FROM tasks WHERE family_id = 1 AND member_id IS NULL") == family_before == 1)
left = dict(sql("SELECT title, member_id FROM tasks WHERE family_id = 1 AND template_id IS NULL"))
check("own tasks gone, tasks for two stay with Вова, past ones too", left == {
    "with vova past": 1, "vova with her": 1, "vova only": 1, "family": None}, str(left))
check("nobody is a partner any more", one("SELECT count(*) FROM tasks WHERE partner_member_id "
                                          "IS NOT NULL") == 0)
check("her series is gone, his stays",
      sql("SELECT title FROM task_templates WHERE family_id = 1") == [("his series",)])
check("goals: hers gone, Seva's stays without a leader",
      sql("SELECT title, lead_member_id FROM goals") == [("seva goal", None)])
check("busy times, rules, pauses", (one("SELECT count(*) FROM blocks"), one(
    "SELECT count(*) FROM family_rules"), sql("SELECT scope_person::text FROM pauses"))
    == (0, 0, [("gleb",)]))
check("notes about her gone, notes she wrote about others stay",
      sorted(t for t, in sql("SELECT text FROM family_notes")) == ["about all", "about gleb"])
check("proposals of her and about her gone",
      sql("SELECT summary FROM pending_actions") == [("for seva",)])
check("her app chat and the answers gone, his stays", sorted(
    t for t, in sql("SELECT text FROM app_chat_messages")) == ["answer his", "his app"])
check("the same in Telegram", sorted(
    t for t, in sql("SELECT content FROM agent_messages")) == ["his tg", "tg answer his"])
rows = sql("SELECT chat_id, raw_text, parsed FROM message_log ORDER BY id")
check("the journal: only numbers left of her turns", all(
    c == 0 and t == "" and set(p) <= {"agent", "app", "usd"} for c, t, p in rows[:len(LOG)]), str(rows))
check("the journal: everybody else's turns are whole", rows[len(LOG):] == KEEP, str(rows[len(LOG):]))
check("sign-in, phone and push tickets gone", (one(
    "SELECT count(*) FROM app_accounts WHERE firebase_uid = 'uid-sasha'"), one(
    "SELECT count(*) FROM devices"), one("SELECT count(*) FROM push_tickets")) == (0, 0, 0))
check("family 2 is untouched", family2() == other)
check("again: 404", req("DELETE", "/family/members/2", "vova").status_code == 404)
check("GET /family: removed is empty", req("GET", "/family", "vova").json()["removed"] == [])
check("POST …/restore is gone: 404",
      req("POST", "/family/members/2/restore", "vova").status_code == 404)
check("her token: 403 not_invited", req("GET", "/me", "sasha").json() == {"error": "not_invited"})
check("the owner became the target meanwhile: not deleted", accounts.delete_member(1, 1) is False)

print("\nThe same address can be invited again")
letters = []
mailer.configured, mailer.send = (lambda: True), (lambda to, letter: letters.append(letter))
os.environ["RESEND_API_KEY"] = "test"


def invite(name, mail):
    mid = req("POST", "/family/members", "vova", {"name": name, "kind": "adult"}).json()["id"]
    return mid, req("POST", f"/family/members/{mid}/invitation", "vova", {"email": mail})


mid, r = invite("Саша", "sasha@example.com")
check("a new person, the same name and address", r.status_code == 200, r.text)
r = req("POST", "/invitations/accept", "sasha", {})
check("the old account joins", r.status_code == 200 and r.json()["member"]["id"] == mid, r.text)
sent = 1
while sent < 20:
    req("DELETE", f"/family/members/{mid}", "vova")
    mid, r = invite("Саша", "sasha@example.com")
    if r.status_code != 200:
        break
    sent += 1
check("deleting people does not give back the letters of the day (10)",
      sent == 10 and r.json()["error"] == "invite_limit", f"{sent} {r.text}")
req("DELETE", f"/family/members/{mid}", "vova")

# --- AI limits -------------------------------------------------------------
print("\nMessages of deleted people and families still count for the day")
real_family = limits.FAMILY_PER_DAY
used = one("SELECT (SELECT count(*) FROM app_chat_messages WHERE role = 'user' AND family_id = 1) "
           "+ (SELECT count(*) FROM spent_limits WHERE kind = 'ai' AND family_id = 1)")
limits.FAMILY_PER_DAY = used
check("the family's limit", used == 2 and chatdb.admit(1, 1, "x", "x", "lim", 600)[0] is None, used)
limits.FAMILY_PER_DAY = used + 1
check("and one place more", chatdb.admit(1, 1, "x", "x", "lim", 600)[0] is not None)
limits.FAMILY_PER_DAY = real_family
sql("UPDATE app_chat_messages SET status = 'failed' WHERE status = 'running'")


# --- in the middle of a chat turn -------------------------------------------
def usage():
    return NS(input_tokens=100, output_tokens=20, cache_read_input_tokens=0,
              cache_creation_input_tokens=0)


def say(text):
    return NS(content=[NS(type="text", text=text)], stop_reason="end_turn", usage=usage())


class Model:
    """Answers after running `during` once: the deletion happens inside the turn."""

    def __init__(self, during, *script):
        self.during, self.script, self.messages = during, list(script), self

    def create(self, **kw):
        if self.during:
            fn, self.during = self.during, None
            fn()
        return self.script.pop(0) if self.script else say("ok")


print("\nA person deleted in the middle of their chat turn")
sql("INSERT INTO members (family_id, name, sort_order, can_use_app, can_message_agent, can_edit_tasks, "
    "email, telegram_user_id) VALUES (1, 'Kate', 8, TRUE, TRUE, TRUE, 'kate@example.com', 333)")
KATE = one("SELECT id FROM members WHERE name = 'Kate'")
req("GET", "/me", "kate")
add = NS(content=[NS(type="tool_use", id="t1", name="create_task", input={
    "title": "ghost task", "member": "Kate", "day": "tomorrow"})], stop_reason="tool_use", usage=usage())
chat._client = Model(None, add, say("done"))
req("POST", "/chat", "kate", {"text": "add a task", "client_id": "k0"})
check("(control: while she is there, the same call adds the task)",
      one("SELECT count(*) FROM tasks WHERE title = 'ghost task'") == 1)
sql("DELETE FROM tasks WHERE title = 'ghost task'")
n_log = one("SELECT count(*) FROM message_log")
chat._client = Model(lambda: accounts.delete_member(1, KATE), add, say("done"))
r = req("POST", "/chat", "kate", {"text": "secret words", "client_id": "k1"})
check("403 not_invited, not a crash", r.status_code == 403 and r.json()["error"] == "not_invited", r.text)
check("nothing written for her, not even as a family task",
      one("SELECT count(*) FROM tasks WHERE title = 'ghost task'") == 0)
rows = sql("SELECT raw_text, parsed::text FROM message_log ORDER BY id DESC LIMIT 1")
check("the journal has the cost, not the words", one("SELECT count(*) FROM message_log") == n_log + 1
      and rows[0][0] == "" and "ghost" not in rows[0][1] and "Kate" not in rows[0][1], str(rows))
check("no chat row of her left", one("SELECT count(*) FROM app_chat_messages WHERE text LIKE '%%secret%%' "
                                     "OR member_id IS NULL AND reply_to IS NULL") == 0)
check("the chat of the family works on", (setattr(chat, "_client", Model(None, say("hi"))) or
      req("POST", "/chat", "vova", {"text": "hello", "client_id": "v9"})).status_code == 200)

print("\nA deletion while another transaction adds a task for the person")
sql("INSERT INTO members (family_id, name, sort_order) VALUES (1, 'Tom', 9)")
TOM = one("SELECT id FROM members WHERE name = 'Tom'")
adding = psycopg.connect(url)
adding.execute(TASK, (1, TOM, None, "tom late", "scheduled", D, "allday", "pending"))
done = []
t = threading.Thread(target=lambda: done.append(accounts.delete_member(1, TOM)))
t.start()
time.sleep(0.5)
check("the deletion waits", not done)
adding.commit()
t.join(20)
adding.close()
check("then deletes the new task too: not left for the whole family", done == [True]
      and one("SELECT count(*) FROM tasks WHERE title = 'tom late'") == 0, str(done))

print("\nDeletions while the series are being expanded, again and again")
errors = []
stop = threading.Event()


def expander():
    day = D
    while not stop.is_set():
        try:
            day += timedelta(days=1)
            jobs.expand_all(day)
            push.tick()
        except Exception as exc:
            errors.append(repr(exc))


import logging  # noqa: E402
logging.disable(logging.CRITICAL)        # refused rows are logged on purpose
worker = threading.Thread(target=expander)
worker.start()
lost = 0
for i in range(15):
    fid = one("INSERT INTO families (name) VALUES ('tmp') RETURNING id")
    own = one("INSERT INTO members (family_id, name, is_owner) VALUES (%s, 'o', TRUE) RETURNING id", (fid,))
    kid = one("INSERT INTO members (family_id, name) VALUES (%s, 'k') RETURNING id", (fid,))
    for m in (own, kid):
        sql("INSERT INTO task_templates (family_id, member_id, title, weekdays, time_mode) "
            "VALUES (%s, %s, 'tmp series', '{0,1,2,3,4,5,6}', 'allday')", (fid, m))
    time.sleep(0.02)
    try:
        ok = accounts.delete_member(fid, kid)
        lost += one("SELECT count(*) FROM tasks WHERE family_id = %s AND member_id IS NULL", (fid,))
        ok = ok and accounts.delete_family(fid, own, "tmp") is None
    except Exception as exc:
        ok = False
        errors.append(repr(exc))
    if not ok:
        errors.append(f"round {i} refused")
stop.set()
worker.join(30)
logging.disable(logging.NOTSET)
check("no error on either side", not errors, str(errors[:3]))
check("no person's task was left to the family", lost == 0, str(lost))
check("jobs go on for the others", 1 in jobs.expand_all(D))

# --- a family --------------------------------------------------------------
print("\nThe family deleted in the middle of a chat turn")
UNVERIFIED.add("gran")
sql("INSERT INTO members (family_id, name, sort_order, can_use_app) VALUES (1, 'Gran', 10, TRUE)")
sql("INSERT INTO app_accounts (firebase_uid, email, member_id, by_invitation) "
    "SELECT 'uid-gran', 'gran@example.com', id, TRUE FROM members WHERE name = 'Gran'")
check("(Gran joined by an invitation, unverified)", req("GET", "/me", "gran").status_code == 200)
other = family2()
chat._client = Model(lambda: accounts.delete_family(1, 1, "Test Family"), add, say("done"))
r = req("POST", "/chat", "vova", {"text": "last words", "client_id": "v10"})
check("403 not_invited, not a crash", r.status_code == 403 and r.json()["error"] == "not_invited", r.text)
check("the family is gone", one("SELECT count(*) FROM families WHERE id = 1") == 0)
check("its words are gone", one("SELECT count(*) FROM message_log WHERE raw_text LIKE '%%last words%%' "
                                "OR parsed->>'family_id' = '1'") == 0)
check("family 2 is untouched", family2() == other)
try:
    tools.Ctx.build(1, 1)
    ok = False
except tools.ToolError:
    ok = True
check("the bot's turn for it: a refusal the bot handles", ok)
check("jobs and push go on", 2 in jobs.expand_all(D) and push.tick() == 0)

print("\nSigned in, without a family")
r = req("GET", "/account", "vova")
check("GET /account: no_family, may create one and delete the account", r.json() == {
    "email": "vova@example.com", "state": "no_family", "can_create_family": True,
    "can_delete_account": True}, r.text)
new_me = req("GET", "/me", "new")
r = req("GET", "/me", "vova")
check("GET /me: the same as for a new person", (r.status_code, r.json())
      == (new_me.status_code, new_me.json()) == (403, {"error": "not_invited"}), r.text)
for who in ("vova", "new", "gran"):
    r = req("DELETE", "/account", who)
    check(f"DELETE /account ({who}): ok", r.status_code == 200 and r.json() == {"ok": True}, r.text)

# --- creating again ----------------------------------------------------------
print("\nA new family: the old trial, 3 a day")
BODY = {"name": "Again", "my_name": "Vova", "timezone": "Europe/Dublin"}


def create(who):
    return req("POST", "/family", who, BODY)


def trial(who):
    return one("SELECT f.trial_ends_at FROM families f JOIN members m ON m.family_id = f.id "
               "JOIN app_accounts a ON a.member_id = m.id WHERE a.firebase_uid = %s", ("uid-" + who,))


def drop(who):
    return req("DELETE", "/family", who, {"confirm": "Again"}).status_code


check("first", create("new").status_code == 200)
first = trial("new")
sql("UPDATE account_families SET trial_ends_at = trial_ends_at - INTERVAL '6 days'")
sql("UPDATE families SET trial_ends_at = trial_ends_at - INTERVAL '6 days' WHERE name = 'Again'")
first = trial("new")
fid = one("SELECT id FROM families WHERE name = 'Again'")
owner = one("SELECT id FROM members WHERE family_id = %s", (fid,))
chatdb.insert_user(fid, owner, "hi", "hi", "n1", status="answered")
check("a repeat makes nothing", create("new").status_code == 200
      and one("SELECT count(*) FROM account_families") == 1)
check("deleted", drop("new") == 200)
check("second: the same end of the trial", create("new").status_code == 200 and trial("new") == first)
os.environ["APP_AI_NEW_FAMILIES_PER_DAY"] = "1"
m = one("SELECT member_id FROM app_accounts WHERE firebase_uid = 'uid-new'")
fid = one("SELECT family_id FROM members WHERE id = %s", (m,))
check("the shared AI limit of new families remembers the deleted one",
      chatdb.admit(fid, m, "x", "x", "n2", 600)[0] is None)
del os.environ["APP_AI_NEW_FAMILIES_PER_DAY"]
drop("new")
check("third", create("new").status_code == 200 and trial("new") == first)
drop("new")
r = create("new")
check("fourth in a day: 429 family_limit with retry_after", r.status_code == 429
      and r.json()["error"] == "family_limit" and 80000 < r.json()["retry_after"] <= 86400, r.text)
check("another account is not held up", create("vova").status_code == 200)
check("(its trial is its own)", trial("vova") != first)
sql("UPDATE account_families SET created_at = created_at - INTERVAL '25 hours'")
check("the next day: again, the trial still the first one", create("new").status_code == 200
      and trial("new") == first)
check("no email and no uid is kept", not sql(
    "SELECT 1 FROM account_families WHERE uid_hash ~ '@|uid' OR length(uid_hash) <> 64"))
sql("INSERT INTO spent_limits (family_id, kind, at) VALUES (9, 'ai', NOW() - INTERVAL '25 hours')")
n = one("SELECT count(*) FROM spent_limits")
jobs.clean_up()
check("jobs clear yesterday's spent_limits only", one("SELECT count(*) FROM spent_limits") == n - 1)

print("\nMigration 027 fills in the families there are, deletes nobody")
counts = "SELECT (SELECT count(*) FROM families), (SELECT count(*) FROM members)"
sql("UPDATE members SET removed_at = NOW() WHERE id = 5")
before, had = sql(counts), dict(sql("SELECT uid_hash, max(trial_ends_at) FROM account_families a "
                                    "JOIN app_accounts p ON encode(sha256(convert_to(p.firebase_uid, "
                                    "'UTF8')), 'hex') = a.uid_hash GROUP BY 1"))
sql("DROP TABLE account_families; DROP TABLE spent_limits")
sql((ROOT / "db/migrations/027_delete_now.sql").read_text())
check("nobody deleted", sql(counts) == before)
got = dict(sql("SELECT uid_hash, trial_ends_at FROM account_families"))
check("one row per trial family, the hash as in the code", got == had
      and accounts.uid_hash("uid-new") in got and len(got) == 2, f"{got} {had}")

print()
if failures:
    print(f"ПРОВАЛ: {len(failures)}")
    sys.exit(1)
print("ВСЁ ПРОШЛО")
