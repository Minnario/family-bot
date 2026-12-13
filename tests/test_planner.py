#!/usr/bin/env python3
"""
План недели без базы и без модели: python3 tests/test_planner.py

Семья: 1 — папа, 2 — мама, 3 — Сева (сын). Неделя с понедельника
14.12.2026. Минуты от полуночи: 16:00 = 960.
"""

import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "app"))

from agent.planner import Goal, plan_week, week_days  # noqa: E402

MON = date(2026, 12, 14)
WEEK = [MON + timedelta(days=i) for i in range(7)]
ROLES = {1: "father", 2: "mother", 3: "son"}
H = 60

failures = []


def check(name, cond, detail=""):
    print(f"  {'✓' if cond else '✗'} {name}" + ("" if cond else f"\n      {detail}"))
    if not cond:
        failures.append(name)


def busy_factory(table):
    """table: {(member, weekday): [(start_h, end_h), ...]} в часах."""
    def busy(mid, d):
        return [(s * H, e * H) for s, e in table.get((mid, d.weekday()), [])]
    return busy


# Сева в школе 9–15 по будням, спит 20–7; папа работает 12–20 пн-ср.
base = {}
for wd in range(7):
    base[(3, wd)] = [(0, 7), (20, 24)] + ([(9, 15)] if wd < 5 else [])
    base[(1, wd)] = [(0, 7), (23, 24)] + ([(12, 20)] if wd < 3 else [])
    base[(2, wd)] = [(0, 7), (23, 24)]

math = Goal(id=1, title="математика", per_week=5, duration=30, member_id=3, lead_id=None,
            window=(16 * H, 19 * H))

print("\nРасстановка")
p = plan_week([math], ROLES, WEEK, busy_factory(base), [])
check("5 занятий поставлено", len(p.sessions) == 5 and not p.missing, p)
check("по одному в день", len({s.day for s in p.sessions}) == 5, [s.day for s in p.sessions])
check("всё в окне 16–19", all(s.start >= 16 * H and s.end <= 19 * H for s in p.sessions))
mon_wed = [s for s in p.sessions if s.day.weekday() < 3]
check("пн–ср папа на работе — ведёт мама", all(s.lead_id == 2 for s in mon_wed), mon_wed)
loads = {1: sum(s.lead_id == 1 for s in p.sessions), 2: sum(s.lead_id == 2 for s in p.sessions)}
check("нагрузка делится: у папы тоже есть занятия", loads[1] >= 1, loads)

print("\nУже стоящие и сделанные")
existing = [(1, MON, 2), (1, MON + timedelta(days=1), 2)]
p = plan_week([math], ROLES, WEEK, busy_factory(base), existing)
check("2 уже есть — добавлено 3", len(p.sessions) == 3, p)
check("не в те же дни", not {s.day for s in p.sessions} & {MON, MON + timedelta(days=1)})

print("\nНехватка места")
tight = dict(base)
for wd in range(7):
    tight[(3, wd)] = tight[(3, wd)] + [(15, 20)]          # Сева занят всё окно
p = plan_week([math], ROLES, WEEK, busy_factory(tight), [])
check("окно занято — ничего не поставлено, нехватка названа",
      not p.sessions and p.missing == {1: 5}, p)
flex = Goal(id=2, title="чтение", per_week=3, duration=30, member_id=3, lead_id=None,
            window=(16 * H, 19 * H), flexible=True)
p = plan_week([flex], ROLES, WEEK, busy_factory(tight), [])
check("гибкая цель выходит за окно", len(p.sessions) == 3
      and all(not (16 * H <= s.start < 19 * H) for s in p.sessions), p)

print("\nСвоё занятие взрослого и ведущий")
study = Goal(id=3, title="учёба", per_week=7, duration=120, member_id=1, lead_id=None,
             max_per_day=1)
p = plan_week([study], ROLES, WEEK, busy_factory(base), [])
check("учёба папы: 7 дней, никого не зовёт", len(p.sessions) == 7
      and all(s.lead_id is None for s in p.sessions), p)
check("в рабочие часы не ставит", all(not (s.end > 12 * H and s.start < 20 * H)
                                     for s in p.sessions if s.day.weekday() < 3))
fixed = Goal(id=4, title="футбол", per_week=2, duration=60, member_id=3, lead_id=1,
             window=(15 * H, 20 * H))
p = plan_week([fixed], ROLES, WEEK, busy_factory(base), [])
check("ведущий задан — только он, пн–ср (работа) обойдены",
      all(s.lead_id == 1 and s.day.weekday() >= 3 for s in p.sessions) and len(p.sessions) == 2, p)

print("\nДве цели не налезают друг на друга")
eng = Goal(id=5, title="английский", per_week=5, duration=30, member_id=3, lead_id=None,
           window=(16 * H, 19 * H))
p = plan_week([math, eng], ROLES, WEEK, busy_factory(base), [])
by_day = {}
for s in p.sessions:
    by_day.setdefault(s.day, []).append(s)
clash = any(a.start < b.end and b.start < a.end
            for ss in by_day.values() for i, a in enumerate(ss) for b in ss[i + 1:])
check("10 занятий без пересечений у Севы", len(p.sessions) == 10 and not clash, p)

print("\nСегодня и прошедшие дни")
days = week_days(date(2026, 12, 17), date(2026, 12, 17))
check("неделя с четверга: 4 дня", days[0] == date(2026, 12, 17) and len(days) == 4, days)
p = plan_week([math], ROLES, days, busy_factory(base), [], earliest=(date(2026, 12, 17), 18 * H + 50))
check("сегодня после 18:50 места нет — ставит с завтра",
      all(s.day > date(2026, 12, 17) for s in p.sessions) and p.missing == {1: 2}, p)

print()
if failures:
    print(f"ПРОВАЛЕНО: {len(failures)}")
    sys.exit(1)
print("Все проверки прошли.")
