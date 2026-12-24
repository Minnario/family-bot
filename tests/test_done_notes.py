#!/usr/bin/env python3
"""
Every changing tool leaves a note in the history (loop.saved_note: the system record).

Case 23.12 (app chat): set_block had no note; the next turn the model did
not know the 18:00–19:00 shift was saved and added it a second time.

1. By the list: every tool outside LOOK_ONLY is in loop.NOTES or
   loop.NOTED_ELSEWHERE. A new changing tool without a note fails here.
2. For real: each changing tool is called and its note is not empty.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_done_notes.py
"""

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

fresh_db()

from agent import loop as L  # noqa: E402
from agent import tools as T  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(f"  {'✓' if ok else '✗'} {name}" + ("" if ok else f": {detail}"))
    if not ok:
        failures.append(name)


print("\nПометки изменяющих инструментов")
changing = {s["name"] for s in T.SPECS} - L.LOOK_ONLY
missing = changing - set(L.NOTES) - L.NOTED_ELSEWHERE
check("у каждого изменяющего инструмента есть пометка", not missing,
      f"нет пометки: {sorted(missing)} — добавь в loop.NOTES")
check("в NOTES нет лишних имён", not (set(L.NOTES) - changing), str(set(L.NOTES) - changing))

ctx = T.Ctx.build(1, 1, datetime(2026, 12, 14, 15, 37))     # Monday, as in agent_eval
seen = {}


def run(tool, **args):
    out = T.run_tool(ctx, tool, args)
    seen[tool] = (out, L.done_note(tool, out))
    return out


task = run("create_task", title="стоматолог", member="Вова", date="2026-12-16", hour=15)
run("update_task", task_id=task["task"]["id"], hour=16)
run("complete_task", task_id=task["task"]["id"])
t2 = run("create_task", title="купить хлеб")
run("cancel_tasks", task_ids=[t2["task"]["id"]])
series = run("create_series", title="теннис", weekdays=[1, 3], member="Сева", hour=16)
run("update_series", series_id=series["series_id"], end_date="2027-03-01")
run("cancel_series", series_id=series["series_id"])
block = run("set_block", member="Саша", kind="work", day="tomorrow", start="18:00", end="19:00")
run("delete_block", block_id=block["block"]["id"])
run("propose_shifts", member="Саша", shifts=[{"date": "2026-12-18", "start": "12:00", "end": "20:00"},
                                             {"date": "2026-12-19", "start": "07:00", "end": "15:00"}])
run("propose_tasks", tasks=[{"title": "стоматолог", "date": "2026-12-18", "start": "10:30",
                              "member": "Вова"}])
run("set_rule", kind="quiet_hours", said="не ставь ничего после 22", start="22:00", end="07:00")
goal = run("set_goal", title="математика", per_week=3, duration_min=30, member="Сева", lead="Вова")
run("plan_week")
run("stop_goal", goal_id=goal.get("goal_id"))
note = run("remember", fact="Сева любит теннис", member="Сева")
run("forget", fact_id=note.get("id"))
run("set_reminders", minutes_before=[30, 0], member="Вова")
run("set_summary_time", kind="morning", time="07:30")
run("update_member", member="Сева", age=10)

for tool in sorted(changing):
    if tool not in seen:
        check(f"{tool}: вызван в тесте", False, "добавь вызов сюда")
        continue
    out, note = seen[tool]
    if not out.get("ok"):
        check(f"{tool}: сработал", False, str(out)[:200])
        continue
    if tool == "plan_week" and not out.get("needs_confirmation"):
        check(f"{tool}: нечего добавить — пометки нет", note == "", note)
        continue
    check(f"{tool}: пометка", bool(note), str(out)[:200])

_, n = seen["set_block"]
check("пометка смены: номер, кто, когда", f"#{block['block']['id']}" in n and "Саша" in n
      and "18:00–19:00" in n, n)
T.set_block(ctx, member="Саша", kind="work", date="2026-12-17", start="18:00", end="19:00")
again = T.set_block(ctx, member="Саша", kind="work", date="2026-12-17", start="18:00", end="19:00")
check("повтор смены — «already existed»", L.done_note("set_block", again).startswith("already existed"),
      L.done_note("set_block", again))

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
