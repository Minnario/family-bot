#!/usr/bin/env python3
"""
Единый календарь в сводках: смены, дела и ежедневные одним списком.

Боевой случай 14.12: смены Вовы с фото были в календаре агента, а
сводки их не видели; ежедневные шли отдельным блоком.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_calendar_view.py
"""

import os
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

fresh_db()

import ui  # noqa: E402
from agent import tools as T  # noqa: E402
from db import connect  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'✓' if cond else '✗'} {name}" + ("" if cond else f"\n      {detail}"))
    if not cond:
        failures.append(name)


TODAY = date.today()
TOM = TODAY + timedelta(days=1)

with connect() as c:
    for q in (
        """INSERT INTO tasks (family_id, member_id, title, list, date, time_mode, time_start)
        VALUES (1, NULL, 'аудиология', 'scheduled', %(d)s, 'exact', '11:00'),
               (1, 3, 'теннис', 'scheduled', %(t)s, 'exact', '16:00'),
               (2, NULL, 'чужое дело', 'scheduled', %(d)s, 'exact', '10:00')""",
        """INSERT INTO tasks (family_id, member_id, title, list, time_mode, time_start, carry_over)
        VALUES (1, 1, 'зарядка', 'daily', 'exact', '07:00', FALSE),
               (1, NULL, 'младших детей ложить спать', 'daily', 'exact', '20:00', FALSE)""",
        """INSERT INTO tasks (family_id, member_id, title, list, time_mode, daypart, carry_over)
        VALUES (1, NULL, 'чистить зубы', 'daily', 'daypart', 'evening', FALSE)""",
        """INSERT INTO tasks (family_id, title, list, time_mode)
        VALUES (1, 'купить цемент', 'backlog', 'undated')""",
        """INSERT INTO blocks (family_id, member_id, kind, date, time_start, time_end)
        VALUES (1, 1, 'work', %(d)s, '07:00', '13:00'),
               (1, 1, 'work', %(t)s, '16:00', '23:00'),
               (2, 5, 'work', %(d)s, '08:00', '16:00')""",
        """INSERT INTO blocks (family_id, member_id, kind, weekdays, time_start, time_end)
        VALUES (1, 3, 'sleep', '{0,1,2,3,4,5,6}', '20:00', '07:00')""",
    ):
        c.execute(q, {"d": TODAY, "t": TOM})

print("\nРежим агента: утренняя сводка")
os.environ["MODE"] = "agent"
text, kb = ui.build_morning(TODAY, 1)
body = [line.strip() for line in text.split("\n")[2:] if line.strip()]
expected = ["07:00–13:00  💼 Вова — работа", "07:00  Вова — зарядка", "11:00  аудиология",
            "вечером  чистить зубы", "20:00  младших детей ложить спать"]
check("смена, дела и ежедневные — одним списком по времени", body[:5] == expected, body)
check("отдельного блока «Ежедневно» нет", "Ежедневно" not in text, text)
check("чужая семья не видна", "чужое" not in text and "08:00–16:00" not in text, text)
check("ночной сон не показывается", "сон" not in text.replace("дневной сон", ""), text)
check("кнопки ✅ у дел дня остались", kb is not None and any(
    "аудиология" in b.text for row in kb.inline_keyboard for b in row), kb)

print("\nРежим агента: неделя, месяц, всё")
text, _ = ui.build_week(TODAY)
check("неделя: смена завтра рядом с делом по времени",
      "16:00–23:00  💼 Вова — работа\n  16:00  Сева — теннис" in text, text)
check("неделя: ежедневные в каждом дне", text.count("Вова — зарядка") == 7, text.count("зарядка"))
text, _ = ui.build_month(TODAY)
check("месяц: ежедневные одной строкой сверху, не в каждом дне",
      text.count("зарядка") == 1 and "Каждый день" in text, text[:400])
check("месяц: смены видны", "💼 Вова — работа" in text)
text, _ = ui.build_all(TODAY)
check("«сводка вся»: смены в днях, отдельные дела — отдельно, без блока «Ежедневные»",
      "💼 Вова — работа" in text and "Отдельные дела" in text and "купить цемент" in text
      and "Ежедневные:" not in text, text)
with connect() as c:
    for i in range(12):
        c.execute("""INSERT INTO tasks (family_id, member_id, title, list, time_mode, time_start, carry_over)
                     VALUES (1, 2, %s, 'daily', 'exact', '09:00', FALSE)""", (f"привычка номер {i}",))
text, _ = ui.build_month(TODAY)
check(f"месяц с 15 ежедневными — в пределах Telegram ({len(text)} < 4096)", len(text) < 4096)

print("\nСтарый режим — как раньше")
os.environ["MODE"] = "legacy"
text, _ = ui.build_morning(TODAY)
check("старая сводка: блок «Ежедневно», без смен", "Ежедневно" in text and "💼" not in text, text)

print("\nАгент видит ежедневные в календаре")
os.environ["MODE"] = "agent"
ctx = T.Ctx.build(1, 1)
r = T.list_calendar(ctx, date_from=TODAY.isoformat())
check("один день: ежедневные внутри дня (every_day), смена — в blocks",
      any(x["title"] == "зарядка" for x in r["days"][0].get("every_day", []))
      and r["days"][0]["blocks"][0]["kind"] == "work", r["days"][0])
r = T.list_calendar(ctx, date_from=TODAY.isoformat(),
                    date_to=(TODAY + timedelta(days=13)).isoformat(), include_undated=True)
check("две недели: ежедневные одним списком, без дел без даты внутри",
      "every_day" in r and "every_day" not in r["days"][0]
      and [t["title"] for t in r["undated"]] == ["купить цемент"], list(r))

print()
if failures:
    print(f"ПРОВАЛЕНО: {len(failures)}")
    sys.exit(1)
print("Все проверки прошли.")
