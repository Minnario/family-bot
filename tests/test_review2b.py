#!/usr/bin/env python3
"""
What review 2 left (night 24.12, step 5):
  * finding 7: a resend of a failed chat message counts in the limits;
  * finding 14: one new family cannot take the whole shared new-family limit;
  * finding 15: one refused reminder does not stop the family's others;
  * an invitation letter is sent only after the invitation is saved, and
    a failed letter leaves the old invitation and the member as they were;
  * the limit of 10 invitations a day holds when two arrive at once.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_review2b.py
"""

import asyncio
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

url = fresh_db()

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import mailer  # noqa: E402
import scheduler  # noqa: E402
from agent import store  # noqa: E402
from api import auth, chatdb, limits  # noqa: E402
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


print("Finding 7: a resend counts again")
limits.MEMBER_PER_HOUR = 3
mid, _ = chatdb.admit(1, 1, "hi", "hi", "c1", 300)
chatdb.set_status(1, mid, "failed") if hasattr(chatdb, "set_status") else \
    sql("UPDATE app_chat_messages SET status = 'failed' WHERE id = %s", (mid,))
check("the first resend: ok", chatdb.claim_retry(1, 1, mid, 300) == ("ok", None))
check("its weight is counted again", sql("SELECT weight FROM app_chat_messages WHERE id = %s",
                                         (mid,)) == [(2,)])
sql("UPDATE app_chat_messages SET status = 'failed' WHERE id = %s", (mid,))
check("second resend: ok (3 of 3)", chatdb.claim_retry(1, 1, mid, 300)[0] == "ok")
sql("UPDATE app_chat_messages SET status = 'failed' WHERE id = %s", (mid,))
claim, wait = chatdb.claim_retry(1, 1, mid, 300)
check("third resend: over the hour limit", claim == "limited" and wait and wait > 0,
      str((claim, wait)))
check("the message stays failed (not running)",
      sql("SELECT status FROM app_chat_messages WHERE id = %s", (mid,)) == [("failed",)])
limits.MEMBER_PER_HOUR = 20

print("\nFinding 14: one new family, its own daily part")
sql("UPDATE families SET trial_ends_at = NOW() + INTERVAL '7 days' WHERE id = 2")
os.environ["APP_AI_TRIAL_FAMILY_PER_DAY"] = "2"
got = []
for i in range(3):
    got.append(chatdb.admit(2, 5, f"m{i}", f"m{i}", f"t{i}", 300))
    if got[-1][0]:      # one turn at a time: answer it before the next
        sql("UPDATE app_chat_messages SET status = 'answered' WHERE id = %s", (got[-1][0],))
check("two pass, the third waits a day's window", got[0][0] and got[1][0] and got[2][0] is None
      and got[2][1] > 3600,
      str(got))
mid1, _ = chatdb.admit(1, 2, "x", "x", "o1", 300)
check("the owner's family (no trial) is not touched", mid1 is not None)
os.environ.pop("APP_AI_TRIAL_FAMILY_PER_DAY")

print("\nFinding 15: one refused reminder, the others still go")
store.link_chat(-777, 1, is_main=True)
sql("""INSERT INTO tasks (family_id, member_id, title, list, date, time_mode, time_start)
       VALUES (1, 1, 'first', 'scheduled', '2026-12-17', 'exact', '16:00'),
              (1, 1, 'second', 'scheduled', '2026-12-17', 'exact', '16:00')""")


class Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        if "first" in text and not any("first" in t for t in self.sent):
            self.sent.append("refused: first")
            raise RuntimeError("Telegram refused")
        self.sent.append(text)

        class M:
            message_id = len(self.sent)
        return M()


bot = Bot()
asyncio.run(scheduler.family_reminders(bot, datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc)))
check("the second was sent after the first failed", any("second" in t for t in bot.sent),
      str(bot.sent))
asyncio.run(scheduler.family_reminders(bot, datetime(2026, 12, 17, 15, 1, tzinfo=timezone.utc)))
check("the failed one is tried again in its window",
      any("first" in t and not t.startswith("refused") for t in bot.sent), str(bot.sent))
check("the sent one is not sent twice", sum("second" in t for t in bot.sent) == 1)

print("\nInvitations: the letter after the commit; a failed letter undoes")
os.environ["RESEND_API_KEY"] = "test-key"
ACC = {"vova": ("vova@example.com", 1)}
auth._decode = lambda tok: {"iss": auth.ISSUER, "sub": "uid-" + tok, "email": ACC[tok][0],
                            "email_verified": True}
sql("UPDATE members SET email = 'vova@example.com' WHERE id = 1")
sql("INSERT INTO app_accounts (firebase_uid, email, member_id) VALUES ('uid-vova', "
    "'vova@example.com', 1)")
client = TestClient(app)
H = {"Authorization": "Bearer vova"}
seen_rows = []
fail = []


def fake_post(payload):
    # A separate connection: only what is committed is visible.
    seen_rows.append(sql("SELECT count(*) FROM invitations WHERE email = %s AND "
                         "cancelled_at IS NULL", (payload["to"][0] if isinstance(
                             payload["to"], list) else payload["to"],))[0][0])
    if fail:
        fail.pop()
        raise mailer.MailError("provider said no")


mailer._post = fake_post
r = client.post("/family/members", json={"name": "Дядя", "kind": "adult"}, headers=H)
UNCLE = r.json()["id"]
r = client.post(f"/family/members/{UNCLE}/invitation", json={"email": "uncle@example.com"},
                headers=H)
check("sent", r.status_code == 200, r.text)
check("at the moment of sending the invitation was already saved", seen_rows == [1], seen_rows)
first = sql("SELECT id FROM invitations WHERE member_id = %s AND cancelled_at IS NULL", (UNCLE,))
fail.append(1)
r = client.post(f"/family/members/{UNCLE}/invitation", json={"email": "uncle2@example.com"},
                headers=H)
check("a failed letter: 503 mail_failed", r.status_code == 503 and
      r.json()["error"] == "mail_failed", r.text)
check("the old invitation is live again, the new one gone",
      sql("SELECT id FROM invitations WHERE member_id = %s AND cancelled_at IS NULL",
          (UNCLE,)) == first and
      sql("SELECT count(*) FROM invitations WHERE email = 'uncle2@example.com'") == [(0,)])
check("the member keeps the old address", sql("SELECT email FROM members WHERE id = %s",
                                              (UNCLE,)) == [("uncle@example.com",)])

print("\nInvitations: the daily limit in a race")
ids = []
for i in range(2):
    r = client.post("/family/members", json={"name": f"Гость{i}", "kind": "adult"}, headers=H)
    ids.append(r.json()["id"])
# 9 of 10 used today (the uncle's one counts).
for i in range(8):
    sql("INSERT INTO invitations (family_id, member_id, email, token_hash, expires_at, cancelled_at) "
        "VALUES (1, %s, %s, %s, NOW() + INTERVAL '7 days', NOW())", (UNCLE, f"x{i}@e.com", f"h{i}"))
check("9 today", sql("SELECT count(*) FROM invitations WHERE family_id = 1")[0][0] == 9)
barrier = threading.Barrier(2)
codes = []


def go(n):
    barrier.wait()
    rr = client.post(f"/family/members/{ids[n]}/invitation",
                     json={"email": f"guest{n}@example.com"}, headers=H)
    codes.append(rr.status_code)


ts = [threading.Thread(target=go, args=(n,)) for n in range(2)]
for t in ts:
    t.start()
for t in ts:
    t.join()
check("one passes, the other gets 429", sorted(codes) == [200, 429], str(codes))
check("never more than 10 a day", sql("SELECT count(*) FROM invitations WHERE family_id = 1")[0][0]
      == 10)

print()
if failures:
    print(f"ПРОВАЛ: {len(failures)}")
    sys.exit(1)
print("ВСЁ ПРОШЛО")
