#!/usr/bin/env python3
"""
Migration 012: no "first family" fallback in sync_owner(), pauses get a family.

Applies 012 on top of the schema as it was before it (db/schema.sql from
git branch `agent`, i.e. 001-011), with data, the same way db/migrate.py
does (one transaction). Then checks the result and that a fresh install
(db/schema.sql now) gives the same behaviour.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_migration_012.py
"""

import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import ROOT, SEED, fresh_db  # noqa: E402

url = fresh_db()

import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'✓' if cond else '✗'} {name}" + ("" if cond else f"\n      {detail}"))
    if not cond:
        failures.append(name)


def old_schema() -> str:
    """db/schema.sql before migration 012 (from the commit that added 012's parent)."""
    r = subprocess.run(["git", "log", "-1", "--format=%H", "--", "db/migrations/012_family_required.sql"],
                       cwd=ROOT, capture_output=True, text=True, check=True)
    first = r.stdout.strip()
    ref = f"{first}^" if first else "HEAD"
    return subprocess.run(["git", "show", f"{ref}:db/schema.sql"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout


def conn():
    return psycopg.connect(url, autocommit=True, row_factory=dict_row)


def refused(c, sql):
    try:
        c.execute(sql)
        return False
    except psycopg.errors.NotNullViolation:
        return True


print("\nMigration 012 on top of the old schema")
with conn() as c:
    c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    c.execute(old_schema())
    c.execute(SEED)
    check("old schema: a task with no family and no person went to the first family",
          c.execute("""INSERT INTO tasks (title, list, time_mode) VALUES ('старое', 'backlog', 'undated')
                       RETURNING family_id""").fetchone()["family_id"] == 1)
    t2 = c.execute("""INSERT INTO tasks (family_id, title, list, time_mode)
                      VALUES (2, 'дело 2', 'backlog', 'undated') RETURNING id""").fetchone()["id"]
    c.execute("INSERT INTO pauses (task_id) VALUES (%s)", (t2,))          # task of family 2
    c.execute("INSERT INTO pauses (scope_person) VALUES ('seva')")         # person of family 1
    c.execute("INSERT INTO pauses (reason) VALUES ('отпуск')")             # system-wide
    sql = (ROOT / "db" / "migrations" / "012_family_required.sql").read_text(encoding="utf-8")
with psycopg.connect(url, row_factory=dict_row) as c:                     # one transaction
    c.execute(sql)

with conn() as c:
    rows = c.execute("SELECT task_id, scope_person, reason, family_id FROM pauses ORDER BY id").fetchall()
    check("existing pauses: task's family, person's family, else the first family",
          [r["family_id"] for r in rows] == [2, 1, 1], rows)
    check("pauses.family_id is NOT NULL",
          c.execute("""SELECT is_nullable FROM information_schema.columns
                       WHERE table_name = 'pauses' AND column_name = 'family_id'""").fetchone()
          ["is_nullable"] == "NO")


def behaviour(c, label):
    check(f"{label}: task with no family and no person is refused",
          refused(c, "INSERT INTO tasks (title, list, time_mode) VALUES ('x', 'backlog', 'undated')"))
    check(f"{label}: rule with no family and no person is refused",
          refused(c, "INSERT INTO task_templates (title, weekdays, time_mode) VALUES ('x', '{1}', 'allday')"))
    fid = c.execute("""INSERT INTO tasks (title, assignee, list, time_mode)
                       VALUES ('legacy с человеком', 'seva', 'backlog', 'undated')
                       RETURNING family_id""").fetchone()["family_id"]
    check(f"{label}: legacy task with a person still gets the person's family", fid == 1, fid)
    fid = c.execute("""INSERT INTO tasks (family_id, title, list, time_mode)
                       VALUES (2, 'явная семья', 'backlog', 'undated') RETURNING family_id""").fetchone()
    check(f"{label}: explicit family is kept", fid["family_id"] == 2)
    check(f"{label}: a pause without a family is refused",
          refused(c, "INSERT INTO pauses (reason) VALUES ('x')"))


with conn() as c:
    behaviour(c, "after 012")

print("\nFresh install (db/schema.sql) behaves the same")
fresh_db()
with conn() as c:
    behaviour(c, "schema.sql")

print("\nA system-wide pause of family 1 does not hide family 2's tasks")
import db  # noqa: E402
today = date.today()
with conn() as c:
    c.execute("""INSERT INTO tasks (family_id, title, list, date, time_mode)
                 VALUES (1, 'дело семьи 1', 'scheduled', %(d)s, 'allday'),
                        (2, 'дело семьи 2', 'scheduled', %(d)s, 'allday')""", {"d": today + timedelta(days=40)})
    c.execute("INSERT INTO pauses (family_id, reason) VALUES (1, 'отпуск')")
check("family 1 paused: its task hidden", not db.tasks_beyond(today, 1))
check("family 2 not paused: its task still shown",
      [t["title"] for t in db.tasks_beyond(today, 2)] == ["дело семьи 2"])

print()
if failures:
    print(f"ПРОВАЛЕНО: {len(failures)}")
    sys.exit(1)
print("Все проверки прошли.")
