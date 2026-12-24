#!/usr/bin/env python3
"""
Fixes after the app chat case of 23.12 (docs/app-fixes-1.md, points 1–3):

1. set_block never writes the same block twice.
2. set_block for today with a time already over, when the same hours +12
   are ahead, asks (18:00–19:00 / 06:00–07:00) unless morning or the 24h
   time was said.
3. A reply that claims a change with no changing tool gets one nudge.

Fake model, no network.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_block_guard.py
"""

import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

fresh_db()

from agent import loop as L  # noqa: E402
from agent import tools as T  # noqa: E402
from db import connect  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(f"  {'✓' if ok else '✗'} {name}" + ("" if ok else f": {detail}"))
    if not ok:
        failures.append(name)


def blocks(kind="work"):
    with connect() as c:
        return c.execute("SELECT * FROM blocks WHERE kind = %s ORDER BY id", (kind,)).fetchall()


def wipe():
    with connect() as c:
        c.execute("DELETE FROM blocks")


NOW = datetime(2026, 12, 23, 14, 25)        # the real case: Wed 14:25


def ctx(said):
    c = T.Ctx.build(1, 1, NOW)
    c.said = said
    return c


print("\nset_block: без дублей")
a = T.set_block(ctx("смена Саши сегодня 18:00-19:00"), member="Саша", kind="work",
                day="today", start="18:00", end="19:00")
b = T.set_block(ctx("смена Саши сегодня 18:00-19:00"), member="Саша", kind="work",
                day="today", start="18:00", end="19:00")
check("та же смена второй раз не записана", len(blocks()) == 1, str(blocks()))
check("вернулся прежний блок с пометкой", b.get("existing") and b["block"]["id"] == a["block"]["id"]
      and "already exists" in b.get("note", ""), str(b))
c2 = T.set_block(ctx("смена Саши сегодня 18:00-20:00"), member="Саша", kind="work",
                 day="today", start="18:00", end="20:00")
check("другое время — новый блок", len(blocks()) == 2 and not c2.get("existing"))
T.set_block(ctx("школа Севы пн-пт 9-15"), member="Сева", kind="school",
            weekdays=[0, 1, 2, 3, 4], start="09:00", end="15:00")
again = T.set_block(ctx("школа Севы пн-пт 9-15"), member="Сева", kind="school",
                    weekdays=[4, 3, 2, 1, 0], start="09:00", end="15:00")
check("блок по дням недели — тоже без дубля", len(blocks("school")) == 1 and again.get("existing"),
      str(blocks("school")))

print("\nset_block: прошедшее время сегодня")
wipe()
said = "Добавь смену работы для Саши сегодня с 6 до 7"
out = T.set_block(ctx(said), member="Саша", kind="work", day="today", start="06:00", end="07:00")
check("«с 6 до 7» в 14:25 → вопрос с двумя вариантами",
      out.get("ask") and out.get("options") == ["18:00–19:00", "06:00–07:00"] and not blocks(),
      str(out))
for name, text in [("сказано «утром»", "смена Саши сегодня утром с 6 до 7"),
                   ("сказано по 24 часа", "смена Саши сегодня с 06:00 до 07:00"),
                   ("выбран вариант кнопкой", f"{said}\n06:00–07:00")]:
    wipe()
    out = T.set_block(ctx(text), member="Саша", kind="work", day="today", start="06:00", end="07:00")
    check(f"{name} → записано как сказано", out.get("ok") and len(blocks()) == 1, str(out))
wipe()
out = T.set_block(ctx(f"{said}\n18:00–19:00"), member="Саша", kind="work", day="today",
                  start="18:00", end="19:00")
check("вариант 18:00–19:00 → записано", out.get("ok") and len(blocks()) == 1, str(out))
wipe()
out = T.set_block(ctx("добавь смену завтра 6-7 для саши"), member="Саша", kind="work",
                  day="tomorrow", start="06:00", end="07:00")
check("завтра «6-7» → тоже вопрос: утро или вечер (owner, 23.12)",
      out.get("ask") and out.get("options") == ["06:00–07:00", "18:00–19:00"] and not blocks(),
      str(out))
out = T.set_block(ctx("добавь смену завтра 6-7 для саши\nя имел ввиду вечером"), member="Саша",
                  kind="work", day="tomorrow", start="18:00", end="19:00")
check("«вечером» → 18:00–19:00 записано", out.get("ok") and len(blocks()) == 1, str(out))
wipe()
# agent_eval 24.12, №33: the model passed 18:00 for «с 6 до 7» itself.
out = T.set_block(ctx(said), member="Саша", kind="work", day="today", start="18:00", end="19:00")
check("модель сама передала 18:00 на «с 6 до 7» → тот же вопрос",
      out.get("ask") and out.get("options") == ["18:00–19:00", "06:00–07:00"] and not blocks(),
      str(out))
out = T.set_block(ctx("добавь смену завтра 6-7 для саши"), member="Саша", kind="work",
                  day="tomorrow", start="18:00", end="19:00")
check("завтра «6-7», модель передала 18:00 → вопрос, утро первым",
      out.get("ask") and out.get("options") == ["06:00–07:00", "18:00–19:00"] and not blocks(),
      str(out))
for text in ["смена Саши завтра с 18 до 19", "смена Саши завтра с 6 до 7 вечера",
             "смена Саши завтра 6pm-7pm", "смена Саши завтра с 18:00 до 19:00",
             "смена Саши завтра с 6 до 7 днём", "смена Саши завтра 6-7 днем"]:
    wipe()
    out = T.set_block(ctx(text), member="Саша", kind="work", day="tomorrow",
                      start="18:00", end="19:00")
    check(f"«{text}» → 18:00–19:00 без вопроса", out.get("ok") and len(blocks()) == 1, str(out))
# The afternoon said as a whole word: no question (owner, 24.12).
for text in ["смена Саши завтра с 2 до 5 дня", "смена Саши сегодня с 2 до 5 дня",
             "смена Саши завтра после обеда с 2 до 5", "смена Саши завтра вдень 2-5",
             "Sasha shift tomorrow 2 to 5 in the afternoon"]:
    wipe()
    out = T.set_block(ctx(text), member="Саша", kind="work", day="tomorrow",
                      start="14:00", end="17:00")
    check(f"«{text}» → 14:00–17:00 без вопроса", out.get("ok") and len(blocks()) == 1, str(out))
wipe()
out = T.set_block(ctx("смена Саши сегодня с 2 до 5"), member="Саша", kind="work",
                  day="tomorrow", start="14:00", end="17:00")
check("«сегодня с 2 до 5»: «дня» внутри «сегодня» не считается → вопрос",
      out.get("ask") and not blocks(), str(out))
wipe()
out = T.set_block(ctx("смена завтра с 9 до 18"), member="Саша", kind="work", day="tomorrow",
                  start="09:00", end="18:00")
check("«с 9 до 18» понятно — без вопроса", out.get("ok"), str(out))
wipe()
out = T.set_block(ctx("сон с 23 до 7"), member="Саша", kind="sleep", weekdays=[0, 1, 2, 3, 4, 5, 6],
                  start="23:00", end="07:00")
check("ночь «с 23 до 7» — без вопроса", out.get("ok"), str(out))
wipe()
out = T.set_block(ctx("смена сегодня с 13 до 14"), member="Саша", kind="work", day="today",
                  start="13:00", end="14:00")
check("прошло, но +12 уже не в этих сутках — без вопроса", out.get("ok"), str(out))
wipe()
c = T.Ctx.build(1, 1, datetime(2026, 12, 23, 6, 30))
c.said = "смена сегодня с 6 до 7"
out = T.set_block(c, member="Саша", kind="work", day="today", start="06:00", end="07:00")
check("ещё идёт (06:30), но «с 6 до 7» двояко — вопрос, утро первым",
      out.get("ask") and out.get("options") == ["06:00–07:00", "18:00–19:00"], str(out))

print("\ncreate_task: семейное дело получает человека, а не двойника")
c = T.Ctx.build(1, 1, datetime(2026, 12, 14, 15, 37))
c.said = L._recent_user_text("Staff Christmas Gift Collection в четверг с 12 до 13", [])
first = T.create_task(c, "Staff Christmas Gift Collection", member="Вова", weekday=3,
                      hour=12, end_hour=13)
check("не названный человек — семейное дело", first["task"]["member"] == "Family", str(first))
c = T.Ctx.build(1, 1, datetime(2026, 12, 14, 15, 37))
c.said = L._recent_user_text("Vova - Christmas Party will take place on Sunday", [])
again = T.create_task(c, "Staff Christmas Gift Collection", member="Вова", weekday=3,
                      hour=12, end_hour=13)
with connect() as cn:
    rows = cn.execute("SELECT member_id FROM tasks WHERE title = 'Staff Christmas Gift Collection' "
                      "AND status = 'pending'").fetchall()
check("второго дела нет, у первого теперь Вова", again.get("existing") and len(rows) == 1
      and rows[0]["member_id"] == 1 and again["task"]["member"] == "Вова", f"{again} {rows}")

print("\nНапоминание: «добавил», а инструмента не было")


def usage():
    return NS(input_tokens=10, output_tokens=5, cache_read_input_tokens=0,
              cache_creation_input_tokens=0)


def say(text):
    return NS(content=[NS(type="text", text=text)], stop_reason="end_turn", usage=usage())


def call(name, **args):
    return NS(content=[NS(type="tool_use", id=f"tu_{name}", name=name, input=args)],
              stop_reason="tool_use", usage=usage())


class FakeModel:
    def __init__(self, *script):
        self.script, self.requests, self.messages = list(script), [], self

    def create(self, **kw):
        self.requests.append(kw)
        return self.script.pop(0) if self.script else say("ok")


def turn(*script):
    fm = FakeModel(*script)
    # Not «а зачем ты добавлял 6-7?»: since 24.12 that is a question about
    # the past and has no claim check (test_fixes5); a plain message has.
    res = L.run_agent(T.Ctx.build(1, 1, NOW), L.stamp("Вова", NOW, "смена саши 6-7"),
                      client=fm)
    # The loop marks the last message for the prompt cache, so the content
    # may be a list of blocks: look for the text inside.
    nudged = any(m["role"] == "user" and L.NUDGE_CLAIM in str(m["content"])
                 for r in fm.requests for m in r["messages"])
    return res, nudged


res, nudged = turn(say("Теперь смена Саши добавлена: сегодня, 18:00–19:00."),
                   say("Смена Саши уже есть: сегодня 18:00–19:00."))
check("«добавлена» без инструмента → одно напоминание", nudged
      and res.text == "Смена Саши уже есть: сегодня 18:00–19:00.", res.text)
for text in ["Смена 06:00–07:00 не добавлялась, я ошибся со временем.",
             # Not «…и не удалял»: a denial word, rewritten since 24.12 (test_fixes5).
             "Я ничего не добавлял.", "Nothing was added.",
             "Смена Саши уже добавлена: 18:00–19:00.", "У Саши сегодня смена 18:00–19:00.",
             "Раньше я написал, что добавил смену, хотя тогда ничего не менял.",
             "Earlier I said I added it twice; there is one shift."]:
    res, nudged = turn(say(text))
    check(f"без напоминания: «{text}»", not nudged and res.text == text, res.text)
res, nudged = turn(call("set_block", member="Саша", kind="work", day="tomorrow",
                        start="18:00", end="19:00"), say("Добавил смену Саши на завтра."))
check("инструмент сработал — без напоминания", not nudged, res.text)
res, nudged = turn(say("Добавил."), say("Добавил ещё раз."))
check("напоминание одно за ход", res.text == "Добавил ещё раз.", res.text)

print("\nЗнакомство в первом ответе — в коде")
res = L.run_agent(T.Ctx.build(1, 2, NOW), L.stamp("Саша", NOW, "Севе бассейн в субботу в 10 утра"),
                  client=FakeModel(say("В субботу в 10, верно?")), first=True)
check("модель забыла представиться — код добавил строку",
      res.text == "Привет! Я Остин, ваш семейный AI-помощник.\nВ субботу в 10, верно?", res.text)
res = L.run_agent(T.Ctx.build(1, 2, NOW), L.stamp("Саша", NOW, "Sevа pool on Saturday"),
                  client=FakeModel(say("Hi! I'm Ostin, your family AI assistant.\nAdded.")), first=True)
check("представилась сама — второй строки нет", res.text.count("Ostin") == 1, res.text)
res = L.run_agent(T.Ctx.build(1, 2, NOW), L.stamp("Саша", NOW, "ещё бассейн"),
                  client=FakeModel(say("В субботу?")))
check("не первое сообщение — без знакомства", res.text == "В субботу?", res.text)

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
