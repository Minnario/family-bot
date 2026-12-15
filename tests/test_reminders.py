#!/usr/bin/env python3
"""
Какие напоминания у дела — без базы: python3 tests/test_reminders.py

15.12 Вова: по умолчанию дело с одним временем — за час, за 10 минут и
в момент начала; дело с промежутком и смена — только за час; своя
настройка человека важнее семейной, семейная — важнее умолчания.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "app"))

from agent import reminders as R  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'✓' if cond else '✗'} {name}" + ("" if cond else f"\n      {detail}"))
    if not cond:
        failures.append(name)


print("\nПо умолчанию")
check("дело с одним временем: 60, 10, 0", R.leads_for([], 1, "point") == [60, 10, 0])
check("промежуток и смена: только 60", R.leads_for([], 1, "range") == [60])
check("вид по концу дела", R.applies_to(None) == "point" and R.applies_to("18:00") == "range")

print("\nНастройки людей")
prefs = [{"member_id": None, "applies_to": "point", "leads": [30]},
         {"member_id": 3, "applies_to": "point", "leads": [15, 0]},
         {"member_id": 1, "applies_to": "range", "leads": []}]
check("своя настройка важнее семейной", R.leads_for(prefs, 3, "point") == [15, 0])
check("без своей — семейная", R.leads_for(prefs, 2, "point") == [30])
check("общее дело (без имени) — семейная", R.leads_for(prefs, None, "point") == [30])
check("«без напоминаний» для смен — пусто", R.leads_for(prefs, 1, "range") == [])
check("для промежутков семья не задавала — умолчание", R.leads_for(prefs, 2, "range") == [60])

print("\nКогда срабатывает ступень")
L = [60, 10, 0]
check("за 60 минут — ступень 60", R.due_lead(60, L) == 60)
check("за 59 минут — ещё 60 (окно 2 минуты)", R.due_lead(59, L) == 60)
check("за 30 минут — ничего (30 не включено)", R.due_lead(30, L) is None)
check("за 10 минут — 10", R.due_lead(10, L) == 10)
check("в момент начала — 0", R.due_lead(0, L) == 0)
check("через минуту после начала — ещё 0", R.due_lead(-1, L) == 0)
check("через 3 минуты после начала — уже ничего", R.due_lead(-3, L) is None)
check("за 45 минут — ничего", R.due_lead(45, L) is None)

print("\nТексты")
check("виды", R.kind_name(0) == "start" and R.kind_name(60) == "lead_60")
check("подписи", [R.label(k) for k in ("lead_60", "lead_120", "lead_90", "lead_15", "start")]
      == ["⏰ через 1 час", "⏰ через 2 часа", "⏰ через 1,5 часа", "⏰ через 15 минут", "🔔 сейчас"])
check("описание для человека", R.describe([0, 60, 10]) == "за 1 ч, за 10 мин, в момент начала")
check("все разрешённые минуты — с видом в базе",
      all(R.kind_name(m) in {"start", "lead_5", "lead_10", "lead_15", "lead_20", "lead_30", "lead_45",
                             "lead_60", "lead_90", "lead_120", "lead_180"} for m in R.ALLOWED))

print()
if failures:
    print(f"ПРОВАЛЕНО: {len(failures)}")
    sys.exit(1)
print("Все проверки прошли.")
