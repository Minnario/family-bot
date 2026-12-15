#!/usr/bin/env python3
"""
Все тесты одной командой. Без сети и без затрат.

    python3 tests/run_all.py

Тесты с базой нужны TEST_DATABASE_URL (база *_test, см. tests/testdb.py).
Без неё они пропускаются, остальные идут. Боевой прогон на настоящей
модели (tests/agent_eval.py) сюда не входит: он стоит денег.
"""

import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent

PLAIN = ["test_mode.py", "test_weekdays.py", "test_timecalc.py", "test_planner.py",
         "test_reminders.py", "test_py39.py"]
WITH_DB = ["test_agent_tools.py", "test_agent_loop.py", "test_sdk_requests.py",
           "test_bot_glue.py", "test_calendar_view.py",
           "test_family_reminders.py"]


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
        print(f"— пропущены без TEST_DATABASE_URL: {', '.join(skipped)}")
    print(f"\n{'ВСЁ ПРОШЛО' if not failed else 'ПРОВАЛЕНО: ' + ', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
