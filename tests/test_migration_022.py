#!/usr/bin/env python3
"""
Migrations 021 (new relations) and 022 (kinds, admins, rights, removals)
on top of the schema as it was before them, with the family's data, the
way db/migrate.py runs them (021 without a transaction, 022 in one). Then
the result is compared with a fresh install (db/schema.sql now).

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_migration_022.py
"""

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import ROOT, SEED, fresh_db  # noqa: E402

url = fresh_db()

import psycopg  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'✓' if cond else '✗'} {name}" + ("" if cond else f"\n      {detail}"))
    if not cond:
        failures.append(name)


def old_schema() -> str:
    """db/schema.sql before migration 021 (the parent of the commit that added it)."""
    r = subprocess.run(["git", "log", "--format=%H", "--", "db/migrations/021_member_relations.sql"],
                       cwd=ROOT, capture_output=True, text=True, check=True)
    first = (r.stdout.strip().splitlines() or [""])[-1]
    ref = f"{first}^" if first else "HEAD"
    return subprocess.run(["git", "show", f"{ref}:db/schema.sql"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout


MIG = ROOT / "db" / "migrations"


def columns(c):
    return c.execute("""SELECT column_name, data_type, is_nullable, column_default
                          FROM information_schema.columns WHERE table_name = 'members'
                         ORDER BY column_name""").fetchall()


def constraints(c):
    return sorted(r[0] for r in c.execute(
        "SELECT conname FROM pg_constraint WHERE conrelid = 'members'::regclass").fetchall())


print("\nMigrations 021 + 022 on top of the old schema")
with psycopg.connect(url, autocommit=True) as c:
    c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    c.execute(old_schema())
    c.execute(SEED)
    # Сева with the app but without edit: may tick after the migration.
    c.execute("UPDATE members SET can_use_app = TRUE WHERE name = 'Сева'")
    c.execute("UPDATE members SET role = 'daughter' WHERE name = 'Глеб'")
    # psql runs a no-transaction file statement by statement (autocommit).
    text = "\n".join(x for x in (MIG / "021_member_relations.sql").read_text().splitlines()
                     if not x.strip().startswith("--"))
    for stmt in text.split(";"):
        if stmt.strip():
            c.execute(stmt)
with psycopg.connect(url) as c:
    c.execute((MIG / "022_member_kinds.sql").read_text())
with psycopg.connect(url, autocommit=True) as c:
    rows = {r[0]: r[1:] for r in c.execute(
        "SELECT name, kind::text, is_admin, can_mark_done, can_see_all FROM members").fetchall()}
    check("son и daughter — дети, остальные (и владелец) взрослые",
          rows["Сева"][0] == "child" and rows["Глеб"][0] == "child"
          and rows["Вова"][0] == "adult" and rows["Саша"][0] == "adult" and rows["Anna"][0] == "adult",
          str(rows))
    check("админом никто не стал", not any(r[1] for r in rows.values()), str(rows))
    check("отмечать = менять дела ИЛИ приложение", rows["Вова"][2] and rows["Саша"][2]
          and rows["Сева"][2] and not rows["Глеб"][2], str(rows))
    check("видеть всех — у всех", all(r[3] for r in rows.values()), str(rows))
    roles = [r[0] for r in c.execute("SELECT unnest(enum_range(NULL::member_role))::text").fetchall()]
    check("partner и relative добавлены", "partner" in roles and "relative" in roles, str(roles))
    c.execute("INSERT INTO members (family_id, name) VALUES (1, 'Без роли')")
    check("роль необязательна, новый — взрослый", c.execute(
        "SELECT role, kind::text FROM members WHERE name = 'Без роли'").fetchone() == (None, "adult"))
    try:
        c.execute("UPDATE members SET is_admin = TRUE WHERE name = 'Сева'")
        ok = False
    except psycopg.errors.CheckViolation:
        ok = True
    check("ребёнок не может быть админом (CHECK)", ok)
    try:
        c.execute("UPDATE members SET can_see_all = FALSE WHERE name = 'Саша'")
        ok = False
    except psycopg.errors.CheckViolation:
        ok = True
    check("взрослый всегда видит всех (CHECK)", ok)
    c.execute("UPDATE members SET removed_at = NOW() WHERE name = 'Без роли'")
    c.execute("INSERT INTO members (family_id, name) VALUES (1, 'Без роли')")
    check("имя удалённого можно занять снова", c.execute(
        "SELECT count(*) FROM members WHERE name = 'Без роли'").fetchone()[0] == 2)
with psycopg.connect(url) as c:
    # The later migrations too: the fresh install below has them.
    for f in sorted(MIG.glob("*.sql")):
        if f.name > "022_member_kinds.sql":
            c.execute(f.read_text())
with psycopg.connect(url, autocommit=True) as c:
    migrated = (columns(c), constraints(c))

print("\nУстановка с нуля даёт ту же таблицу members")
fresh_db()
with psycopg.connect(url, autocommit=True) as c:
    fresh = (columns(c), constraints(c))
check("те же колонки (тип, NULL, по умолчанию)", migrated[0] == fresh[0],
      f"\n{migrated[0]}\n{fresh[0]}")
check("те же ограничения", migrated[1] == fresh[1], f"{migrated[1]} != {fresh[1]}")

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
