#!/usr/bin/env python3
"""
Единый календарь в сводках: смены, дела и ежедневные одним списком.

Боевой случай 14.12: смены Вовы с фото были в календаре агента, а
сводки их не видели; ежедневные шли отдельным блоком.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_calendar_view.py
"""

import os
import sys
from datetime import datetime, timedelta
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


# Fixed "now" (like NOW in test_agent_tools.py). With date.today() the month
# digest check failed on 22.12.2026: day 31 of the range was a Thursday.
# Tuesday 22.12.2026 is kept on purpose; 06:00 is before every task here.
NOW = datetime(2026, 12, 22, 6, 0)
TODAY = NOW.date()
TOM = TODAY + timedelta(days=1)
# «Сейчас» в сводках подставляем сами: иначе проверки зависят от того,
# в котором часу их запустили.
_real_now_min = ui._now_min
ui._now_min = lambda today: None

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
            "20:00  младших детей ложить спать", "вечером  чистить зубы"]
check("смена, дела и ежедневные — одним списком по времени", body[:5] == expected, body)
check("отдельного блока «Ежедневно» нет", "Ежедневно" not in text, text)
check("чужая семья не видна", "чужое" not in text and "08:00–16:00" not in text, text)
check("ночной сон не показывается", "сон" not in text.replace("дневной сон", ""), text)
check("кнопки ✅ у дел дня остались", kb is not None and any(
    "аудиология" in b.text for row in kb.inline_keyboard for b in row), kb)

print("\nРежим агента: неделя, месяц, всё")
text, _ = ui.build_week(TODAY, 1)
check("неделя: смена завтра рядом с делом по времени",
      "16:00–23:00  💼 Вова — работа\n  16:00  Сева — теннис" in text, text)
check("неделя: ежедневные в каждом дне", text.count("Вова — зарядка") == 7, text.count("зарядка"))
text, _ = ui.build_month(TODAY, 1)
check("месяц: ежедневные одной строкой сверху, не в каждом дне",
      text.count("зарядка") == 1 and "Каждый день" in text, text[:400])
check("месяц: смены видны", "💼 Вова — работа" in text)
text, _ = ui.build_all(TODAY, 1)
check("«сводка вся»: смены в днях, отдельные дела — отдельно, без блока «Ежедневные»",
      "💼 Вова — работа" in text and "Отдельные дела" in text and "купить цемент" in text
      and "Ежедневные:" not in text, text)
with connect() as c:
    for i in range(12):
        c.execute("""INSERT INTO tasks (family_id, member_id, title, list, time_mode, time_start, carry_over)
                     VALUES (1, 2, %s, 'daily', 'exact', '09:00', FALSE)""", (f"привычка номер {i}",))
text, _ = ui.build_month(TODAY, 1)
check(f"месяц с 15 ежедневными — в пределах Telegram ({len(text)} < 4096)", len(text) < 4096)

print("\nСтарый режим — как раньше")
os.environ["MODE"] = "legacy"
text, _ = ui.build_morning(TODAY, 1)
check("старая сводка: блок «Ежедневно», без смен", "Ежедневно" in text and "💼" not in text, text)

print("\nАгент видит ежедневные в календаре")
os.environ["MODE"] = "agent"
ctx = T.Ctx.build(1, 1, now=NOW)
r = T.list_calendar(ctx, date_from=TODAY.isoformat())
check("один день: ежедневные внутри дня (every_day), смена — в blocks",
      any(x["title"] == "зарядка" for x in r["days"][0].get("every_day", []))
      and r["days"][0]["blocks"][0]["kind"] == "work", r["days"][0])
r = T.list_calendar(ctx, date_from=TODAY.isoformat(),
                    date_to=(TODAY + timedelta(days=13)).isoformat(), include_undated=True)
check("две недели: ежедневные одним списком, без дел без даты внутри",
      "every_day" in r and "every_day" not in r["days"][0]
      and [t["title"] for t in r["undated"]] == ["купить цемент"], list(r))

print("\nКалендарь по просьбе (show_calendar → render_range)")
import calendar_view as cv  # noqa: E402

html = cv.render_range(1, TODAY, TODAY + timedelta(days=13), TODAY, ru=True)
first_day = html.split("\n\n")[0].split("\n")
check("день: заголовок «сегодня», смена, ежедневные и дела по времени",
      first_day[0].endswith("· сегодня</b>") and first_day[1].strip() == "07:00–13:00  💼 Вова — работа"
      and first_day[2].strip() == "07:00  Вова — зарядка", first_day)
check("ежедневные в каждом из 14 дней", html.count("Вова — зарядка") == 14, html.count("зарядка"))
check("отдельные дела внизу, после всех дней", html.rstrip().endswith("купить цемент")
      and "📌 <b>Отдельные дела:</b>" in html, html[-200:])
check("отдельного списка «Ежедневные» нет", "Ежедневн" not in html and "Каждый день" not in html)
check("чужая семья не видна", "чужое" not in html and "Anna" not in html)
html = cv.render_range(1, TODAY, TODAY + timedelta(days=30), TODAY, ru=True)
check("месяц: ежедневные одной строкой сверху", html.startswith("🔁") and html.count("Вова — зарядка") == 1)
html = cv.render_range(1, TODAY, TODAY + timedelta(days=1), TODAY, ru=False, member_id=1)
check("по-английски и только Вова", "Mon" in html or "Tue" in html or "today" in html)
check("только Вова: нет тенниса Севы и дневного сна", "теннис" not in html and "work" in html, html)

print("\nДела без точного времени — в конце дня (15.12)")
with connect() as c:
    c.execute("""INSERT INTO tasks (family_id, title, list, date, time_mode)
                 VALUES (1, 'без времени', 'scheduled', %(t)s, 'allday')""", {"t": TOM})
    c.execute("""INSERT INTO tasks (family_id, title, list, date, time_mode, daypart)
                 VALUES (1, 'утром дело', 'scheduled', %(t)s, 'daypart', 'morning')""", {"t": TOM})
    c.execute("""INSERT INTO tasks (family_id, title, list, date, time_mode, time_start)
                 VALUES (1, 'поздно', 'scheduled', %(t)s, 'exact', '22:00')""", {"t": TOM})
html = cv.render_range(1, TOM, TOM, TODAY, ru=True)
rows = [x.strip() for x in html.split("📌")[0].split("\n")[1:] if x.strip()]
tail = [r for r in rows if r.endswith(("утром дело", "чистить зубы", "без времени"))]
check("после 22:00 идут «утром», «вечером», без времени — именно в таком порядке",
      rows[-3:] == tail and tail[0].endswith("утром дело") and tail[1].endswith("чистить зубы")
      and tail[2].endswith("без времени") and rows.index("22:00  поздно") < rows.index(tail[0]), rows)

print("\nПрошедшее не показывается (15.12)")
past = TODAY - timedelta(days=3)
with connect() as c:
    c.execute("""INSERT INTO tasks (family_id, title, list, date, time_mode, time_start)
                 VALUES (1, 'старое дело', 'scheduled', %(p)s, 'exact', '10:00')""", {"p": past})
html = cv.render_range(1, past, TODAY + timedelta(days=6), TODAY, ru=True)
check("прошлые дни не показаны, первый день — сегодня",
      "старое дело" not in html and past.strftime("%d.%m") not in html
      and html.split("\n")[0].endswith("· сегодня</b>"), html[:200])
html = cv.render_range(1, TODAY, TODAY, TODAY, ru=True, now_min=12 * 60)
check("в 12:00: идущая смена 07–13 видна, начавшиеся дела 07:00 и 11:00 — нет",
      "07:00–13:00" in html and "зарядка" not in html and "аудиология" not in html, html)
check("в 12:00: вечер и 20:00 впереди", "чистить зубы" in html and "20:00" in html, html)
html = cv.render_range(1, TODAY, TODAY, TODAY, ru=True, now_min=13 * 60)
check("в 13:00 смена 07–13 закончилась", "07:00–13:00" not in html, html)
check("дело «утром» после полудня уже прошло",
      not cv.task_ahead({"daypart": "morning"}, 12 * 60)
      and cv.task_ahead({"daypart": "evening"}, 22 * 60), "")
check("дело ровно в эту минуту ещё показывается",
      cv.task_ahead({"time_start": __import__("datetime").time(7, 0)}, 7 * 60), "")
check("ночная смена (22–06) видна весь день",
      cv.block_ahead({"time_start": __import__("datetime").time(22, 0),
                      "time_end": __import__("datetime").time(6, 0)}, 23 * 60), "")
ui._now_min = lambda today: 12 * 60
text, _ = ui.build_week(TODAY, 1)
today_part = text.split("</b>")[2] if text.count("</b>") > 2 else text
check("сводка на неделю: сегодня без начавшегося, завтра — полностью",
      text.count("Вова — зарядка") == 6 and "11:00  аудиология" not in text, text[:500])
text, kb = ui.build_morning(TODAY, 1)
btns = [r[0].text for r in kb.inline_keyboard] if kb else []
check("morning digest late (12:00): shift still on, started tasks hidden, no buttons for them",
      "07:00–13:00" in text and "зарядка" not in text and "аудиология" not in text
      and not [x for x in btns if "аудиология" in x], (text, btns))
ui._now_min = _real_now_min
# _now_min reads the real clock, so "another day" must be the real tomorrow:
# a fixed TOM would equal the real today on 23.12.2026.
check("_now_min для другого дня — None",
      ui._now_min(datetime.now(ui.FAMILY_TZ).date() + timedelta(days=1)) is None)

print("\nWeekly series a month ahead (17.12)")
from db import EXPAND_DAYS, expand_templates, rule_tasks  # noqa: E402
with connect() as c:
    tpl = c.execute("""INSERT INTO task_templates (title, weekdays, time_mode, time_start,
                                                   family_id, member_id)
                       VALUES ('корт', '{1,3}', 'exact', '16:00', 1,
                               (SELECT id FROM members WHERE name='Сева' AND family_id=1))
                       RETURNING id""").fetchone()["id"]
expand_templates(TODAY)
end = TODAY + timedelta(days=30)
want = sum(1 for i in range(31) if (TODAY + timedelta(days=i)).weekday() in (1, 3))
html = cv.render_range(1, TODAY, end, TODAY, ru=True)
check("month calendar: every Tue and Thu, not only two weeks",
      html.count("Сева — корт") == want, (html.count("Сева — корт"), want))
with connect() as c:
    n_db = c.execute("SELECT count(*) AS n FROM tasks WHERE template_id=%s", (tpl,)).fetchone()["n"]
check("nothing written to the DB beyond the window",
      n_db == sum(1 for i in range(EXPAND_DAYS) if (TODAY + timedelta(days=i)).weekday() in (1, 3)),
      n_db)
with connect() as c:
    c.execute("UPDATE tasks SET status='cancelled' WHERE id = (SELECT min(id) FROM tasks "
              "WHERE template_id=%s)", (tpl,))
    late = end - timedelta(days=(end.weekday() - 1) % 7)       # last Tuesday in range
    c.execute("""INSERT INTO tasks (family_id, title, list, date, time_mode, time_start,
                                    template_id, status)
                 VALUES (1, 'корт', 'scheduled', %s, 'exact', '16:00', %s, 'cancelled')""",
              (late, tpl))
html = cv.render_range(1, TODAY, end, TODAY, ru=True)
check("cancelled days (inside and beyond the window) do not come back",
      html.count("Сева — корт") == want - 2, html.count("Сева — корт"))
check("rule_tasks skips days that already have a task",
      not [r for r in rule_tasks(TODAY, TODAY + timedelta(days=EXPAND_DAYS - 1), 1)
           if r["template_id"] == tpl])
ui._now_min = lambda today: None
text, _ = ui.build_month(TODAY, 1)
# The month digest is 30 days (today .. today+29), not the 31 rendered above.
month_last = TODAY + timedelta(days=29)
want_month = sum(1 for i in range(30) if (TODAY + timedelta(days=i)).weekday() in (1, 3))
want_month -= 1 + (late <= month_last)      # cancelled: first day, and `late` if inside
check("month digest (buttons) uses the rule beyond the window too",
      text.count("корт") == want_month, (text.count("корт"), want_month))
ui._now_min = _real_now_min

print("\nДлинные сообщения")
import bot  # noqa: E402
long = "\n\n".join(f"<b>День {i}</b>\n" + "\n".join(f"  {h:02d}:00  дело номер {h}" for h in range(20))
                     for i in range(30))
parts = bot.split_message(long)
check(f"{len(long)} символов → {len(parts)} сообщения, каждое ≤ 4000, ничего не потеряно",
      all(len(x) <= 4000 for x in parts) and "\n\n".join(parts) == long and len(parts) > 1)
check("теги не разорваны", all(x.count("<b>") == x.count("</b>") for x in parts))

print()
if failures:
    print(f"ПРОВАЛЕНО: {len(failures)}")
    sys.exit(1)
print("Все проверки прошли.")
