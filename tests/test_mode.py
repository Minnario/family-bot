#!/usr/bin/env python3
"""
Переключатель режима MODE: старый бот или агент.

Главное правило: всё, кроме точного «agent», — старый бот. Опечатка
в .env не должна переключить семью на недоделанного агента.

Запуск:
    python3 tests/test_mode.py
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "app"))
from agent.config import current_mode  # noqa: E402

failures = []


def check(name, env, want):
    if env is None:
        os.environ.pop("MODE", None)
    else:
        os.environ["MODE"] = env
    got = current_mode()
    ok = got == want
    print(f"  {'✓' if ok else '✗'} {name}" + ("" if ok else f": ждали {want}, вышло {got}"))
    if not ok:
        failures.append(name)


print("\nРежим работы")
check("нет MODE → старый бот", None, "legacy")
check("пустой MODE → старый бот", "", "legacy")
check("MODE=legacy", "legacy", "legacy")
check("MODE=agent", "agent", "agent")
check("регистр и пробелы не важны", "  Agent ", "agent")
check("опечатка → старый бот", "agnet", "legacy")

print()
if failures:
    print(f"ПРОВАЛЕНО: {len(failures)}")
    sys.exit(1)
print("Все проверки прошли.")
