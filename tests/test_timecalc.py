#!/usr/bin/env python3
"""
Арифметика времени агента — без базы, сети и модели.

Боевые случаи старого бота здесь как регрессия: «1.30» без части суток,
«в 7», «в 5 утра», лишняя неделя в «в четверг».

Запуск:
    python3 tests/test_timecalc.py
"""

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "app"))
from agent.timecalc import (DEFAULT_QUIET, block_minutes_on, fmt,  # noqa: E402
                            free_runs, intersect, next_weekday, resolve_clock,
                            resolve_day, slot_starts)

failures = []


def check(name, got, want):
    ok = got == want
    print(f"  {'✓' if ok else '✗'} {name}" + ("" if ok else f"\n      ждали {want!r}\n      вышло {got!r}"))
    if not ok:
        failures.append(name)


def clock(h, m=0, part=None, quiet=(DEFAULT_QUIET,)):
    r = resolve_clock(h, m, part, quiet)
    return (r.status, fmt(r.minutes) if r.minutes is not None else None,
            tuple(fmt(x) for x in r.options))


print("\nЧас без части суток")
check("боевая ошибка 15.10: «1.30» → 13:30", clock(1, 30), ("ok", "13:30", ()))
check("«в 7» → 19:00 (07:00 в тихих часах)", clock(7), ("ok", "19:00", ()))
check("«в 4» → 16:00", clock(4), ("ok", "16:00", ()))
check("«в 9» — оба варианта возможны, спрашиваем", clock(9), ("ask", None, ("09:00", "21:00")))
check("«в 11» — 23:00 граница, внутри; спрашиваем", clock(11), ("ask", None, ("11:00", "23:00")))
check("«в 12» → 12:00", clock(12), ("ok", "12:00", ()))
check("«в 6» → 18:00", clock(6), ("ok", "18:00", ()))
check("«в 8» — оба возможны, спрашиваем", clock(8), ("ask", None, ("08:00", "20:00")))
check("«в 18:30» однозначно", clock(18, 30), ("ok", "18:30", ()))

print("\nЧасть суток названа")
check("«в 5 утра» — человек сказал сам", clock(5, 0, "morning"), ("ok", "05:00", ()))
check("«в 8 вечера» → 20:00", clock(8, 0, "evening"), ("ok", "20:00", ()))
check("«в 2 дня» → 14:00", clock(2, 0, "afternoon"), ("ok", "14:00", ()))
check("«в 2 ночи» → 02:00", clock(2, 0, "night"), ("ok", "02:00", ()))
check("«в 11 ночи» → 23:00", clock(11, 0, "night"), ("ok", "23:00", ()))
check("«в 9 утра» → 09:00", clock(9, 0, "morning"), ("ok", "09:00", ()))
check("«в 5 утра» отмечено как тихие часы", resolve_clock(5, 0, "morning").in_quiet, True)

print("\nПравило семьи меняет толкование")
quiet_7_9 = ((23 * 60, 9 * 60),)        # семья спит до 9
check("«в 8» при тихих часах до 9 → 20:00", clock(8, quiet=quiet_7_9), ("ok", "20:00", ()))
check("неверный час", resolve_clock(25).status, "invalid")
check("неверная часть суток", resolve_clock(5, 0, "noon").status, "invalid")

print("\nДни")
wed = date(2026, 9, 9)
check("боевая ошибка #27: среда, «в четверг» → завтра", next_weekday(wed, 3), date(2026, 9, 10))
check("среда, «в среду» → через неделю", next_weekday(wed, 2), date(2026, 9, 16))
check("«завтра»", resolve_day(wed, relative="tomorrow"), date(2026, 9, 10))
check("дата словами", resolve_day(wed, iso="2026-10-06"), date(2026, 10, 6))
check("день не назван", resolve_day(wed), None)
try:
    resolve_day(wed, weekday=3, relative="today")
    check("два способа сразу — ошибка", False, True)
except ValueError:
    check("два способа сразу — ошибка", True, True)

print("\nБлоки и свободное время")
mon, tue = date(2026, 12, 14), date(2026, 12, 15)
sleep = dict(block_date=None, weekdays=[0, 1, 2, 3, 4, 5, 6], start=23 * 60, end=7 * 60)
check("сон 23–07: хвост понедельника и начало вторника",
      block_minutes_on(tue, **sleep), [(23 * 60, 1440), (0, 7 * 60)])
shift = dict(block_date=mon, weekdays=None, start=7 * 60, end=15 * 60)
check("смена только в свой день", block_minutes_on(tue, **shift), [])
busy = [(0, 420), (420, 900), (1380, 1440)]
check("свободно 15:00–23:00", [(fmt(a), fmt(b)) for a, b in free_runs(busy)], [("15:00", "23:00")])
a = [(900, 1380)]
b = [(540, 960), (1020, 1200)]
check("общее время двоих", [(fmt(x), fmt(y)) for x, y in intersect(a, b)],
      [("15:00", "16:00"), ("17:00", "20:00")])
check("начала на получасовых отметках",
      [fmt(x) for x in slot_starts([(905, 1000), (1020, 1040)], 30)], ["15:30"])

print()
if failures:
    print(f"ПРОВАЛЕНО: {len(failures)}")
    sys.exit(1)
print("Все проверки прошли.")
