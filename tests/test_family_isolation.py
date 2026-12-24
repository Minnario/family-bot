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
    import re
    return re.findall(F[OTHER[fid]] + r"-\w+", text or "")


def reset():
    """Same ids every time: a leaking press in one check must not hide the next one."""
    from db import expand_templates
    with connect() as c:
        c.execute("TRUNCATE tasks, task_templates, habit_marks, blocks, family_chats, "
                  "reminders, block_reminders, digest_log, family_rules, agent_messages, "
                  "pending_actions RESTART IDENTITY CASCADE")
    seed()
    expand_templates(TODAY)


reset()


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


# ------------------------------------------------------------------
# 2. Writes: legacy messages and buttons
# ------------------------------------------------------------------

class FakeQuery:
    def __init__(self, data, chat_id, user_id, text="☀️ сводка"):
        self.data = data
        self.from_user = NS(id=user_id)
        self.message = NS(chat_id=chat_id, message_id=1, text=text, text_html=text,
                          reply_markup=None)
        self.answers, self.edits = [], []

    async def answer(self, text=""):
        self.answers.append(text)

    async def edit_message_text(self, text, **kw):
        self.edits.append(NS(text=text, **kw))

    async def edit_message_reply_markup(self, **kw):
        self.edits.append(NS(text=None, **kw))


async def press(data, chat_id, user_id, text="☀️ сводка"):
    import bot
    q = FakeQuery(data, chat_id, user_id, text)
    await bot.on_callback(NS(callback_query=q), NS(bot=None, bot_data={}))
    return q


def rule(title):
    with connect() as c:
        return c.execute("SELECT * FROM task_templates WHERE title = %s", (title,)).fetchone()


def snapshot():
    with connect() as c:
        return (c.execute("SELECT id, status, date, list, family_id, title FROM tasks "
                          "ORDER BY id").fetchall(),
                c.execute("SELECT id, active, weekdays, family_id FROM task_templates "
                          "ORDER BY id").fetchall(),
                c.execute("SELECT * FROM habit_marks ORDER BY task_id").fetchall())


async def group_buttons_family():
    for mode in ("legacy", "agent"):
        os.environ["MODE"] = mode
        print(f"\nButtons on the other family's items, MODE={mode}")
        for fid, chat, user in ((2, CHAT2, ANNA_TG), (1, CHAT1, VOVA_TG)):
            o = F[OTHER[fid]]
            t_today, t_daily = task_id(f"{o}-today"), task_id(f"{o}-daily")
            r = rule(f"{o}-rule")["id"]
            for data in (f"done:{t_today}", f"pto:{t_today}:1", f"pto:{t_today}:x",
                         f"cancel:{t_today}", f"hmark:{t_daily}", f"tpl_off:{r}",
                         f"tpl_del:{r}"):
                reset()
                before = snapshot()
                q = await press(data, chat, user, "🔁 x" if data.startswith("hmark") else "☀️ x")
                check(f"family {fid} chat, «{data}» on family {OTHER[fid]} item: nothing changed",
                      snapshot() == before, q.answers)
            q = await press(f"post:{t_today}", chat, user)
            shown = " ".join(b.text for e in q.edits if getattr(e, "reply_markup", None)
                             for row in e.reply_markup.inline_keyboard for b in row)
            check(f"family {fid} chat, «post» on family {OTHER[fid]} task: title not shown",
                  f"{o}-today" not in shown, shown)
            reset()
            with connect() as c:
                c.execute("UPDATE task_templates SET active = FALSE WHERE id = %s", (r,))
            before = snapshot()
            await press(f"tpl_on:{r}", chat, user)
            check(f"family {fid} chat, «tpl_on» on family {OTHER[fid]} rule: nothing changed",
                  snapshot() == before)
        reset()

        before = snapshot()
        await press(f"done:{task_id('F1-today')}", STRANGER_CHAT, 4242)
        check("unknown chat: «done» changes nothing", snapshot() == before)

    os.environ["MODE"] = "agent"
    print("\nButtons on own items still work")
    q = await press(f"done:{task_id('F2-timed')}", CHAT2, ANNA_TG)
    check("family 2 closes its own task", status("F2-timed") == "done", q.answers)
    q = await press(f"done:{task_id('F1-timed')}", CHAT1, VOVA_TG)
    check("family 1 closes its own task", status("F1-timed") == "done", q.answers)
    os.environ["MODE"] = "legacy"
    q = await press(f"hmark:{task_id('F1-daily')}", CHAT1, VOVA_TG, "🔁 x")
    with connect() as c:
        marked = c.execute("SELECT 1 FROM habit_marks WHERE task_id = %s",
                           (task_id("F1-daily"),)).fetchone()
    check("legacy: family 1 marks its habit", marked is not None, q.answers)


class FakeParse:
    """Stands in for the legacy LLM parser: returns a fixed result."""
    def __init__(self, result):
        self.result, self.calls = result, []

    def __call__(self, text, open_tasks, today):
        self.calls.append(open_tasks)
        return dict(self.result, _usage={})


def group_legacy_messages():
    import handle
    import router
    os.environ["MODE"] = "legacy"
    print("\nLegacy messages")
    real = handle.parse
    try:
        for fid, chat in ((1, CHAT1), (2, CHAT2)):
            o = OTHER[fid]
            for action, extra in (("complete", {}), ("cancel", {}),
                                  ("reschedule", {"new_date": None, "keep_time": True})):
                reset()
                handle.parse = FakeParse(dict({"action": action,
                                               "task_id": task_id(f"{F[o]}-overdue")}, **extra))
                before = snapshot()
                router.route_message("закрой это", chat, None, None)
                check(f"family {fid} chat: legacy {action} of family {o} task does nothing",
                      snapshot() == before)
            reset()
            handle.parse = FakeParse({"action": "cancel", "task_id": task_id(f"{F[o]}-today")})
            before = snapshot()
            router.route_message("отмени все", chat, None, None)
            check(f"family {fid} chat: legacy «отмени все» does not touch family {o}",
                  snapshot() == before)

        reset()
        spy = FakeParse({"action": "clarify", "clarification": {"question": "?", "options": []}})
        handle.parse = spy
        router.route_message("что-то", CHAT1, None, None)
        titles = [t["title"] for t in (spy.calls[0] if spy.calls else [])]
        check("family 1 legacy parser sees only family 1 open tasks",
              titles and all(t.startswith("F1-") for t in titles), titles)

        handle.parse = FakeParse({"action": "create", "tasks": [{
            "title": "купить хлеб", "assignee": None, "list": "backlog", "date": None,
            "time_mode": "undated"}]})
        router.route_message("купить хлеб", CHAT1, None, None)
        with connect() as c:
            row = c.execute("SELECT family_id FROM tasks WHERE title = 'купить хлеб'").fetchone()
        check("legacy task without a person goes to the chat's family", row and row["family_id"] == 1,
              row)

        handle.parse = spy
        spy.calls.clear()
        before = snapshot()
        r = router.route_message("купить молоко", CHAT2, None, None)
        check("legacy mode in family 2 chat (no legacy members): refused, parser not called",
              not spy.calls and snapshot() == before, r and r.text)
        before = snapshot()
        r = router.route_message("купить молоко", STRANGER_CHAT, None, 4242)
        check("legacy mode in an unknown chat: refused, parser not called",
              not spy.calls and snapshot() == before, r and r.text)

        # Same rule title in both families: family 1 must create its own, not
        # "update" family 2's (find_active_template had no family filter).
        with connect() as c:
            c.execute("""INSERT INTO task_templates (family_id, title, weekdays, time_mode)
                         VALUES (2, 'домашка', '{4}', 'allday')""")
        mon = TODAY + timedelta(days=(7 - TODAY.weekday()) % 7 or 7)
        handle.parse = FakeParse({"action": "create", "tasks": [{
            "title": "домашка", "assignee": None, "list": "scheduled", "date": mon.isoformat(),
            "time_mode": "allday"}]})
        router.route_message("домашка понедельник среда четверг", CHAT1, None, None)
        with connect() as c:
            rows = c.execute("SELECT family_id, weekdays FROM task_templates "
                             "WHERE title = 'домашка' ORDER BY family_id").fetchall()
        check("legacy rule: family 2's rule with the same title untouched, family 1 gets its own",
              [(r["family_id"], r["weekdays"]) for r in rows] == [(1, [0, 2, 3]), (2, [4])], rows)
    finally:
        handle.parse = real


# ------------------------------------------------------------------
# 3. Buttons: who may press them
# ------------------------------------------------------------------

SEVA_TG, STRANGER_TG = 9003, 4242


async def group_button_rights():
    os.environ["MODE"] = "agent"
    print("\nButton rights, MODE=agent")
    cases = [("Сева (family 1, no can_edit_tasks)", SEVA_TG),
             ("a Telegram user not linked to any member", STRANGER_TG),
             ("Anna (family 2) in family 1's chat", ANNA_TG)]
    for who, user in cases:
        for data in ("done:{t}", "pto:{t}:1", "cancel:{t}", "hmark:{d}", "tpl_off:{r}",
                     "tpl_del:{r}"):
            reset()
            with connect() as c:
                c.execute("UPDATE members SET telegram_user_id = %s WHERE name = 'Сева'",
                          (SEVA_TG,))
            d = data.format(t=task_id("F1-today"), d=task_id("F1-daily"), r=rule("F1-rule")["id"])
            before = snapshot()
            q = await press(d, CHAT1, user, "🔁 x" if d.startswith("hmark") else "☀️ x")
            check(f"{who} presses «{d}»: nothing changed, told why",
                  snapshot() == before and q.answers and q.answers[-1], q.answers)
    reset()
    q = await press(f"done:{task_id('F1-today')}", CHAT1, VOVA_TG)
    check("owner Вова still closes the task", status("F1-today") == "done", q.answers)

    os.environ["MODE"] = "legacy"
    print("\nButton rights, MODE=legacy (no members linked in the old bot)")
    reset()
    q = await press(f"done:{task_id('F1-today')}", CHAT1, STRANGER_TG)
    check("legacy: anyone in family 1's chat closes its task, as before",
          status("F1-today") == "done", q.answers)
    reset()


# ------------------------------------------------------------------
# 4. Scheduler
# ------------------------------------------------------------------

class FakeBot:
    def __init__(self, fail_chat=None):
        self.sent, self.fail_chat = [], fail_chat

    async def send_message(self, chat_id, text, **kw):
        if chat_id == self.fail_chat:
            raise RuntimeError("Telegram said no")
        self.sent.append((chat_id, text))
        return NS(message_id=len(self.sent))


def local(h, m, s=30):
    return datetime(TODAY.year, TODAY.month, TODAY.day, h, m, s, tzinfo=TZ)


def by_chat(bot):
    out = {}
    for chat, text in bot.sent:
        out.setdefault(chat, []).append(text)
    return out


async def group_scheduler():
    import scheduler
    from agent import store
    from datetime import timezone

    print("\nScheduler, legacy jobs (bound to the .env chat)")
    for fid, chat in ((1, CHAT1), (2, CHAT2)):
        reset()
        b = FakeBot()
        await scheduler.timed_reminders(b, chat, local(14, 50))
        text = " ".join(t for _, t in b.sent)
        check(f"legacy timed reminders to family {fid} chat: only its tasks",
              F[fid] + "-timed" in text and not leaks(text, fid), b.sent)
        b = FakeBot()
        await scheduler.daypart_reminders(b, chat, "evening", local(17, 0))
        text = " ".join(t for _, t in b.sent)
        check(f"legacy evening ping to family {fid} chat: only its tasks",
              F[fid] + "-evening" in text and not leaks(text, fid), b.sent)
        for digest in (scheduler.morning_digest, scheduler.evening_digest):
            b = FakeBot()
            await digest(b, chat, local(8, 0))
            text = " ".join(t for _, t in b.sent)
            check(f"legacy {digest.__name__} to family {fid} chat: only its data",
                  text and not leaks(text, fid), text[:200])
    b = FakeBot()
    await scheduler.timed_reminders(b, STRANGER_CHAT, local(14, 50))
    await scheduler.daypart_reminders(b, STRANGER_CHAT, "evening", local(17, 0))
    check("legacy jobs for an unlinked chat send nothing", not b.sent, b.sent)

    print("\nScheduler, agent mode: every family separately")
    reset()
    with connect() as c:
        c.execute("INSERT INTO family_rules (family_id, kind, time_start, time_end) "
                  "VALUES (2, 'quiet_hours', '16:30', '18:00')")
    b = FakeBot()
    sent = await scheduler.family_dayparts(b, local(17, 0).astimezone(timezone.utc)) \
        if hasattr(scheduler, "family_dayparts") else None
    got = by_chat(b)
    check("agent evening ping: family 1 gets its own tasks in its own chat",
          sent is not None and "F1-evening" in " ".join(got.get(CHAT1, []))
          and not leaks(" ".join(got.get(CHAT1, [])), 1), got)
    check("agent evening ping: family 2 in its quiet hours gets nothing",
          sent is not None and not got.get(CHAT2), got)

    class App:
        def __init__(self):
            self.job_queue = self
            self.names = []

        def run_daily(self, cb, time=None, name=None):
            self.names.append(name)

        def run_repeating(self, cb, interval=None, first=None, name=None):
            self.names.append(name)

        def run_once(self, cb, when=None, name=None):
            self.names.append(name)

    os.environ["MODE"] = "agent"
    app = App()
    scheduler.register_jobs(app, CHAT1)
    check("agent mode: no daypart job bound to the .env chat",
          not [n for n in app.names if n and n.startswith("daypart_")], app.names)

    print("\nScheduler: one family's error does not stop the others")
    reset()
    real_rules = store.rules

    def broken_rules(fid):
        if fid == 1:
            raise RuntimeError("broken family 1")
        return real_rules(fid)
    store.rules = broken_rules
    try:
        b = FakeBot()
        try:
            await scheduler.family_reminders(b, local(14, 50).astimezone(timezone.utc))
        except RuntimeError:
            pass
        check("family 1 fails in reminders → family 2 still gets its reminder",
              "F2-timed" in " ".join(by_chat(b).get(CHAT2, [])), b.sent)
    finally:
        store.rules = real_rules

    reset()
    b = FakeBot(fail_chat=CHAT1)
    try:
        await scheduler.family_digests(b, local(8, 1).astimezone(timezone.utc))
    except RuntimeError:
        pass
    check("Telegram refuses family 1's digest → family 2 still gets its digest",
          by_chat(b).get(CHAT2), b.sent)

    reset()
    b = FakeBot(fail_chat=CHAT1)
    if hasattr(scheduler, "family_dayparts"):
        try:
            await scheduler.family_dayparts(b, local(17, 0).astimezone(timezone.utc))
        except RuntimeError:
            pass
    check("Telegram refuses family 1's ping → family 2 still gets its ping",
          "F2-evening" in " ".join(by_chat(b).get(CHAT2, [])), b.sent)


# ------------------------------------------------------------------
# 5. Agent entry: the chat's family, not only the writer's
# ------------------------------------------------------------------

class SpyModel:
    """Fake Anthropic client: records every request, answers "ok"."""
    def __init__(self):
        self.calls = []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        return NS(content=[NS(type="text", text="ok")], stop_reason="end_turn",
                  usage=NS(input_tokens=1, output_tokens=1, cache_read_input_tokens=0,
                           cache_creation_input_tokens=0))


def agent_turns(chat):
    with connect() as c:
        return c.execute("SELECT family_id FROM agent_messages WHERE chat_id = %s",
                         (chat,)).fetchall()


def group_agent_entry():
    from agent import loop as L
    from agent import store
    os.environ["MODE"] = "agent"
    print("\nAgent entry")
    reset()
    cases = [("Anna (family 2) in family 1's group", CHAT1, ANNA_TG),
             ("Вова (family 1) in family 2's group", CHAT2, VOVA_TG),
             ("Вова in a group linked to no family", STRANGER_CHAT, VOVA_TG),
             ("no Telegram user in family 2's group", CHAT2, None),
             ("no Telegram user in an unlinked group", STRANGER_CHAT, None)]
    for who, chat, user in cases:
        m = SpyModel()
        before = len(agent_turns(chat))
        r = L.handle_agent_message("что у нас завтра?", chat, None, user, client=m)
        check(f"{who}: refused, model not called, nothing saved",
              not m.calls and len(agent_turns(chat)) == before, (r.text, len(m.calls)))

    m = SpyModel()
    r = L.handle_agent_message("что у нас завтра?", VOVA_TG, None, VOVA_TG, client=m)
    check("Вова in a private chat with the bot: answered for family 1",
          m.calls and {t["family_id"] for t in agent_turns(VOVA_TG)} == {1}, r.text)
    m = SpyModel()
    r = L.handle_agent_message("что у нас завтра?", CHAT2, None, ANNA_TG, client=m)
    # Anna's first message: the introduction line comes first (code, 23.12).
    check("Anna in her own family's group: answered", m.calls and r.text.endswith("ok"), r.text)

    print("\nConfirmation buttons ✅ in another family's chat")
    for fid, own_chat, user, other_chat in ((1, CHAT1, VOVA_TG, CHAT2), (2, CHAT2, ANNA_TG, CHAT1)):
        reset()
        mid = 1 if fid == 1 else 5
        aid = store.insert_pending(fid, mid, "cancel_tasks",
                                   {"task_ids": [task_id(f"{F[fid]}-today")]}, "cancel")
        note, ok = L.on_confirm(other_chat, user, aid, True, "x")
        check(f"family {fid} member presses ✅ in family {OTHER[fid]}'s chat: nothing done",
              not ok and status(f"{F[fid]}-today") == "pending", note)
        note, ok = L.on_confirm(own_chat, user, aid, True, "x")
        check(f"family {fid} member presses ✅ in own chat: done",
              ok and status(f"{F[fid]}-today") == "cancelled", note)


# ------------------------------------------------------------------
# 6. Habit marks (Vova, 18.12): own and family habits — any member with
#    can_use_app; someone else's habit — only with can_edit_tasks.
# ------------------------------------------------------------------

def marked(title):
    with connect() as c:
        return c.execute("SELECT 1 FROM habit_marks hm JOIN tasks t ON t.id = hm.task_id "
                         "WHERE t.title = %s", (title,)).fetchone() is not None


async def group_habit_marks():
    os.environ["MODE"] = "agent"
    print("\nHabit marks")
    SASHA_TG = 9004

    def setup(seva_app=True):
        reset()
        with connect() as c:
            # Since migration 022 a tick is its own right, given to everyone
            # who had the app (can_mark_done = can_edit_tasks OR can_use_app).
            c.execute("UPDATE members SET telegram_user_id = %s, can_use_app = %s, "
                      "can_mark_done = %s, can_edit_tasks = FALSE WHERE name = 'Сева'",
                      (SEVA_TG, seva_app, seva_app))
            c.execute("UPDATE members SET telegram_user_id = %s WHERE name = 'Саша'", (SASHA_TG,))
            c.execute("""INSERT INTO tasks (family_id, member_id, title, list, time_mode, carry_over)
                         VALUES (1, 3, 'F1-seva-habit', 'daily', 'allday', FALSE),
                                (1, NULL, 'F1-home-habit', 'daily', 'allday', FALSE)""")

    cases = [("Сева (app, no edit) marks his own habit", True, SEVA_TG, "F1-seva-habit", True),
             ("Сева marks a family habit", True, SEVA_TG, "F1-home-habit", True),
             ("Сева marks Вова's habit", True, SEVA_TG, "F1-daily", False),
             ("Сева without can_use_app marks his own habit", False, SEVA_TG, "F1-seva-habit", False),
             ("Саша (can_edit_tasks) marks Вова's habit", True, SASHA_TG, "F1-daily", True),
             ("owner Вова marks Сева's habit", True, VOVA_TG, "F1-seva-habit", True),
             ("Anna (family 2) marks family 1's family habit", True, ANNA_TG, "F1-home-habit", False)]
    for name, app, user, title, allowed in cases:
        setup(app)
        q = await press(f"hmark:{task_id(title)}", CHAT1, user, "🔁 x")
        check(f"{name}: {'marked' if allowed else 'refused'}", marked(title) == allowed, q.answers)
    reset()


# ------------------------------------------------------------------
# 7. Which chats are served (Vova, 18.12, answer 9): the .env group and a
#    private chat of someone who already picked themselves in «Кто ты?».
#    Every other chat is refused.
# ------------------------------------------------------------------

async def group_private_chats():
    import router
    from agent import loop as L
    from agent import store
    print("\nPrivate chats")
    for mode in ("legacy", "agent"):
        os.environ["MODE"] = mode
        reset()
        r = router.route_message("что сегодня", VOVA_TG, None, VOVA_TG)
        check(f"{mode}: Вова's private chat — his family's summary",
              "F1-today" in r.text and not leaks(r.text, 1), r.text[:200])
        r = router.route_message("что сегодня", STRANGER_TG, None, STRANGER_TG)
        check(f"{mode}: private chat of someone not picked — refused",
              "F1-" not in r.text and "F2-" not in r.text, r.text[:200])
        r = router.route_message("что сегодня", -7777, None, VOVA_TG)
        check(f"{mode}: Вова in a group that is not linked — refused",
              "F1-" not in r.text and "F2-" not in r.text, r.text[:200])
        q = await press(f"done:{task_id('F1-today')}", VOVA_TG, VOVA_TG)
        check(f"{mode}: ✅ in Вова's private chat closes his family's task",
              status("F1-today") == "done", q.answers)
        reset()
        q = await press(f"done:{task_id('F1-today')}", STRANGER_TG, STRANGER_TG)
        check(f"{mode}: ✅ in a private chat of someone not picked — nothing changed",
              status("F1-today") == "pending", q.answers)

    os.environ["MODE"] = "agent"
    reset()
    r = router.route_message("что сегодня", ANNA_TG, None, ANNA_TG)
    check("agent: Anna's private chat — family 2 only",
          "F2-today" in r.text and not leaks(r.text, 2), r.text[:200])
    m = SpyModel()
    r = L.handle_agent_message("привет", STRANGER_TG, None, STRANGER_TG, client=m)
    check("agent: message in a private chat of someone not picked — refused, no «Кто ты?»",
          not m.calls and r.markup is None, r.text)
    aid = store.insert_pending(1, 1, "cancel_tasks",
                               {"task_ids": [task_id("F1-today")]}, "cancel")
    note, ok = L.on_confirm(VOVA_TG, VOVA_TG, aid, True, "x")
    check("agent: ✅ confirmation in Вова's private chat works",
          ok and status("F1-today") == "cancelled", note)
    reset()


GROUPS = [group_summaries, group_startup, group_buttons_family, group_legacy_messages,
          group_button_rights, group_scheduler, group_agent_entry, group_habit_marks,
          group_private_chats]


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
