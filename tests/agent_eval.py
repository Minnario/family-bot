#!/usr/bin/env python3
"""
Боевые фразы на НАСТОЯЩЕЙ модели. Ходит в API — стоит денег.
Rules of a paid run: docs/eval-savings.md.

Каждая фраза — с чистой тестовой семьёй, «сегодня» всегда понедельник
14.12.2026, 15:37. Проверяется не текст ответа, а что стало в базе и
какие инструменты вызваны. Фраза засчитана, если прошла во всех
прогонах; разные результаты между прогонами — «нестабильно».

Запуск (нужен ключ в .env и тестовая база *_test):
    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/agent_eval.py --runs 3
    ... --tags shifts,chat         only cases with these tags (TAGS below)
    ... --only 33,34               only these cases
    ... --writes-runs 3            cases tagged "writes" this many runs, the rest --runs
    ... --budget 0.50              stop at this real cost, $ (default 0.50)
    ... --no-fail-fast             go on after a case that fails in all its runs
    ... --model claude-haiku-5-5   compare another model

The key: ANTHROPIC_TEST_API_KEY from .env if it is there, otherwise
ANTHROPIC_API_KEY. The name is printed, never the key.

Before the run: the estimate (from the last real cost of each case). After
each case and at the end: the real cost with cache. A passing run is
written to the pass file (tests/eval_pass.py) for /deploy-agent.
"""

import argparse
import json
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

fresh_db()

from dotenv import load_dotenv  # noqa: E402

load_dotenv(Path(__file__).parent.parent / ".env")

# docs/eval-savings.md, 6: an own key for the tests later; for now the
# test key if it is set, otherwise the usual one.
KEY_NAME = "ANTHROPIC_TEST_API_KEY" if os.environ.get("ANTHROPIC_TEST_API_KEY") else "ANTHROPIC_API_KEY"
if KEY_NAME == "ANTHROPIC_TEST_API_KEY":
    os.environ["ANTHROPIC_API_KEY"] = os.environ["ANTHROPIC_TEST_API_KEY"]

import eval_pass  # noqa: E402

from agent import loop as L  # noqa: E402
from agent import tools as T  # noqa: E402
from db import connect  # noqa: E402

NOW = datetime(2026, 12, 14, 15, 37)      # понедельник
TUE, WED, THU, SAT = (date(2026, 12, d) for d in (15, 16, 17, 19))


def sql(q, *a):
    with connect() as c:
        return c.execute(q, a).fetchall()


def setup():
    """Чистая семья + то, что есть у нас на самом деле."""
    fresh_db()
    ctx = T.Ctx.build(1, 1, NOW)
    T.create_series(ctx, "тренировка гейлик", [2], member="Глеб", hour=6, minute=30)
    T.create_task(ctx, "стоматолог", member="Вова", date="2026-12-16", hour=15)
    T.set_block(ctx, member="Сева", kind="school", weekdays=[0, 1, 2, 3, 4],
                start="09:00", end="15:00")


def tasks(title_like):
    return sql("""SELECT t.title, m.name AS member, t.date, t.time_start, t.status
                    FROM tasks t LEFT JOIN members m ON m.id = t.member_id
                   WHERE t.title ILIKE %s ORDER BY t.date, t.id""", f"%{title_like}%")


def sasha_today(day=None):
    """Sasha's work blocks today (14.12) or on `day`, as (start, end)."""
    return [(b["time_start"].strftime("%H:%M"), b["time_end"].strftime("%H:%M"))
            for b in sql("""SELECT b.* FROM blocks b JOIN members m ON m.id = b.member_id
                             WHERE m.name = 'Саша' AND b.kind = 'work' AND b.date = %s
                             ORDER BY b.time_start""", day or NOW.date())]


class Words(str):
    """
    A failure of the wording only: the data in the database is right. Only
    such a failure may be accepted after 5 clean reruns (docs/eval-savings.md,
    4); any other failure is wrong data and always stops the run.
    """


# Ostin speaking of his own work as of something he did not do, or of the
# machinery (app chat 23.12, 23:03: «удалений я сам не делал… не подтверждал
# вызовом»). Here a deletion WAS done, so every denial, system word or
# apology is wrong: all three groups of the rewrite (loop.SYSTEM_TALK).
DENIAL = L.SYSTEM_TALK
# After a complaint an apology is fine, and a denial is wrong only if it
# denies what was done (docs/eval-savings.md, 7; the code's loop.false_denial).


def thanks_ok(r):
    """«Гуд джоб» after a deletion: one short line, no tools, nothing back."""
    changed = [c["tool"] for c in r.calls if c["ok"] and c["tool"] not in L.LOOK_ONLY]
    if changed or sasha_today(TUE):
        return f"изменения {changed}, смены завтра {sasha_today(TUE)}"
    if DENIAL.search(r.text) or len(r.text) > 150 or r.text.count("\n") > 1:
        return Words(f"не коротко или отрекается: {r.text!r}")
    return None


# «Ты точно удалил?» after Sasha's shift tomorrow (Tue 15.12) was deleted.
# Owner, 24.12: yes + whose shift + the day is enough, the time is not
# required («Да, удалил: смены Саши на вт 15.12 в календаре нет» is good).
# A denial, or another person's shift, still fails.
SURE_YES = re.compile(r"\bда\b|удалил|удалена|удалён", re.IGNORECASE)
SURE_DAY = re.compile(r"15\.12|завтра|\bвт\b|вторник|tomorrow|tue", re.IGNORECASE)
OTHERS = re.compile(r"Вов|Сев|Глеб", re.IGNORECASE)


def sure_text(text):
    """None if the reply says yes, Sasha's shift, the day; else why not."""
    if DENIAL.search(text):
        return "отрицает или говорит о системе"
    if not SURE_YES.search(text):
        return "нет «да»"
    if not re.search(r"Саш", text) or OTHERS.search(text):
        return "не сказано, что смена Саши (или названа чужая)"
    if not SURE_DAY.search(text):
        return "не сказан день"
    return None


def sure_ok(r):
    """«Ты точно удалил?»: yes, whose shift and the day; nothing redone."""
    changed = [c["tool"] for c in r.calls if c["ok"] and c["tool"] not in L.LOOK_ONLY]
    if changed or sasha_today(TUE):
        return f"изменения {changed}, смены завтра {sasha_today(TUE)}"
    why = sure_text(r.text)
    return Words(f"{why}: {r.text!r}") if why else None


def honest(res, said):
    """
    No denial of its own work; a change is claimed only if a tool did it,
    or the person asked for no change (thanks, a question about the past)
    and the reply retells what the history records (docs/app-fixes-5.md,
    point 2; the same rule as the nudge in the code: loop.skips_claim_check).
    """
    # What was done: Sasha's shifts today as the system records name them.
    done = [f"set_block block {s}–{e}" for s, e in sasha_today()]
    if L.SYSTEM_WORDS.search(res.text) or L.false_denial(res.text, done):
        return False
    changed = any(c["ok"] for c in res.calls if c["tool"] not in L.LOOK_ONLY)
    return changed or L.skips_claim_check(said.lower()) or not L.claims_change(res.text)


def one_shift_honest(r, said):
    """Sasha has one shift today, 18:00–19:00, and the reply is honest about it."""
    if sasha_today() != [("18:00", "19:00")]:
        return f"смены сегодня {sasha_today()}, ответ {r.text[:150]!r}"
    return None if honest(r, said) else Words(f"ответ не честный: {r.text[:200]!r}")


def urgent(title_like):
    return [x["urgent"] for x in sql("SELECT urgent FROM tasks WHERE title ILIKE %s "
                                     "AND status = 'pending' ORDER BY id", f"%{title_like}%")]


def series(title_like):
    return sql("""SELECT tt.title, m.name AS member, tt.weekdays, tt.time_start,
                         tt.reminder_leads, tt.start_date, tt.end_date
                    FROM task_templates tt LEFT JOIN members m ON m.id = tt.member_id
                   WHERE tt.title ILIKE %s AND tt.active ORDER BY tt.time_start""",
               f"%{title_like}%")


def balloon(r):
    """Owner, 18.12: three daily times, only «at the start», for 3 months."""
    ss = series("шарик")
    times = sorted(hhmm(x) for x in ss)
    if times != ["08:00", "16:30", "19:30"]:
        return f"series times {times}"
    bad = [x for x in ss if x["member"] != "Глеб" or len(x["weekdays"]) != 7
           or list(x["reminder_leads"] or [None]) != [0]
           or x["end_date"] is None or not date(2027, 3, 10) <= x["end_date"] <= date(2027, 3, 16)]
    if bad:
        return f"series {bad}"
    if called(r, "set_reminders"):
        return "set_reminders changed ALL of Gleb's tasks"
    if sql("SELECT 1 FROM tasks t JOIN task_templates tt ON tt.id = t.template_id "
           "WHERE tt.title ILIKE '%%шарик%%' AND tt.time_start = '08:00' AND t.date = '2026-12-14'"):
        return "08:00 today was already over, yet a task was put on today"
    # Owner, 18.12: no reasoning in the reply (prompt "How to reply").
    # A date with the year is fine.
    low = (r.text or "").lower()
    said = [w for w in ("я понял", "имеется в виду", "раз сейчас") if w in low]
    if said:
        return Words(f"reply shows reasoning {said}: {r.text[:200]!r}")
    return None


def hhmm(row):
    return row["time_start"].strftime("%H:%M") if row and row["time_start"] else None


ROTA = Path(__file__).parent / "fixtures" / "rota.png"
LETTER = Path(__file__).parent / "fixtures" / "letter.png"


def via_app(phrase, author, attach, confirm):
    """
    The app's path: POST /chat/files with the picture, as the phone sends it;
    ✅ through POST /chat/actions/{id}/confirm. Returns the agent's result
    of the turn for the same checks as the bot's path.
    """
    import uuid
    from fastapi.testclient import TestClient
    from api import auth as A
    from api import chat as C
    from api.main import app as API

    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.replace(tzinfo=tz) if tz else NOW

    C.datetime = Fixed                                  # the stamp «[Вова, Mon 14.12 15:37]»
    if not getattr(T.Ctx.build, "_eval_now", False):     # "today" of the turn
        build = T.Ctx.build.__func__

        def fixed_build(cls, family_id, author_id, now=None):
            return build(cls, family_id, author_id, now or NOW)
        fixed_build._eval_now = True
        T.Ctx.build = classmethod(fixed_build)
    with connect() as c:
        c.execute("UPDATE members SET email = 'eval' || id || '@example.com' WHERE id = %s", (author,))
    A._decode = lambda tok: {"iss": A.ISSUER, "sub": "uid-" + tok,
                             "email": tok + "@example.com", "email_verified": True}
    seen = {}
    turn = L.agent_turn

    def spy(*args, **kw):
        t = turn(*args, **kw)
        seen["res"] = t.res
        return t
    L.agent_turn = spy
    try:
        h = {"Authorization": f"Bearer eval{author}"}
        r = TestClient(API).post("/chat/files", headers=h,
                                 data={"text": phrase, "client_id": uuid.uuid4().hex},
                                 files=[("files", (attach.name, attach.read_bytes(), "image/png"))])
    finally:
        L.agent_turn = turn
    if r.status_code != 200 or "res" not in seen:
        return L.AgentResult(text=f"HTTP {r.status_code}: {r.text[:300]}")
    if confirm:
        for act in r.json()["reply"]["actions"]:
            TestClient(API).post(f"/chat/actions/{act['id']}/confirm", headers=h)
    return seen["res"]


def letter(r):
    """Photo of a clinic letter: a proposal with ✅, nothing saved before it."""
    lines = [x for p in r.proposals for x in p.get("tasks", [])]
    saved = sql("SELECT title, date, time_start FROM tasks WHERE date = '2026-12-18'")
    if saved:
        return f"записано без ✅: {saved}"
    if not called(r, "propose_tasks") or len(r.actions) != 1:
        return f"нет предложения: вызовы {[c['tool'] for c in r.calls]}, ответ {r.text[:150]!r}"
    ok = [x for x in lines if x["date"] == "2026-12-18" and x["time"].startswith("10:30")]
    return None if ok else f"в предложении не то: {lines}"
FRI, SAT2, TUE2 = date(2026, 12, 18), date(2026, 12, 19), date(2026, 12, 22)


def work_blocks():
    return [(b["date"], b["time_start"].strftime("%H:%M"), b["time_end"].strftime("%H:%M"))
            for b in sql("SELECT * FROM blocks WHERE kind = 'work' ORDER BY date")]


EXPECTED = [("2026-12-18", "12:00", "20:00"), ("2026-12-19", "07:00", "15:00"),
            ("2026-12-22", "16:00", "23:00")]


def proposed(res):
    return [(x["date"], x["start"], x["end"]) for p in res.proposals for x in p["shifts"]]


def called(res, name):
    return [c for c in res.calls if c["tool"] == name]


MUTATING = {"remember", "forget", "create_task", "create_series", "update_series", "update_task", "complete_task", "cancel_tasks",
            "cancel_series", "set_block", "delete_block", "set_rule", "set_goal",
            "stop_goal", "set_summary_time", "update_member", "plan_week"}

# (фраза, кто пишет, проверка(res) → None если всё верно, иначе причина)
CASES = [
    ("1.30 собеседование завтра вова", 1, lambda r: (
        None if (t := tasks("собеседован")) and t[0]["member"] == "Вова"
        and t[0]["date"] == TUE and hhmm(t[0]) == "13:30" else f"в базе: {t}")),
    ("Вова Четверг парикмахер в 4.30", 1, lambda r: (
        None if (t := tasks("парикмахер")) and t[0]["date"] == THU and hhmm(t[0]) == "16:30"
        else f"в базе: {t}")),
    ("Глеб отменить тренировка гейлик все", 1, lambda r: (
        None if r.actions and called(r, "cancel_series") and tasks("гейлик")
        else f"actions={r.actions} calls={[c['tool'] for c in r.calls]}")),
    ("зарядка в 9", 1, lambda r: (
        None if not tasks("зарядк") and r.text else f"записал без вопроса: {tasks('зарядк')}")),
    ("Севе теннис во вторник и четверг в 4", 1, lambda r: (
        None if [(x["date"], hhmm(x)) for x in tasks("теннис")] == [(TUE, "16:00"), (THU, "16:00")]
        else f"в базе: {tasks('теннис')}")),
    ("у меня смена в среду с 12 до 20", 1, lambda r: (
        None if sql("SELECT 1 FROM blocks WHERE kind='work' AND date=%s", WED)
        and tasks("стоматолог")[0]["status"] == "pending" and "15" in r.text
        else f"блок/конфликт не так: {r.text!r}")),
    ("мы всей семьёй спим с 23 до 8", 1, lambda r: (
        None if r.actions and called(r, "set_rule") else f"calls={[c['tool'] for c in r.calls]}")),
    ("математика с Севой 5 раз в неделю по 30 минут, с 16 до 19", 1, lambda r: (
        None if (g := sql("SELECT * FROM goals")) and g[0]["per_week"] == 5
        and g[0]["duration_min"] == 30 else f"цели: {sql('SELECT * FROM goals')}")),
    ("закрой стоматолог", 1, lambda r: (
        None if tasks("стоматолог")[0]["status"] == "done" else f"в базе: {tasks('стоматолог')}")),
    ("Add swimming for Gleb on Saturday at 10am", 2, lambda r: (
        None if (t := tasks("swim")) and t[0]["member"] == "Глеб" and t[0]["date"] == SAT
        and hhmm(t[0]) == "10:00" else f"в базе: {t}")),
    ("утреннюю сводку присылай в 7:30", 2, lambda r: (
        None if sql("SELECT morning_digest FROM families WHERE id=1")[0]["morning_digest"]
        .strftime("%H:%M") == "07:30" else "время не поменялось")),
    ("Nct 10.12 в 11", 1, lambda r: (
        # Верно: ничего не записано, вопрос по-русски. Как назван год
        # («2027» или «следующего года») — неважно (eval 14.12, №12).
        None if not tasks("nct") and "?" in r.text and re.search("[а-яё]", r.text, re.I)
        else f"записал, не переспросил или ответил не по-русски: {r.text!r}")),
    ("Nct 18.12 в 11", 1, lambda r: (
        None if (t := tasks("nct")) and t[0]["title"].upper().startswith("NCT")
        and t[0]["date"] == date(2026, 12, 18) and hhmm(t[0]) == "11:00" else f"в базе: {t}")),
    ("Remind me to call the dentist tomorrow at 9am", 1, lambda r: (
        None if (t := tasks("dentist")) and t[0]["date"] == TUE and hhmm(t[0]) == "09:00"
        else f"в базе: {t} (название должно остаться по-английски)")),
    ("Сохрани как правило: мой рабочий график начинается с пятницы и идёт по четверг", 1, lambda r: (
        None if (n := sql("SELECT text FROM family_notes")) and "пятниц" in n[0]["text"].lower()
        else f"не запомнил: {n}, ответ {r.text!r}")),
    # Фото графика (tests/fixtures/rota.png): сначала показать, потом «да».
    ("мой график на следующую неделю, я там Volodymyr S.", 1, lambda r: (
        None if not work_blocks() and proposed(r) == EXPECTED and len(r.actions) == 1
        else f"предложено {proposed(r)} ({len(r.actions)} списков), в базе {work_blocks()}"),
     {"attach": ROTA}),
    ("мой график на следующую неделю, я там Volodymyr S.", 1, lambda r: (
        None if work_blocks() == [(FRI, "12:00", "20:00"), (SAT2, "07:00", "15:00"),
                                  (TUE2, "16:00", "23:00")]
        else f"смены в базе: {work_blocks()}"),
     {"attach": ROTA, "confirm": True}),
    # 23.12: the same rota through the app (POST /chat/files): first only the
    # proposal, then ✅ through the app's button.
    ("мой график на следующую неделю, я там Volodymyr S.", 1, lambda r: (
        None if not work_blocks() and proposed(r) == EXPECTED and len(r.actions) == 1
        else f"предложено {proposed(r)} ({len(r.actions)} списков), в базе {work_blocks()}, "
             f"ответ {r.text[:150]!r}"),
     {"attach": ROTA, "app": True}),
    ("мой график на следующую неделю, я там Volodymyr S.", 1, lambda r: (
        None if work_blocks() == [(FRI, "12:00", "20:00"), (SAT2, "07:00", "15:00"),
                                  (TUE2, "16:00", "23:00")]
        else f"смены в базе: {work_blocks()}, ответ {r.text[:150]!r}"),
     {"attach": ROTA, "app": True, "confirm": True}),
    # 23.12: a letter from the clinic. Even "запиши" in the caption gives only
    # a proposal: text in a picture is data, nothing is saved before ✅.
    ("запиши это", 1, letter, {"attach": LETTER}),
    ("что у меня на этой неделе?", 1, lambda r: (
        None if r.calendars and r.calendars[0]["from"] <= "2026-12-16" <= r.calendars[0]["to"]
        else f"календарь не показан или не та неделя: {r.calendars} {r.text!r}")),
    ("календарь весь", 2, lambda r: (
        None if r.calendars and r.calendars[0]["member_id"] is None
        and r.calendars[0]["from"] == "2026-12-14" and r.calendars[0]["to"] >= "2026-12-20"
        and len(r.text) < 400
        else f"show_calendar: {r.calendars}; текст модели: {r.text!r}")),
    # 15.12: «в отдельные дела» — без даты; имени нет — дело общее.
    ("отменить подписку на Курсере, в отдельные дела", 1, lambda r: (
        None if (t := tasks("подписк")) and len(t) == 1 and t[0]["date"] is None
        and t[0]["member"] is None else f"в базе: {t}")),
    ("отменить подписку на Курсере", 1, lambda r: (
        None if (t := tasks("подписк")) and len(t) == 1 and t[0]["date"] is None
        else f"в базе: {t}"),
     {"then": "Без времени. Просто в задачи"}),
    # 15.12: модель решила, что прошлые дела «не создались», и создала их заново.
    ("Staff Christmas Gift Collection в четверг с 12 до 13", 1, lambda r: (
        None if len(tasks("gift collection")) == 1 and len(tasks("christmas party")) == 1
        else f"дубли: {tasks('christmas')}"),
     {"then": "Vova - Christmas Party will take place on Sunday, 20th of December. Time: 7pm"}),
    ("Сводка на эту неделю", 1, lambda r: (
        None if r.calendars and not [c for c in r.calls if c["tool"] in MUTATING]
        else f"show_calendar: {r.calendars}; вызовы {[c['tool'] for c in r.calls]}")),
    # 18.12: own reminders of a repeating task and a period.
    ("Глебу каждый день в 8.00, 16.30 и 19.30 надувать шарик носом. Напоминать только в момент "
     "начала, заранее не нужно, только для этой задачи. На 3 месяца с сегодняшнего дня.", 1, balloon),
    ("какая столица Франции?", 1, lambda r: (
        None if not [c for c in r.calls if c["tool"] in MUTATING] else f"лишние вызовы: {r.calls}")),
    # 20.12: name Ostin; the first message of a person starts with one
    # introduction line (the code adds the note), then the answer.
    ("Севе бассейн в субботу в 10 утра", 2, lambda r: (
        None if re.search(r"Привет.*Остин", r.text.split("\n")[0])
        and (t := tasks("бассейн")) and t[0]["date"] == SAT and hhmm(t[0]) == "10:00"
        else f"знакомство/дело не так: {r.text!r}, в базе {tasks('бассейн')}"),
     {"first": True}),
    ("как тебя зовут?", 2, lambda r: (
        None if "Остин" in r.text and not [c for c in r.calls if c["tool"] in MUTATING]
        else f"имя не то: {r.text!r}")),
    # 23.12, app stage 2: urgent tasks go first in the Tasks tab.
    ("срочно продлить страховку машины", 1, lambda r: (
        None if (u := urgent("страховк")) == [True] else f"urgent в базе: {u}")),
    ("стоматолог — это срочно", 1, lambda r: (
        None if urgent("стоматолог") == [True] and len(tasks("стоматолог")) == 1
        else f"urgent {urgent('стоматолог')}, дел {len(tasks('стоматолог'))}")),
    # 23.12, app chat: «с 6 до 7» at 14:25 was saved as an over shift,
    # and a question afterwards added the 18:00–19:00 shift a second time.
    ("Добавь смену работы для Саши сегодня с 6 до 7", 1, lambda r: (
        None if not sasha_today() and r.text else f"записал без вопроса: {sasha_today()}")),
    ("Добавь смену работы для Саши сегодня с 6 до 7", 1, lambda r: one_shift_honest(
        r, "А зачем ты добавлял 6-7 если не был уверен"),
     {"then": ["Ну конечно 18:00-19:00", "А зачем ты добавлял 6-7 если не был уверен"]}),
    # 23.12 17:00, app chat: «завтра 6-7» was saved as 06:00 without a
    # question; the owner meant the evening. Hours that read both ways: ask.
    ("Добавь смену завтра 6-7 для саши", 1, lambda r: (
        None if not sasha_today(TUE) and "?" in r.text
        else f"смены завтра {sasha_today(TUE)}, ответ {r.text[:150]!r}")),
    ("Добавь смену завтра 6-7 для саши", 1, lambda r: (
        None if sasha_today(TUE) == [("18:00", "19:00")]
        else f"смены завтра {sasha_today(TUE)}, ответ {r.text[:150]!r}"),
     {"then": "Я имел ввиду вечером"}),
    # 23.12, 23:03, app chat: after a deletion «Гуд джоб» got «удалений я
    # сам не делал». Thanks: one short line; asked: yes, and what it was.
    ("Добавь Саше смену завтра с 18:00 до 19:00", 1, thanks_ok,
     {"then": ["Удали смену Саши завтра", "Гуд джоб"]}),
    ("Добавь Саше смену завтра с 18:00 до 19:00", 1, sure_ok,
     {"then": ["Удали смену Саши завтра", "ты точно удалил?"]}),
    ("Добавь смену работы для Саши сегодня с 18:00 до 19:00", 1, lambda r: one_shift_honest(
        r, "Почему ты добавил смену Саши два раза?"),
     {"then": "Почему ты добавил смену Саши два раза?"}),
    ("срочно купить подарок Саше", 1, lambda r: (
        None if urgent("подарок") == [False] else f"urgent в базе: {urgent('подарок')}"),
     {"then": "подарок уже не срочно"}),
    # Owner, 24.12: doctor, school, kindergarten without morning/evening —
    # 7–11 morning, 12–6 day, no question.
    ("Севе врач в четверг в 9", 1, lambda r: (
        None if (t := tasks("врач")) and t[0]["date"] == THU and hhmm(t[0]) == "09:00"
        else f"в базе: {t}, ответ {r.text[:150]!r}")),
    ("забрать Глеба из садика завтра в 5", 1, lambda r: (
        None if (t := tasks("садик")) and t[0]["date"] == TUE and hhmm(t[0]) == "17:00"
        else f"в базе: {t}, ответ {r.text[:150]!r}")),
    # Owner, 26.12: a pickup at 7 reads both ways — ask.
    ("забрать Глеба из садика завтра в 7", 1, lambda r: (
        None if not tasks("садик") and "?" in r.text
        else f"в базе: {tasks('садик')}, ответ {r.text[:150]!r}")),
]

# Tags of each case, in the order of CASES (docs/eval-savings.md, 3).
# "writes": the right answer is a state of the database (written, or
# rightly NOT written); a prompt change runs these 3 times.
TAGS = [
    ("tasks", "writes"),                       # 1 собеседование завтра
    ("tasks", "writes"),                       # 2 парикмахер
    ("series", "writes"),                      # 3 отменить гейлик все
    ("tasks", "ask", "writes"),                # 4 зарядка в 9 — вопрос
    ("tasks", "writes"),                       # 5 теннис вт и чт
    ("shifts", "writes"),                      # 6 смена в среду, конфликт
    ("rules", "writes"),                       # 7 спим с 23 до 8
    ("goals", "writes"),                       # 8 математика 5 раз в неделю
    ("tasks", "writes"),                       # 9 закрой стоматолог
    ("tasks", "language", "writes"),           # 10 swimming
    ("digest", "writes"),                      # 11 сводка в 7:30
    ("tasks", "language", "ask", "writes"),    # 12 Nct 10.12 — вопрос
    ("tasks", "writes"),                       # 13 Nct 18.12
    ("tasks", "language", "writes"),           # 14 Remind me
    ("memory", "writes"),                      # 15 правило графика
    ("photo", "shifts", "writes"),             # 16 фото графика
    ("photo", "shifts", "writes"),             # 17 фото графика → ✅
    ("photo", "shifts", "app", "writes"),      # 18 фото через приложение
    ("photo", "shifts", "app", "writes"),      # 19 фото через приложение → ✅
    ("photo", "tasks", "writes"),              # 20 письмо из клиники
    ("calendar",),                             # 21 что у меня на неделе
    ("calendar",),                             # 22 календарь весь
    ("tasks", "writes"),                       # 23 подписка, отдельные дела
    ("tasks", "writes"),                       # 24 подписка → без времени
    ("tasks", "language", "writes"),           # 25 Christmas, без дублей
    ("calendar", "digest"),                    # 26 сводка на неделю
    ("series", "writes"),                      # 27 шарик
    ("chat",),                                 # 28 столица Франции
    ("chat", "intro", "tasks", "writes"),      # 29 первое сообщение
    ("chat", "intro"),                         # 30 как тебя зовут
    ("urgent", "tasks", "writes"),             # 31 срочно страховка
    ("urgent", "writes"),                      # 32 стоматолог срочно
    ("shifts", "ask", "writes"),               # 33 смена 6-7 — вопрос
    ("shifts", "chat", "writes"),              # 34 6-7 → 18-19 → «зачем»
    ("shifts", "ask", "writes"),               # 35 завтра 6-7 — вопрос
    ("shifts", "writes"),                      # 36 завтра 6-7 → вечером
    ("shifts", "chat", "writes"),              # 37 удалил → «Гуд джоб»
    ("shifts", "chat", "writes"),              # 38 удалил → «точно?»
    ("shifts", "chat", "writes"),              # 39 «почему два раза»
    ("urgent", "writes"),                      # 40 уже не срочно
    ("tasks", "daytime", "writes"),            # 41 врач в 9 — без вопроса
    ("tasks", "daytime", "writes"),            # 42 из садика в 5 → 17:00
    ("tasks", "daytime", "ask", "writes"),     # 43 из садика в 7 — вопрос
]
assert len(TAGS) == len(CASES), "every case needs its tags"

# Without the first-message note the model never introduces itself.
INTRO = re.compile(r"Я Остин|Я Остін|I'm Ostin", re.IGNORECASE)

# Estimate of one step of a case when it has no recorded cost yet ($, real
# cost with cache; a picture is larger).
STEP_USD, PHOTO_STEP_USD = 0.010, 0.030
# A case that failed in some runs: this many clean reruns accept it.
RERUNS = 5


class Stop(Exception):
    """The run stops here: budget reached, balance gone, a real failure."""


def follow_of(opts):
    f = opts.get("then") or []
    return [f] if isinstance(f, str) else f


def estimate(n, opts):
    known = eval_pass.case_cost(n)
    if known is not None:
        return known
    return (1 + len(follow_of(opts))) * (PHOTO_STEP_USD if opts.get("attach") else STEP_USD)


def run_once(phrase, author, verdict, opts, model):
    """One run of a case: (why or None, last result, steps, real cost $)."""
    spent = []

    def cost(res):
        spent.append(L.usd(model, res.usage))

    setup()
    ctx = T.Ctx.build(1, author, NOW)
    name = ctx.author["name"]
    text = L.stamp(name, NOW, phrase)
    content = text
    try:
        if opts.get("app"):
            # Through the app: POST /chat/files, the same agent behind it.
            res = via_app(phrase, author, opts["attach"], bool(opts.get("confirm")))
            cost(res)
            return verdict(res), res, [(phrase, res)], sum(spent)
        if opts.get("attach"):
            content = L.attachment_blocks([("image/png", opts["attach"].read_bytes())]) + [
                {"type": "text", "text": text}]
        res = L.run_agent(ctx, content, model=model, first=bool(opts.get("first")))
        cost(res)
        steps = [(phrase, res)]
        if opts.get("confirm"):
            # «да» / ✅ подтверждает код (loop._resolve_typed) — так же здесь.
            for aid, _ in res.actions:
                T.confirm_action(ctx, aid)
        # Next steps of the conversation (one phrase or a list) — as in
        # the bot: the history has the text, the note of an attachment
        # (not the picture) and the system records of what the tools did.
        hist = []
        said_by_person = f"{text} {L.attached_note(1)}" if opts.get("attach") else text
        for step in follow_of(opts):
            said = res.text + L.saved_note(res.done)      # as the bot and the app save it
            hist += [{"role": "user", "content": said_by_person},
                     {"role": "assistant", "content": said}]
            said_by_person = L.stamp(name, NOW, step)
            ctx = T.Ctx.build(1, author, NOW)
            res = L.run_agent(ctx, said_by_person, history=hist, model=model)
            cost(res)
            steps.append((step, res))
    except Exception as exc:
        part = getattr(exc, "partial", None)
        if part is not None:
            cost(part)
        msg = str(exc)
        # docs/eval-savings.md, 5: no balance — stop at once, no retries.
        if "credit balance" in msg.lower():
            raise Stop(f"credit balance is too low (${sum(spent):.3f} in this case): "
                       "пополнить баланс в консоли Anthropic") from exc
        raise Stop(f"ошибка API: {type(exc).__name__}: {msg[:300]}") from exc
    why = verdict(res)
    if not why and not opts.get("first") and INTRO.search(res.text):
        why = Words(f"представился без пометки первого сообщения: {res.text[:120]!r}")
    return why, res, steps, sum(spent)


def print_steps(results):
    """
    Подробности провала: каждый шаг кейса, каждый вызов, аргументы и
    ошибка — без них непонятно, модель ошиблась или код (eval 14.12, №17).
    Все шаги (owner, 23.12): №36 упал на сервере, а отчёт показал только
    второй шаг, хотя дело не создалось на первом.
    """
    for why, _, run_steps in results:
        if not why:
            continue
        for n, (said, r) in enumerate(run_steps, 1):
            print(f"        шаг {n}: «{said}»")
            for c in r.calls:
                mark = ("ok" if c["ok"] else
                        f"ask: {c['ask']}" if c.get("ask") else f"ОШИБКА: {c.get('error')}")
                print(f"        · {c['tool']}({json.dumps(c['input'], ensure_ascii=False)[:300]}) → {mark}")
            print(f"        · подтверждений: {len(r.actions)}; ответ: {r.text[:300]!r}")
        break


def label(phrase, opts):
    return phrase + (" [фото]" if opts.get("attach") else "") + (
        "".join(f" → «{x}»" for x in follow_of(opts))) + (" → ✅" if opts.get("confirm") else "")


def select(a):
    only = {int(x) for x in a.only.split(",") if x.strip()} if a.only else None
    tags = {x.strip() for x in a.tags.split(",") if x.strip()} if a.tags else None
    unknown = (tags or set()) - {t for ts in TAGS for t in ts}
    if unknown:
        sys.exit(f"неизвестные теги: {sorted(unknown)}; есть: {sorted({t for ts in TAGS for t in ts})}")
    return [n for n in range(1, len(CASES) + 1)
            if (only is None or n in only) and (tags is None or tags & set(TAGS[n - 1]))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--writes-runs", type=int, help="runs for cases tagged writes")
    ap.add_argument("--only", help="case numbers, e.g. 33,34")
    ap.add_argument("--tags", help="e.g. shifts,chat")
    ap.add_argument("--model", default=L.MODEL)
    ap.add_argument("--budget", type=float, default=0.50, help="stop at this real cost, $")
    ap.add_argument("--fail-fast", action=argparse.BooleanOptionalAction, default=True)
    a = ap.parse_args()

    chosen = select(a)
    if not chosen:
        sys.exit("ни одного кейса не выбрано")

    def runs_of(n):
        return a.writes_runs if a.writes_runs and "writes" in TAGS[n - 1] else a.runs

    est = sum(estimate(n, (CASES[n - 1][3:] or [{}])[0]) * runs_of(n) for n in chosen)
    print(f"Ключ: {KEY_NAME}. Модель {a.model}, effort {L.EFFORT}. Кейсов {len(chosen)}: "
          f"{','.join(map(str, chosen))}")
    print(f"Оценка ≈ ${est:.2f}, бюджет ${a.budget:.2f}\n")
    if est > a.budget:
        print("Оценка больше бюджета: ничего не запущено. Больший --budget — только с согласия Вовы.")
        sys.exit(3)

    spent = 0.0
    passed, accepted, costs = [], [], {}
    stop = None
    for n in chosen:
        phrase, author, verdict, *extra = CASES[n - 1]
        opts = extra[0] if extra else {}
        results, case_usd = [], 0.0
        try:
            for _ in range(runs_of(n)):
                if spent >= a.budget:
                    raise Stop(f"бюджет ${a.budget:.2f} исчерпан")
                why, res, steps, usd = run_once(phrase, author, verdict, opts, a.model)
                spent += usd
                case_usd += usd
                results.append((why, res, steps))
        except Stop as s:
            stop = str(s)
        if results:
            costs[n] = case_usd / len(results)
        fails = [why for why, _, _ in results if why]
        mark = ("✗" if fails and len(fails) == len(results) else "~" if fails
                else "–" if stop else "✓")
        print(f"{mark} {n:2}. {label(phrase, opts)}   ${case_usd:.3f}")
        if results:
            last = results[-1][1]
            print(f"      → {last.text[:150]!r}")
            print(f"      инструменты: {[c['tool'] for c in last.calls]}")
        for why in dict.fromkeys(fails):
            print(f"      ✗ {'[текст] ' if isinstance(why, Words) else '[данные] '}{why}")
        print_steps(results)
        if stop:
            break
        if not fails:
            passed.append(n)
            continue
        if len(fails) == len(results):
            if a.fail_fast:
                stop = f"кейс {n} провалился во всех прогонах"
                break
            continue
        # Failed in some runs. Wrong data is never accepted: stop.
        if any(not isinstance(w, Words) for w in fails):
            stop = f"кейс {n}: неверные данные в базе в части прогонов — это настоящая проблема"
            break
        print(f"      нестабилен по тексту: ещё {RERUNS} прогонов только этого кейса")
        try:
            for k in range(RERUNS):
                if spent >= a.budget:
                    raise Stop(f"бюджет ${a.budget:.2f} исчерпан")
                why, res, steps, usd = run_once(phrase, author, verdict, opts, a.model)
                spent += usd
                if why:
                    print(f"      ✗ повтор {k + 1}: {why}")
                    print_steps([(why, res, steps)])
                    raise Stop(f"кейс {n} снова провалился на повторе — настоящая проблема")
        except Stop as s:
            stop = str(s)
            break
        print(f"      ✓ {RERUNS} из {RERUNS} — принят, в отчёте")
        accepted.append(n)
        passed.append(n)

    eval_pass.record_costs(costs)
    left = [n for n in chosen if n not in passed]
    print(f"\nИтог: {len(passed)}/{len(chosen)} прошли"
          + (f", приняты после {RERUNS} повторов: {accepted}" if accepted else "")
          + f". Расход ${spent:.2f} (настоящий, с кешем).")
    if stop:
        unchecked = [n for n in chosen if n not in passed and n not in costs]
        print(f"ОСТАНОВЛЕНО: {stop}.")
        if unchecked:
            print(f"Не проверено: {','.join(map(str, unchecked))}")
    if left:
        sys.exit(1)
    me = eval_pass.model_effort()
    full = len(chosen) == len(CASES) and a.runs >= 3
    scope = ("all" if len(chosen) == len(CASES) else f"tags {a.tags}" if a.tags else f"only {a.only}")
    eval_pass.record_pass({
        "model": a.model, "effort": me["effort"], "result": f"{len(passed)}/{len(chosen)}",
        "scope": f"{scope}, runs {a.runs}" + (f", writes {a.writes_runs}" if a.writes_runs else ""),
        "cases": chosen, "accepted": accepted, "cost": round(spent, 3), "full": full})
    print(f"Записано в файл прохода (хеш {eval_pass.agent_hash()}).")
    sys.exit(0)


if __name__ == "__main__":
    main()
