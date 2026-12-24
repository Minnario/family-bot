#!/usr/bin/env python3
"""
app/jobs.py without the bot (night 24.12, step 1): series of every
family, harmless next to the bot's own expansion, one family's failure
never stops the others, a restart doubles nothing.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_jobs.py
"""

import sys
import threading
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

fresh_db()

import db  # noqa: E402
import jobs  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(f"  {'✓' if ok else '✗'} {name}" + ("" if ok else f": {detail}"))
    if not ok:
        failures.append(name)


def q(sql, args=()):
    with db.connect() as c:
        return c.execute(sql, args).fetchall()


# Every day, both families (family 2 has no Telegram chat at all).
for fid, mid, title in ((1, 1, "зарядка"), (2, 5, "yoga")):
    with db.connect() as c:
        c.execute("""INSERT INTO task_templates (family_id, member_id, title, weekdays,
                                                 time_mode, time_start)
                     VALUES (%s, %s, %s, '{0,1,2,3,4,5,6}', 'exact', '07:00')""",
                  (fid, mid, title))

TODAY = date(2026, 12, 24)
print("Two expansions at the same moment (the bot and jobs.py):")
barrier = threading.Barrier(4)
errors = []


def run(fn):
    try:
        barrier.wait()
        fn()
    except Exception as exc:          # pragma: no cover - reported below
        errors.append(repr(exc))


threads = [threading.Thread(target=run, args=(lambda: db.expand_templates(TODAY),)),
           threading.Thread(target=run, args=(lambda: jobs.expand_all(TODAY),)),
           threading.Thread(target=run, args=(lambda: db.expand_templates(TODAY),)),
           threading.Thread(target=run, args=(lambda: jobs.expand_all(TODAY),))]
for t in threads:
    t.start()
for t in threads:
    t.join()
check("no error in any of them", not errors, str(errors))
rows = q("""SELECT family_id, count(*) AS n, count(DISTINCT series_day) AS days
              FROM tasks WHERE template_id IS NOT NULL GROUP BY family_id ORDER BY family_id""")
check("each family: 14 days, each once",
      [(r["family_id"], r["n"], r["days"]) for r in rows] == [(1, 14, 14), (2, 14, 14)], str(rows))

print("\nA restart (or the next day's run) doubles nothing:")
made = jobs.expand_all(TODAY)
check("second run creates nothing", made == {1: 0, 2: 0}, str(made))
runner = jobs.Runner()
runner.tick(datetime(2026, 12, 24, 1, 0, tzinfo=timezone.utc))
check("the first tick after a start expands", runner.expanded == TODAY, str(runner.expanded))
runner.tick(datetime(2026, 12, 25, 2, 0, tzinfo=timezone.utc))
check("next day before 03:30: not yet", runner.expanded == TODAY, str(runner.expanded))
runner.tick(datetime(2026, 12, 25, 3, 31, tzinfo=timezone.utc))
check("next day after 03:30: expanded", runner.expanded == date(2026, 12, 25))
n = q("SELECT count(*) AS n FROM tasks WHERE template_id IS NOT NULL AND family_id = 1")[0]["n"]
check("one new day per family, not a doubled window", n == 15, str(n))

print("\nA failure in one family does not stop the others:")
real = db.expand_templates


def broken(start, days=db.EXPAND_DAYS, family_id=None):
    if family_id == 1:
        raise RuntimeError("bad row in family 1")
    return real(start, days, family_id=family_id)


db.expand_templates = broken
try:
    made = jobs.expand_all(date(2026, 12, 27))
finally:
    db.expand_templates = real
check("family 2 expanded, family 1 missing from the result",
      made.get(2) == 2 and 1 not in made, str(made))

print("\nA failed family is tried again soon, not tomorrow:")
db.expand_templates = broken
try:
    r3 = jobs.Runner()
    r3.tick(datetime(2026, 12, 29, 9, 0, tzinfo=timezone.utc))
    check("not marked as expanded", r3.expanded is None and r3.retry_at is not None)
    r3.tick(datetime(2026, 12, 29, 9, 5, tzinfo=timezone.utc))
    check("not hammered every minute", r3.expanded is None)
finally:
    db.expand_templates = real
r3.tick(datetime(2026, 12, 29, 9, 16, tzinfo=timezone.utc))
check("15 minutes later it works", r3.expanded == date(2026, 12, 29))
real_ids = jobs.family_ids


def down():
    raise RuntimeError("database down")


jobs.family_ids = down
pushed = []
try:
    r4 = jobs.Runner(push=lambda now: pushed.append(now))
    r4.tick(datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc))
finally:
    jobs.family_ids = real_ids
check("database down: no crash, push still ran", r4.expanded is None and len(pushed) == 1)

print("\nA broken family does not stop the deletion of closed families:")
calls = []
real_purge = jobs.purge_closed
jobs.purge_closed = lambda: calls.append(1) or []
db.expand_templates = broken
try:
    r5 = jobs.Runner()
    r5.tick(datetime(2026, 12, 30, 9, 0, tzinfo=timezone.utc))
    r5.tick(datetime(2026, 12, 30, 9, 20, tzinfo=timezone.utc))
    check("purged once that day although family 1 keeps failing", calls == [1], str(calls))
    check("the retry asks only the failed family", r5.failed == [1], str(r5.failed))
finally:
    db.expand_templates = real
    jobs.purge_closed = real_purge

print("\nThe next day starts over with every family:")
db.expand_templates = broken
try:
    r6 = jobs.Runner()
    r6.tick(datetime(2027, 1, 5, 9, 0, tzinfo=timezone.utc))
    check("day 1: family 1 failed", r6.failed == [1])
    seen = []
    db.expand_templates = lambda start, days=14, family_id=None: seen.append(family_id) or 0
    r6.tick(datetime(2027, 1, 6, 9, 0, tzinfo=timezone.utc))
    check("day 2: all families, not only the old failure", sorted(seen) == [1, 2], str(seen))
finally:
    db.expand_templates = real
with db.connect() as c:
    c.execute("INSERT INTO push_outbox (family_id, member_id, key, due_at, payload, status) "
              "VALUES (1, 1, 'old', NOW() - INTERVAL '40 days', '{}', 'sent'), "
              "(1, 1, 'new', NOW(), '{}', 'sent')")
check("push rows older than 30 days go", jobs.purge_outbox() == 1)

print("\nThe real loop starts, ticks and stops on SIGTERM:")
import os  # noqa: E402
import signal  # noqa: E402
import subprocess  # noqa: E402
import time as clock  # noqa: E402
env = dict(os.environ, APP_PUSH="off")
proc = subprocess.Popen([sys.executable, str(Path(jobs.__file__))], env=env,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
clock.sleep(4)
proc.send_signal(signal.SIGTERM)
out, _ = proc.communicate(timeout=20)
check("exit 0 and 'jobs stopped', no traceback",
      proc.returncode == 0 and "jobs stopped" in out and "Traceback" not in out, out[-800:])

print("\nA push failure does not stop the expansion:")


def bad_push(now):
    raise RuntimeError("expo down")


r2 = jobs.Runner(push=bad_push)
r2.tick(datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc))
check("expanded despite the push error", r2.expanded == date(2026, 12, 28))

print("\nPush is off unless APP_PUSH says on:")
import os  # noqa: E402
os.environ.pop("APP_PUSH", None)
check("unset: off", not jobs.push_on())
os.environ["APP_PUSH"] = "on"
check("on: on", jobs.push_on())
os.environ.pop("APP_PUSH", None)

print()
if failures:
    print(f"ПРОВАЛ: {len(failures)}")
    sys.exit(1)
print("ВСЁ ПРОШЛО")
