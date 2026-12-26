#!/usr/bin/env python3
"""
Doctor, school, kindergarten: a bare hour is read without a question
(owner, 24.12): 7–11 is the morning, 12–6 the day. Shifts and every other
task stay as before. No model, no network; the test database only.

Today in the test: Monday 14 December 2026, 15:37.
"""

import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

fresh_db()

from agent import tools as T  # noqa: E402
from agent.timecalc import daytime_clock  # noqa: E402

NOW = datetime(2026, 12, 14, 15, 37)
# Family 2 has no quiet hours of its own: the default 23–08 applies.
anna = T.Ctx.build(2, 5, NOW)
failures = []


def check(name, cond, detail=""):
    print(f"  {'✓' if cond else '✗'} {name}" + ("" if cond else f"\n      {detail}"))
    if not cond:
        failures.append(name)


def run(said, tool, **args):
    return T.run_tool(replace(anna, said=said), tool, args)


def task_time(said, title, hour, minute=0, **extra):
    r = run(said, "create_task", title=title, day="tomorrow", hour=hour, minute=minute, **extra)
    return r.get("task", {}).get("time") if r.get("ok") else ("ask", r.get("options"))


print("\nThe rule itself")
check("7 → 07:00, 11 → 11:00, 12 → 12:00",
      (daytime_clock(7), daytime_clock(11), daytime_clock(12)) == (420, 660, 720))
check("1 → 13:00, 6:30 → 18:30",
      (daytime_clock(1), daytime_clock(6, 30)) == (780, 18 * 60 + 30))
try:
    daytime_clock(0)
    check("0 is not a bare 12-hour clock", False)
except ValueError:
    check("0 is not a bare 12-hour clock", True)

print("\nTasks")
check("«врач завтра в 9» → 09:00, no question", task_time("врач завтра в 9", "врач", 9) == "09:00")
check("«к стоматологу в 7» → 07:00 (not 19:00 by the quiet hours)",
      task_time("к стоматологу в 7", "стоматолог", 7) == "07:00")
check("«школа в 11.30» → 11:30", task_time("школа в 11.30", "школа", 11, 30) == "11:30")
check("«садик в 12» → 12:00", task_time("садик в 12", "садик", 12) == "12:00")
check("«забрать из садика в 5» → 17:00", task_time("забрать из садика в 5", "забрать из садика", 5)
      == "17:00")
check("«педиатр в 6» → 18:00", task_time("педиатр в 6", "педиатр", 6) == "18:00")
check("«врач в 7», the model passed 19 itself → 07:00",
      task_time("врач в 7", "врач", 19) == "07:00")
check("«врач в 7 вечера» → 19:00: a part of day said wins",
      task_time("врач в 7 вечера", "врач", 7, part_of_day="evening") == "19:00")
check("«врач в 7 вечера», the model dropped part_of_day → as before (19:00), not 07:00",
      task_time("врач в 7 вечера", "врач", 7) == task_time("зарядка в 7 вечера", "зарядка", 7)
      == "19:00")
check("«врач в 9, вечером тренировка»: an evening word → the usual question for 9",
      task_time("врач в 9, вечером тренировка", "врач", 9) == ("ask", ["09:00", "21:00"]))
check("«футбол после школы в 7» is not a school: as before",
      task_time("футбол после школы в 7", "футбол после школы", 7)
      == task_time("футбол в 7", "футбол", 7))
check("«после детсада / яслей», «after (the) kindergarten» are not places either",
      not any(T._daytime_place(x) for x in ("кружок после детсада", "футбол после детского сада",
                                             "после яслей", "after kindergarten",
                                             "after the school", "після садочка")))
check("«врач в 19» → 19:00: a 24-hour time is kept",
      task_time("врач в 19", "врач", 19) == "19:00")
check("«в школу к 8» in English and other languages: Doctor / Kita / école",
      (task_time("Doctor at 10", "Doctor", 10), task_time("Kita um 3", "Kita", 3),
       task_time("école à 8", "école", 8)) == ("10:00", "15:00", "08:00"))
check("«врач с 2 до 3» → 14:00–15:00",
      task_time("врач с 2 до 3", "врач", 2, end_hour=3) == "14:00–15:00")

print("\nPicking up from school or kindergarten at 7 (owner, 26.12): a question")
ASK7 = ("ask", ["07:00", "19:00"])
for said, title, hour in (
        ("забрать Глеба из садика завтра в 7", "забрать Глеба из садика", 7),
        ("забери Севу со школы завтра в 7", "забрать Севу со школы", 7),
        ("забрать Глеба из садика завтра в 7", "забрать Глеба из садика", 19),
        ("забрать Глеба из садика завтра в 7", "садик", 7),
        ("забрать Глеба из садика завтра в 7", "забрать Глеба", 7),
        ("забрати Гліба з садочка завтра о 7", "забрати Гліба з садочка", 7),
        ("pick Gleb up from school tomorrow at 7", "pick Gleb up from school", 7)):
    got = task_time(said, title, hour)
    check(f"«{said}», title «{title}», hour {hour} → 07:00 or 19:00?", got == ASK7, got)
check("«забрать из садика в 7.30» → 07:30 or 19:30?",
      task_time("забрать из садика в 7.30", "забрать из садика", 7, 30)
      == ("ask", ["07:30", "19:30"]))
check("the model guessed a part of day itself: still a question",
      task_time("забрать из садика в 7", "забрать из садика", 7, part_of_day="evening") == ASK7)
check("the answer «07:00» / «19:00» (a button) is taken, no second question",
      (task_time("07:00", "забрать из садика", 7), task_time("19:00", "забрать из садика", 19),
       task_time("19:00", "забрать из садика", 7, part_of_day="evening"))
      == ("07:00", "19:00", "19:00"))
check("«в 7 утра» → 07:00, «в 7 вечера» → 19:00, also without part_of_day",
      (task_time("забрать из садика в 7 утра", "забрать из садика", 7),
       task_time("забрать из садика в 7 утра", "забрать из садика", 7, part_of_day="morning"),
       task_time("забрать из садика в 7 вечера", "забрать из садика", 7),
       task_time("забрать из садика в 7 вечера", "забрать из садика", 7, part_of_day="evening"))
      == ("07:00", "07:00", "19:00", "19:00"))
check("«садик в 7, забрать в 5»: no question for either",
      (task_time("садик в 7, забрать из садика в 5", "садик", 7),
       task_time("садик в 7, забрать из садика в 5", "забрать из садика", 5)) == ("07:00", "17:00"))
check("«школа в 7» and «забрать справку у врача в 7» stay 07:00",
      (task_time("школа в 7", "школа", 7),
       task_time("забрать справку у врача в 7", "забрать справку у врача", 7)) == ("07:00", "07:00"))
r = run("забирать Глеба из садика по будням в 7", "create_series",
        title="забирать Глеба из садика", weekdays=[0, 1, 2, 3, 4], hour=7)
check("a series asks too", r.get("options") == ["07:00", "19:00"] and not r.get("ok"), r)
r = run("забрать из садика в пятницу в 5", "create_task", title="забрать из садика", weekday=4, hour=5)
r = run("перенеси на 7", "update_task", task_id=r["task"]["id"], hour=7)
check("moving a pickup to 7 asks too", r.get("options") == ["07:00", "19:00"], r)
r = run("забрать из садика завтра с 7 до 8", "set_block", member="Anna", kind="other",
        title="забрать из садика", day="tomorrow", start="07:00", end="08:00")
check("a block asks too", r.get("ask") and not r.get("ok"), r)

print("\nAs before")
check("«зарядка в 9» still asks 09:00 or 21:00",
      task_time("зарядка в 9", "зарядка", 9) == ("ask", ["09:00", "21:00"]))
check("«смена в клинике в 9» (a shift) still asks",
      task_time("смена в клинике в 9", "смена в клинике", 9) == ("ask", ["09:00", "21:00"]))
check("«родительское собрание в школе в 7» is not read as 07:00",
      task_time("родительское собрание в школе в 7", "родительское собрание в школе", 7)
      == task_time("собрание в 7", "собрание", 7))
check("«наврачевать» is not a doctor, «к врачу» is",
      not T._daytime_place("наврачевать") and T._daytime_place("к врачу"))

print("\nSeries, moving a task")
r = run("школа по будням с 8 до 2", "create_series", title="школа",
        weekdays=[0, 1, 2, 3, 4], hour=8, end_hour=2)
check("series «школа с 8 до 2» → 08:00–14:00", r.get("ok") and "08:00–14:00" in str(r), r)
r = run("стоматолог завтра", "create_task", title="стоматолог", day="tomorrow")
tid = r["task"]["id"]
r = run("перенеси стоматолога на 10", "update_task", task_id=tid, hour=10)
check("moving «стоматолог» to 10 → 10:00, no question",
      r.get("ok") and r.get("task", {}).get("time") == "10:00", r)

print("\nBlocks")
r = run("школа у Анны завтра с 8 до 12", "set_block", member="Anna", kind="school",
        day="tomorrow", start="08:00", end="12:00")
check("school block «с 8 до 12» → 08:00–12:00, no question",
      r.get("ok") and r["block"]["time"] == "08:00–12:00", r)
r = run("школа у Анны в среду с 1 до 3", "set_block", member="Anna", kind="school",
        weekday=2, start="01:00", end="03:00")
check("school block «с 1 до 3» → 13:00–15:00", r.get("ok") and r["block"]["time"] == "13:00–15:00", r)
r = run("смена у Анны завтра с 8 до 12", "set_block", member="Anna", kind="work",
        day="tomorrow", start="08:00", end="12:00")
check("a work shift «с 8 до 12» still asks", r.get("ask") and not r.get("ok"), r)

print()
if failures:
    print(f"ПРОВАЛЕНО: {len(failures)}")
    sys.exit(1)
print("Все проверки прошли.")
