#!/usr/bin/env python3
"""
Напоминания режима агента на базе: время, тихие часы, смены, настройки.

15.12 Вова: дело с одним временем — за час, за 10 минут и в момент
начала; с промежутком и смена — за час; ночью (23:00–07:00) — ничего;
дневной сон ребёнка — не тихие часы.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_family_reminders.py

День в тесте — четверг 17.12.2026, Дублин зимой = UTC.
"""

import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

fresh_db()

import scheduler  # noqa: E402
from agent import store  # noqa: E402
from agent import tools as T  # noqa: E402
from db import connect  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'✓' if cond else '✗'} {name}" + ("" if cond else f"\n      {detail}"))
    if not cond:
        failures.append(name)


CHAT = -777
store.link_chat(CHAT, 1, is_main=True)
store.link_chat(-888, 2, is_main=True)
with connect() as c:
    for q in (
        "INSERT INTO family_rules (family_id, kind, time_start, time_end) VALUES (1, 'quiet_hours', '23:00', '07:00')",
        """INSERT INTO tasks (family_id, member_id, title, list, date, time_mode, time_start)
           VALUES (1, 3, 'теннис', 'scheduled', '2026-12-17', 'exact', '16:00')""",
        """INSERT INTO tasks (family_id, member_id, title, list, date, time_mode, time_start, time_end)
           VALUES (1, 2, 'кружок', 'scheduled', '2026-12-17', 'range', '16:00', '18:00')""",
        """INSERT INTO tasks (family_id, member_id, title, list, time_mode, time_start, carry_over)
           VALUES (1, 1, 'зарядка', 'daily', 'exact', '07:00', FALSE),
                  (1, 4, 'дневной сон', 'daily', 'exact', '13:00', FALSE)""",
        """INSERT INTO tasks (family_id, member_id, title, list, date, time_mode, time_start)
           VALUES (2, 5, 'чужое', 'scheduled', '2026-12-17', 'exact', '16:00')""",
        """INSERT INTO blocks (family_id, member_id, kind, date, time_start, time_end)
           VALUES (1, 1, 'work', '2026-12-17', '16:00', '23:00')""",
    ):
        c.execute(q)


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw.get("reply_markup")))
        from types import SimpleNamespace
        return SimpleNamespace(message_id=len(self.sent))


def at(h, m, s=0):
    return datetime(2026, 12, 17, h, m, s, tzinfo=timezone.utc)


def run(bot, h, m, s=30):
    """Сколько напоминаний ушло в НАШ чат и какие (у второй семьи свой чат)."""
    before = len(bot.sent)
    asyncio.run(scheduler.family_reminders(bot, at(h, m, s)))
    ours = [text for chat, text, _ in bot.sent[before:] if chat == CHAT]
    return len(ours), ours


bot = FakeBot()

print("\nТихие часы 23:00–07:00")
n, _ = run(bot, 6, 0)
check("06:00 — «за час» до зарядки 07:00 не пришло (ночь)", n == 0)
n, _ = run(bot, 6, 50)
check("06:50 — «за 10 минут» тоже нет (ночь)", n == 0)
n, txt = run(bot, 7, 0, 20)
check("07:00 — «сейчас: зарядка» пришло", n == 1 and "сейчас" in txt[0] and "зарядка" in txt[0], txt)

print("\nДневной сон — не тихие часы")
n, txt = run(bot, 12, 0)
check("12:00 — «через 1 час: Глеб — дневной сон»", n == 1 and "через 1 час" in txt[0]
      and "дневной сон" in txt[0], txt)

print("\nДело с одним временем, промежуток и смена — в 16:00")
n, txt = run(bot, 15, 0)
joined = "\n".join(txt)
check("15:00 — за час: теннис, кружок и смена", n == 3 and "теннис" in joined and "кружок" in joined
      and "💼 Вова — работа" in joined, txt)
check("дело другой семьи — в её чат, не в наш",
      any(chat == -888 and "чужое" in text for chat, text, _ in bot.sent)
      and not any(chat == CHAT and "чужое" in text for chat, text, _ in bot.sent))
n, _ = run(bot, 15, 0, 50)
check("повтор в ту же минуту — без дублей", n == 0)
n, _ = run(bot, 15, 30)
check("15:30 — ничего (за 30 минут по умолчанию нет)", n == 0)
n, txt = run(bot, 15, 50)
check("15:50 — за 10 минут только теннис (у кружка и смены — только час)",
      n == 1 and "теннис" in txt[0] and "через 10 минут" in txt[0], txt)
n, txt = run(bot, 16, 0)
check("16:00 — «сейчас» только теннис, с кнопками ✅", n == 1 and "сейчас" in txt[0]
      and any(chat == CHAT and "теннис" in text and kb is not None
              for chat, text, kb in bot.sent[-2:]), txt)

print("\nНастройки человека")
vova = T.Ctx.build(1, 1)
r = T.set_reminders(vova, [30], "single_time", member="Сева", said="Севе напоминай за полчаса")
check("«Севе за полчаса» сохранено", r["ok"] and r["minutes_before"] == [30], r)
with connect() as c:
    c.execute("""INSERT INTO tasks (family_id, member_id, title, list, date, time_mode, time_start)
                 VALUES (1, 3, 'бассейн', 'scheduled', '2026-12-17', 'exact', '18:00')""")
n, txt = run(bot, 17, 0)
check("17:00 — за час бассейна ничего (у Севы теперь только 30)", n == 0, txt)
n, txt = run(bot, 17, 30)
check("17:30 — «через 30 минут: Сева — бассейн»", n == 1 and "через 30 минут" in txt[0], txt)
T.set_reminders(vova, [], "time_range", member="Вова")
with connect() as c:
    c.execute("""INSERT INTO blocks (family_id, member_id, kind, date, time_start, time_end)
                 VALUES (1, 1, 'work', '2026-12-17', '20:00', '22:00')""")
n, _ = run(bot, 19, 0)
check("«без напоминаний о сменах» — про смену 20:00 молчит", n == 0)
r = T.run_tool(vova, "set_reminders", {"minutes_before": [7]})
check("недопустимые минуты — понятная ошибка", r.get("ok") is False and "allowed" in r["error"], r)
fam = T.get_family(vova)["reminders"]
check("агент видит умолчание и настройки людей", fam["default"]["single_time"] == [60, 10, 0]
      and any(p["who"] == "Сева" for p in fam["set_by_people"]), fam)

print("\nOwn reminders of one task (owner, 18.12)")
with connect() as c:
    c.execute("""INSERT INTO tasks (family_id, member_id, title, list, date, time_mode,
                                    time_start, reminder_leads)
                 VALUES (1, 4, 'надувать шарик', 'scheduled', '2026-12-17', 'exact',
                         '21:30', '{0}')""")
n, txt = run(bot, 20, 30)
check("20:30 — no «in 1 hour» for the balloon: it has only «at the start»",
      not [t for t in txt if "шарик" in t], txt)
n, txt = run(bot, 21, 20)
check("21:20 — no «in 10 minutes» either", not [t for t in txt if "шарик" in t], txt)
n, txt = run(bot, 21, 30)
check("21:30 — «now: Глеб — надувать шарик»", n == 1 and "сейчас" in txt[0] and "шарик" in txt[0], txt)

print()
if failures:
    print(f"ПРОВАЛЕНО: {len(failures)}")
    sys.exit(1)
print("Все проверки прошли.")
