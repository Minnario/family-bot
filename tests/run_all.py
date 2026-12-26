#!/usr/bin/env python3
"""
All tests in one command. No network, no cost.

    python3 tests/run_all.py

DB tests need TEST_DATABASE_URL (a *_test database, see tests/testdb.py).
Without it they are skipped and the rest still run, but the run does NOT
count as passed: it ends with a warning and exit code 2. Review finding 15:
a run without the database printed "ВСЁ ПРОШЛО" while most agent tests
never ran, so "all green" could hide broken tools.

Exit codes: 0 = everything ran and passed, 1 = something failed,
2 = nothing failed but DB tests were skipped.

The real-model run (tests/agent_eval.py) is not part of this: it costs money.
"""

import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent

PLAIN = ["test_mode.py", "test_weekdays.py", "test_timecalc.py", "test_planner.py",
         "test_join_page.py",
         "test_reminders.py", "test_py39.py", "test_api_health.py"]
WITH_DB = ["test_agent_tools.py", "test_agent_loop.py", "test_sdk_requests.py",
           "test_bot_glue.py", "test_calendar_view.py",
           "test_family_reminders.py", "test_family_isolation.py",
           "test_migration_012.py", "test_api_auth.py", "test_api_today.py",
           "test_api_items.py", "test_api_calendar.py",
           "test_api_tasks.py", "test_api_settings.py", "test_api_chat.py",
           "test_done_notes.py", "test_block_guard.py",
           "test_api_fixes2.py", "test_api_files.py",
           "test_fixes5.py", "test_api_signup.py", "test_migration_022.py",
           "test_review2.py", "test_migration_023.py",
           "test_api_isolation.py", "test_api_invitations.py",
           "test_jobs.py", "test_push.py", "test_closing.py", "test_review2b.py",
           "test_daytime_places.py", "test_api_family_name.py",
           "test_delete_now.py"]


def main() -> int:
    has_db = bool(os.environ.get("TEST_DATABASE_URL"))
    failed, skipped = [], []
    for name in PLAIN + WITH_DB:
        if name in WITH_DB and not has_db:
            skipped.append(name)
            continue
        r = subprocess.run([sys.executable, str(HERE / name)], capture_output=True,
                           text=True, check=False)
        last = (r.stdout.strip().splitlines() or ["(пусто)"])[-1]
        ok = r.returncode == 0
        print(f"{'✓' if ok else '✗'} {name:<24} {last}")
        if not ok:
            failed.append(name)
            print("\n".join("    " + x for x in (r.stdout + r.stderr).splitlines()
                            if "✗" in x or "Error" in x or "Traceback" in x))
    if skipped:
        print(f"\n⚠ ПРОПУЩЕНО {len(skipped)} файлов с тестами базы (нет TEST_DATABASE_URL):")
        print("\n".join("    " + x for x in skipped))
        print("  Проверка НЕПОЛНАЯ. Задайте TEST_DATABASE_URL (база *_test) и запустите снова.")
    if failed:
        print(f"\nПРОВАЛЕНО: {', '.join(failed)}")
        return 1
    if skipped:
        print("\nНЕ ВСЁ ПРОВЕРЕНО: тесты базы не запускались.")
        return 2
    print("\nВСЁ ПРОШЛО")
    return 0


if __name__ == "__main__":
    sys.exit(main())
