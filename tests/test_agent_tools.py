#!/usr/bin/env python3
"""
Инструменты агента на настоящей базе — без модели и без сети.

Нужна отдельная тестовая база (см. tests/testdb.py):

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_agent_tools.py

Сегодня в тесте — понедельник 14 декабря 2026, 15:37.
"""

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

fresh_db()

from agent import store  # noqa: E402
from agent import tools as T  # noqa: E402
from db import connect  # noqa: E402


def sql(q, *a):
    with connect() as c:
        return c.execute(q, a).fetchall()


NOW = datetime(2026, 12, 14, 15, 37)        # понедельник
MON, TUE, WED = date(2026, 12, 14), date(2026, 12, 15), date(2026, 12, 16)
vova = T.Ctx.build(1, 1, NOW)
seva = T.Ctx.build(1, 3, NOW)
anna = T.Ctx.build(2, 5, NOW)

failures = []


def check(name, cond, detail=""):
    print(f"  {'✓' if cond else '✗'} {name}" + ("" if cond else f"\n      {detail}"))
    if not cond:
        failures.append(name)


def run(ctx, tool, **args):
    return T.run_tool(ctx, tool, args)


print("\nВремя и день")
r = run(vova, "create_task", title="собеседование", member="Вова", day="tomorrow", hour=1, minute=30)
check("боевая 15.10: «1.30 собеседование завтра» → 13:30 завтра",
      r.get("task", {}).get("time") == "13:30" and r["task"]["date"] == "2026-12-15", r)
r = run(vova, "create_task", title="тренировка", member="Seva", weekday=3, hour=7)
check("«в четверг в 7» → ближайший четверг 19:00, имя по алиасу",
      r.get("task", {}).get("date") == "2026-12-17" and r["task"]["time"] == "19:00"
      and r["task"]["member"] == "Сева", r)
r = run(vova, "create_task", title="зарядка", day="tomorrow", hour=9)
check("«в 9» без части суток — переспрос", r.get("ask") and r["options"] == ["09:00", "21:00"], r)
r = run(vova, "create_task", title="зарядка", day="tomorrow", hour=9, part_of_day="morning")
check("«в 9 утра» — без переспроса", r.get("task", {}).get("time") == "09:00", r)
r = run(vova, "create_task", title="позвонить", hour=9, part_of_day="morning")
check("9 утра без дня, сейчас 15:37 — спрашиваем сегодня или завтра",
      r.get("ask") and r["options"] == ["today", "tomorrow"], r)
r = run(vova, "create_task", title="позвонить", day="today", hour=9, part_of_day="morning")
check("«сегодня в 9 утра» сказано явно — записываем", r.get("ok") and r["task"]["date"] == "2026-12-14", r)
r = run(vova, "create_task", title="купить цемент")
check("без дня и времени — дело без даты", r.get("task", {}).get("list") == "backlog"
      and "date" not in r["task"] and r["task"]["member"] == "Family", r)
r = run(vova, "create_task", title="старое", date="2026-12-01")
check("дата прошла — переспрос с тем же днём следующего года, не запись",
      r.get("ask") and r["options"] == ["01.12.2027"] and not run(vova, "find_tasks", query="старое")["tasks"], r)
r = run(vova, "create_task", title="теннис", member="Сева", day="tomorrow", hour=4, end_hour=6)
check("«с 4 до 6» → 16:00–18:00", r.get("task", {}).get("time") == "16:00–18:00", r)
r = run(vova, "create_task", title="рыбалка", member="Петя")
check("неизвестный участник — ошибка со списком имён",
      r.get("ok") is False and "Вова" in r["error"], r)

print("\nБлоки, конфликты, свободное время")
r = run(vova, "set_block", member="Вова", kind="work", day="tomorrow", start="12:00", end="20:00")
check("смена на завтра задевает собеседование 13:30 — названо",
      r.get("ok") and any(t["title"] == "собеседование" for t in r.get("clashes", [])), r)
r = run(vova, "create_task", title="врач", member="Вова", day="tomorrow", hour=17)
check("дело поверх смены — предупреждение", r.get("ok") and r.get("warnings"), r)
run(vova, "set_block", member="Сева", kind="school", weekdays=[0, 1, 2, 3, 4], start="09:00", end="15:00")
run(vova, "set_block", member="Сева", kind="sleep", weekdays=[0, 1, 2, 3, 4, 5, 6], start="20:00", end="07:00")
r = run(vova, "find_free_slots", members=["Сева", "Саша"], duration_min=30, date_from="2026-12-15", date_to="2026-12-15")
free = [(x["from"], x["to"]) for x in r.get("free", [])]
check("Сева и Саша во вторник: утро до школы, после школы кроме тенниса, до сна Севы",
      free == [("08:00", "09:00"), ("15:00", "16:00"), ("18:00", "20:00")], r)
r = run(vova, "find_free_slots", members=["Вова", "Сева"], duration_min=30, date_from="2026-12-15", date_to="2026-12-15")
check("Вова на смене 12–20: с Севой только утро до школы",
      [(x["from"], x["to"]) for x in r.get("free", [])] == [("08:00", "09:00")], r)
r = run(vova, "create_task", title="математика", member="Сева", with_member="Саша", day="tomorrow", hour=18)
r2 = run(vova, "find_free_slots", members=["Саша"], duration_min=30, date_from="2026-12-15", date_to="2026-12-15")
check("совместное дело занимает время и второго участника",
      not any(x["from"] <= "18:00" < x["to"] for x in r2.get("free", [])), r2)
r = run(vova, "free_time", member="Сева", week_of="2026-12-14")
h = r.get("hours", {})
check("свободное время Севы за неделю: сон 77 ч, школа 30 ч",
      h.get("sleep") == 77.0 and h.get("school") == 30.0, r)

print("\nОтмена и подтверждения")
r = run(vova, "find_tasks", query="тренировка")
tid = r["tasks"][0]["id"]
r = run(vova, "cancel_tasks", task_ids=[tid])
check("одно дело отменяется сразу", r.get("cancelled") and not r.get("needs_confirmation"), r)
ids = [t["id"] for t in run(vova, "list_calendar", date_from="2026-12-15")["days"][0]["tasks"]][:2]
r = run(vova, "cancel_tasks", task_ids=ids)
check("несколько дел — ждут кнопки", r.get("needs_confirmation") and r.get("action_id"), r)
check("до кнопки ничего не отменено",
      len(run(vova, "list_calendar", date_from="2026-12-15")["days"][0]["tasks"]) >= 2)
c1 = T.confirm_action(vova, r["action_id"])
c2 = T.confirm_action(vova, r["action_id"])
check("кнопка «Да» отменяет", c1.get("ok") and len(c1["cancelled"]) == 2, c1)
check("второе нажатие ничего не делает", c2.get("ok") is False, c2)

r = run(vova, "create_series", title="тренировка гейлик", member="Глеб", weekdays=[2], hour=6, minute=30)
check("серия по средам, «в 6.30» → 18:30", r.get("ok") and r["time"] == "18:30", r)
series = r["series_id"]
# find_tasks shows one row per series (18.12), so count the days in the DB.
before = sql("SELECT count(*) AS n FROM tasks WHERE template_id = %s AND status = 'pending'",
             series)[0]["n"]
r = run(vova, "cancel_series", series_id=series)
check("удаление серии ждёт кнопки", r.get("needs_confirmation") and "Глеб" in r["summary"], r)
d = T.decline_action(vova, r["action_id"])
check("«Нет» — серия жива", d["ok"] and sql(
    "SELECT count(*) AS n FROM tasks WHERE template_id = %s AND status = 'pending'",
    series)[0]["n"] == before)
r = run(vova, "cancel_series", series_id=series)
c = T.confirm_action(vova, r["action_id"])
check(f"«Да» — удалены все {before} будущих и правило",
      c.get("removed_upcoming") == before and run(vova, "find_tasks", query="гейлик")["tasks"] == [], c)

print("\nПравила семьи")
r = run(vova, "create_task", title="футбол", day="tomorrow", hour=8)
check("«в 8» до правила — переспрос", r.get("ask"), r)
r = run(vova, "set_rule", kind="quiet_hours", said="мы спим с 23 до 9", start="23:00", end="09:00")
check("правило ждёт подтверждения", r.get("needs_confirmation"), r)
T.confirm_action(vova, r["action_id"])
r = run(vova, "create_task", title="футбол", day="tomorrow", hour=8)
check("«в 8» после правила «спим до 9» → 20:00", r.get("task", {}).get("time") == "20:00", r)

print("\nПрава и границы семьи")
r = run(seva, "create_task", title="играть", member="Сева")
check("Сева без права менять дела — отказ", r.get("ok") is False and "owner" in r["error"], r)
r = run(seva, "list_calendar", date_from="2026-12-15")
check("читать Сева может", r.get("ok"), r)
r = run(anna, "complete_task", task_id=tid)
check("чужая семья не закроет наше дело", r.get("ok") is False, r)
r = run(anna, "find_tasks", query="собеседование")
check("чужая семья не видит наших дел", r.get("tasks") == [], r)
r = run(vova, "update_member", member="Сева", age=8)
check("владелец ставит возраст", r.get("age") == 8, r)
r = run(T.Ctx.build(1, 2, NOW), "update_member", member="Сева", age=9)
check("не владелец — отказ", r.get("ok") is False, r)

print("\nПеренос")
r = run(vova, "find_tasks", query="врач")
t = r["tasks"][0]
r = run(vova, "update_task", task_id=t["id"], weekday=4)
check("перенос на пятницу — время сохраняется", r.get("task", {}).get("date") == "2026-12-18"
      and r["task"]["time"] == "17:00", r)
r = run(vova, "update_task", task_id=t["id"], remove_date=True)
check("убрать дату — дело уходит в Tasks", r.get("task", {}).get("list") == "backlog", r)
r = run(vova, "nonexistent_tool")
check("неизвестный инструмент — ошибка, а не падение", r.get("ok") is False)
r = run(vova, "create_task", title="x", hour="abc")
check("мусор в аргументах — ошибка, а не падение", r.get("ok") is False, r)

print("\nЦели и план недели")
r = run(vova, "set_goal", title="чтение", per_week=3, duration_min=30, member="Сева",
        window_start="16:00", window_end="19:00")
check("цель записана", r.get("ok"), r)
gid = r["goal_id"]
r = run(vova, "plan_week")
check("план — только предложение с кнопкой", r.get("needs_confirmation")
      and r["summary"].count("чтение") == 3, r)
check("до кнопки в календаре ничего", run(vova, "find_tasks", query="чтение")["tasks"] == [])
c = T.confirm_action(vova, r["action_id"])
found = run(vova, "find_tasks", query="чтение")["tasks"]
check("«Да» — 3 занятия в календаре, у каждого ведущий родитель",
      c.get("added") == 3 and len(found) == 3 and all(t.get("with") in ("Вова", "Саша") for t in found), (c, found))
check("занятия в окне 16–19", all("16:00" <= t["time"][:5] < "19:00" for t in found), found)
r = run(vova, "plan_week")
check("повторный план: цель уже покрыта", r.get("ok") and r.get("sessions") == [], r)
r = run(seva, "plan_week")
check("без права менять дела план не строится", r.get("ok") is False, r)
r = run(vova, "stop_goal", goal_id=gid)
check("цель остановлена, занятия остались", r.get("ok")
      and len(run(vova, "find_tasks", query="чтение")["tasks"]) == 3, r)
r = run(vova, "plan_week")
check("без активных целей план не строится", r.get("ok") is False, r)

print("\nСводки")
r = run(vova, "set_summary_time", kind="morning", time="7:30")
check("утренняя в 07:30", r.get("time") == "07:30", r)
r = run(vova, "set_summary_time", kind="evening")
check("вечерняя выключена", r.get("time") == "off", r)
fam = T.store.family(1)
check("в базе: 07:30 и выключено", fam["morning_digest"].strftime("%H:%M") == "07:30"
      and fam["evening_digest"] is None, fam)
r = run(vova, "set_summary_time", kind="lunch", time="12:00")
check("неизвестная сводка — отказ", r.get("ok") is False, r)
r = run(vova, "create_task", title="x", foo=1)
check("лишнее поле в аргументах — ошибка, а не падение", r.get("ok") is False, r)

print("\nПамять семьи")
r = run(vova, "remember", fact="Рабочая неделя Вовы — с пятницы по четверг", member="Вова")
check("факт запомнен", r.get("ok") and r["about"] == "Вова", r)
fam = run(vova, "get_family")
check("агент видит его в сведениях о семье",
      any("пятницы по четверг" in n["fact"] for n in fam["remembered"]), fam.get("remembered"))
check("чужая семья его не видит", run(anna, "get_family")["remembered"] == [])
r2 = run(vova, "remember", fact="рабочая неделя Вовы — с пятницы по четверг", member="Вова")
check("тот же факт второй раз не дублируется", r2.get("note") == "already remembered"
      and len(run(vova, "get_family")["remembered"]) == 1, r2)
r = run(seva, "remember", fact="можно не делать уроки")
check("без права менять дела — не запомнит", r.get("ok") is False, r)
r = run(anna, "forget", fact_id=fam["remembered"][0]["id"])
check("чужая семья не удалит наш факт", r.get("ok") is False, r)
r = run(vova, "forget", fact_id=fam["remembered"][0]["id"])
check("«забудь» — удалено", r.get("ok") and run(vova, "get_family")["remembered"] == [], r)
r = run(vova, "remember", fact="x" * 501)
check("слишком длинный факт — отказ", r.get("ok") is False, r)

print("\nСмены с фото (propose_shifts)")
week = [{"date": "2026-12-18", "start": "12:00", "end": "20:00"},
        {"date": "2026-12-19", "start": "7:00", "end": "15:00"},
        {"date": "2026-12-22", "start": "16:00", "end": "23:00"}]


def work():
    return [(b["date"].isoformat(), b["time_start"].strftime("%H:%M"))
            for b in T.store.blocks(1, [1]) if b["kind"] == "work" and b["date"]
            and b["date"] >= date(2026, 12, 18)]


r = run(vova, "propose_shifts", member="Вова", shifts=week)
check("3 смены — предложение с кнопкой, список в порядке дат",
      r.get("needs_confirmation") and [x["start"] for x in r["shifts"]] == ["12:00", "07:00", "16:00"], r)
check("до подтверждения смен нет", work() == [], work())
c = T.confirm_action(vova, r["action_id"])
check("подтверждение — ровно 3 смены", c.get("added") == 3 and work() == [
    ("2026-12-18", "12:00"), ("2026-12-19", "07:00"), ("2026-12-22", "16:00")], (c, work()))
r = run(vova, "propose_shifts", member="Вова", shifts=week)
c = T.confirm_action(vova, r["action_id"])
check("то же ещё раз — не задваивает", c.get("added") == 0 and len(work()) == 3, c)
r = run(vova, "propose_shifts", member="Вова", shifts=[{"date": "2026-12-01", "start": "8:00", "end": "9:00"}])
check("прошедшая дата — отказ", r.get("ok") is False, r)
r = run(vova, "propose_shifts", member="Вова", shifts=[{"date": "18.12", "start": "8", "end": "9"}])
check("кривой формат — понятная ошибка", r.get("ok") is False and "YYYY-MM-DD" in r["error"], r)
r = run(seva, "propose_shifts", member="Сева", shifts=week)
check("без права менять дела — отказ", r.get("ok") is False, r)

print("\nЧьё дело и дубли (15.12)")
from dataclasses import replace  # noqa: E402
said = replace(vova, said="отменить подписку на курсере в четверг")
r = run(said, "create_task", title="отменить подписку на Курсере", member="Вова", weekday=3)
check("имя не сказано — дело общее, модель предупреждена",
      r.get("task", {}).get("member") == "Family" and "not named" in r.get("note", ""), r)
for text, who in [("мне надо отменить подписку", "Вова"), ("Vova - Christmas Party 20th", "Вова"),
                  ("Севе тренировку в среду", "Сева"), ("с Глебом погулять", "Глеб"),
                  ("папе позвонить в банк", "Вова"), ("my dentist on Friday", "Вова")]:
    r = run(replace(vova, said=text.lower()), "create_task", title=f"дело {text}",
            member=who, weekday=4)
    check(f"«{text}» → {who}", r.get("task", {}).get("member") == who, r)
r = run(replace(vova, said="сделать вовремя отчёт"), "create_task", title="отчёт", member="Вова")
check("«вовремя» — это не «Вова»", r.get("task", {}).get("member") == "Family", r)
r = run(replace(vova, said="погулять с севой"), "create_task", title="погулять",
        member="Вова", with_member="Сева", weekday=5)
check("сказан только Сева — дело Севы, без Вовы",
      r.get("task", {}).get("member") == "Сева" and "with" not in r["task"], r)

r1 = run(vova, "create_task", title="Staff Christmas Gift Collection", member="Вова",
         weekday=3, hour=12, part_of_day="afternoon", end_hour=13)
r2 = run(vova, "create_task", title="staff christmas gift collection ", member="Вова",
         weekday=3, hour=12, part_of_day="afternoon", end_hour=13)
check("то же дело второй раз — не создаётся, возвращается старое",
      r2.get("existing") and r2["task"]["id"] == r1["task"]["id"]
      and "already exists" in r2["note"], (r1, r2))
r3 = run(vova, "create_task", title="Staff Christmas Gift Collection", member="Вова",
         weekday=4, hour=12, part_of_day="afternoon")
check("в другой день — отдельное дело", r3.get("ok") and not r3.get("existing")
      and r3["task"]["id"] != r1["task"]["id"], r3)
r4 = run(vova, "create_task", title="Staff Christmas Gift Collection", member="Сева",
         weekday=3, hour=12, part_of_day="afternoon")
check("у другого человека — отдельное дело", r4.get("ok") and not r4.get("existing"), r4)
b1 = run(vova, "create_task", title="косить траву")
b2 = run(vova, "create_task", title="Косить траву")
check("дело без даты второй раз — тоже не дублируется",
      b2.get("existing") and b2["task"]["id"] == b1["task"]["id"], b2)

print("\nSeries visible a month ahead (17.12)")
r = run(vova, "create_series", title="бассейн", weekdays=[5], member="Сева", hour=10,
        part_of_day="morning")
end = (vova.today + timedelta(days=30)).isoformat()
cal_ = run(vova, "list_calendar", date_from=vova.today.isoformat(), date_to=end)
got = [(d["date"], t.get("planned_by_series", False)) for d in cal_["days"] for t in d["tasks"]
       if t["title"] == "бассейн"]
check("every Saturday of the month: near ones are tasks, far ones come from the rule",
      len(got) >= 4 and any(p for _, p in got) and not got[0][1], got)

print("\nReview 17.12: moving keeps the length, same-name tasks differ by part of day")
r = run(vova, "create_task", title="встреча", day="tomorrow", hour=10, part_of_day="morning",
        end_hour=12)
r2 = run(vova, "update_task", task_id=r["task"]["id"], hour=3, part_of_day="afternoon")
check("10:00–12:00 moved to 15 → 15:00–17:00 (item 1)",
      r2.get("task", {}).get("time") == "15:00–17:00", r2)
r3 = run(vova, "update_task", task_id=r["task"]["id"], hour=9, part_of_day="morning",
         end_hour=9, end_minute=30)
check("new end given → it wins", r3.get("task", {}).get("time") == "09:00–09:30", r3)
r = run(vova, "create_task", title="прогулка", day="tomorrow", part_of_day="evening")
r2 = run(vova, "update_task", task_id=r["task"]["id"], hour=6, part_of_day="evening")
t_ = store.get_task(1, r["task"]["id"])
check("exact time clears the old part of day", t_["daypart"] is None
      and t_["time_start"].hour == 18 and t_["time_end"] is None, dict(t_))
a = run(vova, "create_task", title="чистить зубы", daily=True, part_of_day="morning")
b = run(vova, "create_task", title="чистить зубы", daily=True, part_of_day="evening")
check("brush teeth morning and evening are two tasks (item 5)",
      a.get("ok") and b.get("ok") and not b.get("existing")
      and a["task"]["id"] != b["task"]["id"], (a, b))

print("\nReview 17.12: a failed confirmation can be confirmed again (item 3)")
p = run(vova, "propose_shifts", member="Вова", shifts=[
    {"date": "2026-12-28", "start": "08:00", "end": "16:00"},
    {"date": "2026-12-29", "start": "08:00", "end": "16:00"}])
aid = p["action_id"]
real_insert, calls_ = store.insert_block, []


def flaky(fid, row):
    calls_.append(row["date"])
    if len(calls_) == 2:
        raise RuntimeError("database went away")
    return real_insert(fid, row)


store.insert_block = flaky
try:
    T.confirm_action(vova, aid)
    failed = False
except RuntimeError:
    failed = True
store.insert_block = real_insert
again = T.confirm_action(vova, aid)
n = sql("SELECT count(*) AS n FROM blocks WHERE kind='work' AND date IN ('2026-12-28','2026-12-29')")[0]["n"]
check("second ✅ finishes the job, no duplicates", failed and again.get("ok") and n == 2, (again, n))
check("third ✅ is 'already answered'", T.confirm_action(vova, aid).get("ok") is False)

print("\nOwn reminders and series period (owner, 18.12)")
from agent import reminders as R  # noqa: E402
r = run(vova, "create_series", title="надувать шарик", member="Глеб", weekdays=list(range(7)),
        hour=8, part_of_day="morning", end_date="2027-03-14", reminders=[0])
check("08:00 every day made at 15:37: starts tomorrow, ends 14.03, own reminders [0]",
      r.get("ok") and r.get("starts") == "2026-12-15" and r.get("ends") == "2027-03-14"
      and r.get("reminders") == [0] and "tomorrow" in r.get("note", ""), r)
s8 = r["series_id"]
rows = sql("SELECT date, reminder_leads FROM tasks WHERE template_id = %s ORDER BY date", s8)
check("no day today, every day has reminder_leads {0}",
      rows and rows[0]["date"].isoformat() == "2026-12-15"
      and all(list(x["reminder_leads"]) == [0] for x in rows), rows[:3])
r = run(vova, "create_task", title="надувать шарик", member="Глеб", daily=True, hour=4,
        minute=30, part_of_day="afternoon", reminders=[0])
check("daily + hour → a series of seven days, today included (16:30 not passed)",
      r.get("ok") and r.get("series_id") and r.get("time") == "16:30" and "starts" not in r, r)
s16 = r["series_id"]
check("today's 16:30 exists", sql("SELECT 1 FROM tasks WHERE template_id = %s AND date = '2026-12-14'", s16))
f = run(vova, "find_tasks", query="шарик")
check("find_tasks: one row per series, both series found",
      sorted(t.get("series_id") for t in f["tasks"]) == sorted([s8, s16]), f)
r = run(vova, "update_series", series_id=s8, end_date="2026-12-20")
left = sql("SELECT count(*) AS n FROM tasks WHERE template_id = %s AND status = 'pending'", s8)[0]["n"]
check("shorter period cancels the later days (15..20 = 6 days left)",
      r.get("ok") and r.get("ends") == "2026-12-20" and left == 6 and r.get("cancelled_days"), (r, left))
r = run(vova, "update_series", series_id=s8, reminders=None)
check("reminders null → back to the person's settings, days follow",
      r.get("reminders") == "person's settings" and not sql(
          "SELECT 1 FROM tasks WHERE template_id = %s AND status = 'pending' AND reminder_leads IS NOT NULL", s8), r)
t1 = run(vova, "create_task", title="позвонить в школу", day="tomorrow", hour=11,
         part_of_day="morning", reminders=[30, 0])
check("one task with its own reminders", t1.get("task", {}).get("reminders") == [30, 0], t1)
u = run(vova, "update_task", task_id=t1["task"]["id"], reminders=[])
check("update_task: [] = no reminders for it", u.get("task", {}).get("reminders") == [], u)
bad = run(vova, "create_task", title="x", day="tomorrow", hour=11, part_of_day="morning", reminders=[7])
check("7 minutes is not allowed", bad.get("ok") is False and "allowed" in bad.get("error", ""), bad)
bad = run(vova, "create_series", title="y", weekdays=[0], end_date="2026-12-01")
check("end before start is refused", bad.get("ok") is False, bad)
check("leads_for_task: own list wins, [] = none, None = defaults",
      R.leads_for_task([], {"reminder_leads": [0], "member_id": 1}) == [0]
      and R.leads_for_task([], {"reminder_leads": [], "member_id": 1}) == []
      and R.leads_for_task([], {"reminder_leads": None, "member_id": 1, "time_end": None})
      == [60, 10, 0])
import db as DB  # noqa: E402
far = DB.rule_tasks(date(2027, 3, 1), date(2027, 3, 31), 1)
check("beyond the end date the calendar shows no virtual days of the series",
      not [x for x in far if x["template_id"] == s8], len(far))

print("\n24-hour times in one phrase (agent_eval №24, 18.12)")


def clock(said, hour, minute=0, who=None):
    # Family 2 by default: family 1 has quiet hours 23–09 set above, which
    # alone would pick 20:00 for "8" and hide whether the rule asks.
    return T._clock(replace(who or anna, said=said), hour, minute, None)


phrase = "глебу каждый день в 8.00, 16.30 и 19.30 надувать шарик носом"
r = clock(phrase, 8)
check("(family 2) same phrase → 08:00", r.get("ask") is False and r.get("min") == 8 * 60, r)
r = clock(phrase, 8, who=vova)
check("(family 1, quiet 23–09) «8.00, 16.30 и 19.30» → 08:00, not 20:00",
      r.get("ask") is False and r.get("min") == 8 * 60, r)
r = run(replace(vova, said=phrase), "create_series", title="надувать шарик носом",
        weekdays=[0, 1, 2, 3, 4, 5, 6], member="Глеб", hour=8, minute=0)
check("create_series at 8.00 from that phrase is created at 08:00",
      r.get("ok") and "08:00" in str(r), r)
check("«8:00 и 17:30» with colons → 08:00",
      clock("тренировка в 8:00 и 17:30", 8).get("min") == 8 * 60)
check("«в 8 и 16.30» — 8 said without minutes → still asks",
      clock("в 8 и 16.30", 8).get("ask") is True)
check("«в 8.00» alone, no 13–23 time → still asks",
      clock("зарядка в 8.00", 8).get("ask") is True)
check("«8.00 … 18.12» — 18.12 is a date, not a time → still asks",
      clock("зарядка в 8.00 с 18.12", 8).get("ask") is True)
check("«8.30, 17.00» — 17.00 is a time (minutes 00) → 08:30",
      clock("в 8.30 и 17.00", 8, 30).get("min") == 8 * 60 + 30)
check("hour said differently from the call (8.30 said, 8:00 asked) → still asks",
      clock("в 8.30 и 16.30", 8, 0).get("ask") is True)
r = run(replace(vova, said="глебу каждый день в 8.00 и 16.30 сопли, с сегодняшнего дня"),
        "create_series", title="сопли", weekdays=[0, 1, 2, 3, 4, 5, 6], member="Глеб",
        hour=8, minute=0, start_date="2026-12-14")
check("start_date = today, 08:00 already over (15:37) → series starts tomorrow, nothing today",
      r.get("ok") and r.get("starts") == "2026-12-15" and not sql(
          "SELECT 1 FROM tasks WHERE template_id = %s AND date = '2026-12-14'", r.get("series_id")), r)
r = run(replace(vova, said="глебу каждый день в 16.30 и 19.30 сопли2, с сегодняшнего дня"),
        "create_series", title="сопли2", weekdays=[0, 1, 2, 3, 4, 5, 6], member="Глеб",
        hour=16, minute=30, start_date="2026-12-14")
check("start_date = today, 16:30 still ahead → starts today",
      r.get("ok") and r.get("starts") == "2026-12-14" and sql(
          "SELECT 1 FROM tasks WHERE template_id = %s AND date = '2026-12-14'", r.get("series_id")), r)

print()
if failures:
    print(f"ПРОВАЛЕНО: {len(failures)}")
    sys.exit(1)
print("Все проверки прошли.")
