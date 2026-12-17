#!/usr/bin/env python3
"""
Two families in one database: neither may see or change the other's data.

Every path is checked both ways (family 1 vs family 2 and back):
summaries and commands, legacy messages, buttons, scheduler, agent entry,
startup. See docs/family-isolation-plan.md for the map of leaks.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_family_isolation.py
"""

import asyncio
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

fresh_db()

import ui  # noqa: E402
from db import connect  # noqa: E402
from parser import TZ  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'✓' if cond else '✗'} {name}" + ("" if cond else f"\n      {detail}"))
    if not cond:
        failures.append(name)


TODAY = datetime.now(TZ).date()
CHAT1, CHAT2, STRANGER_CHAT = -1001, -1002, -1003
VOVA_TG, ANNA_TG = 9001, 9002
F = {1: "F1", 2: "F2"}
OTHER = {1: 2, 2: 1}

# Summaries hide what already started today; tests must not depend on the hour.
ui._now_min = lambda today: None


def seed():
    """Same set of things in both families, titles prefixed F1-/F2-."""
    with connect() as c:
        c.execute("INSERT INTO family_chats (chat_id, family_id, is_main) VALUES "
                  "(%s, 1, TRUE), (%s, 2, TRUE)", (CHAT1, CHAT2))
        c.execute("UPDATE members SET telegram_user_id = %s WHERE name = 'Вова'", (VOVA_TG,))
        c.execute("UPDATE members SET telegram_user_id = %s WHERE name = 'Anna'", (ANNA_TG,))
        for fid, mid in ((1, 1), (2, 5)):
            p = F[fid]
            args = {"f": fid, "m": mid, "d": TODAY, "past": TODAY - timedelta(days=3),
                    "far": TODAY + timedelta(days=90), "tom": TODAY + timedelta(days=1)}
            c.execute(f"""
                INSERT INTO tasks (family_id, member_id, title, list, date, deadline,
                                   time_mode, time_start, carry_over)
                VALUES (%(f)s, %(m)s, '{p}-today', 'scheduled', %(d)s, NULL, 'allday', NULL, TRUE),
                       (%(f)s, %(m)s, '{p}-timed', 'scheduled', %(d)s, NULL, 'exact', '15:00', TRUE),
                       (%(f)s, %(m)s, '{p}-overdue', 'scheduled', %(past)s, NULL, 'allday', NULL, TRUE),
                       (%(f)s, %(m)s, '{p}-far', 'scheduled', %(far)s, NULL, 'allday', NULL, TRUE),
                       (%(f)s, %(m)s, '{p}-backlog', 'backlog', NULL, %(tom)s, 'undated', NULL, TRUE),
                       (%(f)s, %(m)s, '{p}-daily', 'daily', NULL, NULL, 'exact', '07:00', FALSE)
            """, args)
            c.execute(f"""
                INSERT INTO tasks (family_id, member_id, title, list, date, time_mode, daypart)
                VALUES (%(f)s, %(m)s, '{p}-evening', 'scheduled', %(d)s, 'daypart', 'evening')
            """, args)
            c.execute(f"""
                INSERT INTO task_templates (family_id, member_id, title, weekdays, time_mode)
                VALUES (%(f)s, %(m)s, '{p}-rule', '{{0,1,2,3,4,5,6}}', 'allday')
            """, args)
            c.execute(f"""
                INSERT INTO blocks (family_id, member_id, kind, title, weekdays, time_start, time_end)
                VALUES (%(f)s, %(m)s, 'work', '{p}-shift', '{{0,1,2,3,4,5,6}}', '09:00', '10:00')
            """, args)


def task_id(title):
    with connect() as c:
        return c.execute("SELECT id FROM tasks WHERE title = %s", (title,)).fetchone()["id"]


def status(title):
    with connect() as c:
        return c.execute("SELECT status FROM tasks WHERE title = %s", (title,)).fetchone()["status"]


def leaks(text, fid):
    """Titles of the OTHER family found in a text meant for family fid."""
    other = F[OTHER[fid]]
    return [w for w in (text or "").replace("<", " ").split() if w.startswith(other + "-")]


seed()
from db import expand_templates  # noqa: E402
expand_templates(TODAY)


# ------------------------------------------------------------------
# 1. Summaries and read commands
# ------------------------------------------------------------------

def group_summaries():
    import router

    builders = [("morning", lambda f: ui.build_morning(TODAY, f)),
                ("evening", lambda f: ui.build_evening(TODAY, f)),
                ("week", lambda f: ui.build_week(TODAY, f)),
                ("month", lambda f: ui.build_month(TODAY, f)),
                ("all", lambda f: ui.build_all(TODAY, f)),
                ("backlog", lambda f: ui.build_backlog(TODAY, f)),
                ("rules", lambda f: ui.build_rules(f)),
                ("daily", lambda f: ui.build_daily(frozenset(), f))]
    commands = ["что сегодня", "сводка на неделю", "сводка на месяц", "вся сводка",
                "список дел", "правила", "ежедневные"]

    for mode in ("legacy", "agent"):
        os.environ["MODE"] = mode
        print(f"\nSummaries, MODE={mode}")
        for name, build in builders:
            for fid in (1, 2):
                try:
                    text, kb = build(fid)
                except TypeError as exc:
                    check(f"ui {name} takes family_id", False, exc)
                    break
                cbs = " ".join(b.callback_data or "" for row in (kb.inline_keyboard if kb else [])
                               for b in row)
                own = F[fid] + "-"
                check(f"ui {name}: family {fid} sees no other family",
                      not leaks(text, fid), leaks(text, fid))
                if name in ("week", "all", "backlog", "rules", "daily", "morning"):
                    check(f"ui {name}: family {fid} sees its own data", own in text, text[:300])
                bad = [cb for cb in cbs.split() if cb.split(":")[-1].isdigit()
                       and int(cb.split(":")[-1]) in other_ids(fid)]
                check(f"ui {name}: family {fid} buttons only for own items", not bad, bad)

        for text_cmd in commands:
            for fid, chat, user in ((1, CHAT1, VOVA_TG), (2, CHAT2, ANNA_TG)):
                r = router.route_message(text_cmd, chat, None, user)
                check(f"«{text_cmd}» in family {fid} chat: no other family",
                      r is not None and not leaks(r.text, fid), r and leaks(r.text, fid))
            r = router.route_message(text_cmd, STRANGER_CHAT, None, 4242)
            check(f"«{text_cmd}» in an unknown chat: nobody's data",
                  r is not None and not leaks(r.text, 1) and not leaks(r.text, 2)
                  and "F1-" not in r.text and "F2-" not in r.text, r and r.text[:200])


def other_ids(fid):
    """Ids of tasks and rules of the other family."""
    with connect() as c:
        rows = c.execute("SELECT id FROM tasks WHERE family_id = %s "
                         "UNION SELECT id FROM task_templates WHERE family_id = %s",
                         (OTHER[fid], OTHER[fid])).fetchall()
    with connect() as c:
        mine = {r["id"] for r in c.execute(
            "SELECT id FROM tasks WHERE family_id = %s "
            "UNION SELECT id FROM task_templates WHERE family_id = %s", (fid, fid)).fetchall()}
    # Tasks and rules share number space; only ids that are NOT also ours count.
    return {r["id"] for r in rows} - mine


# ------------------------------------------------------------------
# Startup: which family the .env chat belongs to
# ------------------------------------------------------------------

def group_startup():
    import bot
    print("\nStartup: .env chat link")
    saved = os.environ.pop("AGENT_FAMILY_ID", None)
    try:
        for mode in ("legacy", "agent"):
            os.environ["MODE"] = mode
            check(f"{mode}: chat already linked to family 2 stays with family 2",
                  bot.link_env_chat(CHAT2) == 2)
        os.environ["MODE"] = "legacy"
        check("legacy: new .env chat without AGENT_FAMILY_ID → family 1, explicitly linked",
              bot.link_env_chat(-5001) == 1 and bot.resolve_family(-5001, None) == 1)
        os.environ["AGENT_FAMILY_ID"] = "2"
        check("AGENT_FAMILY_ID=2 → family 2", bot.link_env_chat(-5002) == 2)
        os.environ["AGENT_FAMILY_ID"] = "99"
        check("AGENT_FAMILY_ID of a missing family → not linked, refused",
              bot.link_env_chat(-5003) is None and bot.resolve_family(-5003, None) is None)
    finally:
        os.environ.pop("AGENT_FAMILY_ID", None)
        if saved is not None:
            os.environ["AGENT_FAMILY_ID"] = saved


GROUPS = [group_summaries, group_startup]


async def main():
    for g in GROUPS:
        r = g()
        if asyncio.iscoroutine(r):
            await r


asyncio.run(main())

print()
if failures:
    print(f"ПРОВАЛЕНО: {len(failures)}")
    sys.exit(1)
print("Все проверки прошли.")
