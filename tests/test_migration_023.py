#!/usr/bin/env python3
"""
Migrations 023 (series day, chat needs can_see_all, agent_messages index)
and 024 (invitations)
on top of the schema as it was before it, with data, the way db/migrate.py
runs it (one transaction). Then the result is compared with a fresh
install (db/schema.sql now).

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_migration_023.py
"""

import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import ROOT, SEED, SEED_022, fresh_db  # noqa: E402

url = fresh_db()

import psycopg  # noqa: E402

sys.path.insert(0, str(ROOT / "app"))
import db as D  # noqa: E402

failures = []
MIG = ROOT / "db" / "migrations"
# 023 and every later one: the result must equal schema.sql as it is now.
FILES = sorted(f.name for f in MIG.glob("*.sql") if f.name >= "023")


def check(name, cond, detail=""):
    print(f"  {'✓' if cond else '✗'} {name}" + ("" if cond else f"\n      {detail}"))
    if not cond:
        failures.append(name)


def old_schema() -> str:
    """db/schema.sql before the first of FILES (the parent of the commit that added it)."""
    r = subprocess.run(["git", "log", "--format=%H", "--", str(MIG / FILES[0])],
                       cwd=ROOT, capture_output=True, text=True, check=True)
    first = (r.stdout.strip().splitlines() or [""])[-1]
    ref = f"{first}^" if first else "HEAD"
    return subprocess.run(["git", "show", f"{ref}:db/schema.sql"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout


def shape(c):
    cols = c.execute("""SELECT table_name, column_name, data_type, is_nullable, column_default
                          FROM information_schema.columns WHERE table_schema = 'public'
                         ORDER BY table_name, column_name""").fetchall()
    idx = c.execute("""SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'
                        ORDER BY indexname""").fetchall()
    cons = c.execute("""SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid)
                          FROM pg_constraint WHERE connamespace = 'public'::regnamespace
                         ORDER BY 1, 2""").fetchall()
    trg = c.execute("""SELECT event_object_table, trigger_name, event_manipulation
                         FROM information_schema.triggers ORDER BY 1, 2, 3""").fetchall()
    return cols, idx, cons, trg


today = date.today()
print("\nMigration 023 on top of the old schema")
with psycopg.connect(url, autocommit=True) as c:
    c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    c.execute(old_schema())
    c.execute(SEED)
    c.execute(SEED_022)
    tpl = c.execute("""INSERT INTO task_templates (family_id, member_id, title, weekdays, time_mode, daypart)
                       VALUES (1, 1, 'Теннис', '{0,1,2,3,4,5,6}', 'daypart', 'evening') RETURNING id""").fetchone()[0]
    for i in range(3):
        c.execute("""INSERT INTO tasks (family_id, member_id, title, list, template_id, date, time_mode, daypart,
                                        carry_over)
                     VALUES (1, 1, 'Теннис', 'scheduled', %s, %s, 'daypart', 'evening', FALSE)""",
                  (tpl, today + timedelta(days=i + 1)))
with psycopg.connect(url) as c:
    for f in FILES:
        c.execute((MIG / f).read_text())
with psycopg.connect(url, autocommit=True) as c:
    n = c.execute("SELECT count(*) FROM tasks WHERE series_day = date AND template_id = %s",
                  (tpl,)).fetchone()[0]
    check("день серии заполнен у старых дел серии", n == 3, str(n))
    try:
        c.execute("UPDATE members SET can_see_all = FALSE, can_message_agent = TRUE "
                  "WHERE name = 'Сева'")
        ok = False
    except psycopg.errors.CheckViolation:
        ok = True
    check("без «видеть всех» нет чата (CHECK)", ok)
    migrated = shape(c)

print("\nПеренос дела серии после миграции")
d1, d2, d3 = (today + timedelta(days=i) for i in (1, 2, 3))
with psycopg.connect(url, autocommit=True) as c:
    c.execute("UPDATE tasks SET date = %s WHERE template_id = %s AND date = %s", (d3, tpl, d1))
D.DSN = url
D.expand_templates(today, 5)
with psycopg.connect(url, autocommit=True) as c:
    on_d1 = c.execute("SELECT count(*) FROM tasks WHERE template_id = %s AND date = %s",
                      (tpl, d1)).fetchone()[0]
    check("развёртка не создаёт перенесённый день снова", on_d1 == 0, str(on_d1))
    try:
        c.execute("UPDATE tasks SET date = %s WHERE template_id = %s AND series_day = %s",
                  (d3, tpl, d2))
        ok = True
    except psycopg.errors.UniqueViolation:
        ok = False
    check("перенос на день, где уже есть дело серии, не падает", ok)

print("\nУстановка с нуля даёт ту же схему")
fresh_db()
with psycopg.connect(url, autocommit=True) as c:
    fresh = shape(c)
for i, what in enumerate(["колонки", "индексы", "ограничения", "триггеры"]):
    a, b = set(migrated[i]), set(fresh[i])
    check(f"те же {what}", a == b, f"только после миграции: {sorted(a - b)}\n"
          f"      только с нуля: {sorted(b - a)}")

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
