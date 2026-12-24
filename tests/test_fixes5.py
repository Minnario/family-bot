#!/usr/bin/env python3
"""
docs/app-fixes-5.md: Ostin denied his own deletion (app chat 23.12, 23:03).

1. Notes of deletions and closings say what it was (person, day, time).
2. A reply retelling a recorded change gets no nudge; a new false claim
   still does (tests/test_block_guard keeps those cases).
3. Thanks or praise: every tool refuses, one short line.
+  ✅ / ✖ and a typed «да» leave a record of WHAT was confirmed.

Fake model, no network.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_fixes5.py
"""

import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

fresh_db()

from agent import loop as L  # noqa: E402
from agent import store  # noqa: E402
from agent import tools as T  # noqa: E402
from db import connect  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(f"  {'✓' if ok else '✗'} {name}" + ("" if ok else f": {detail}"))
    if not ok:
        failures.append(name)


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


NOW = datetime(2026, 12, 23, 23, 2)
ctx = T.Ctx.build(1, 1, NOW)

print("\n1. Пометки удаления и выполнения — что именно")
b = T.set_block(ctx, member="Вова", kind="work", date="2026-12-24", start="07:00", end="13:00")
out = T.delete_block(ctx, b["block"]["id"])
note = L.done_note("delete_block", out)
check("удаление смены: кто, день, время", "Вова" in note and "2026-12-24" in note
      and "07:00–13:00" in note and note.startswith("deleted"), note)
t = T.create_task(ctx, "стоматолог", member="Вова", date="2026-12-24", hour=15)
note = L.done_note("complete_task", T.complete_task(ctx, t["task"]["id"]))
check("выполнено: название, день, время", "«стоматолог»" in note and "2026-12-24 15:00" in note, note)
t2 = T.create_task(ctx, "купить хлеб", member="Вова", date="2026-12-24")
note = L.done_note("cancel_tasks", T.cancel_tasks(ctx, [t2["task"]["id"]]))
check("отменено: название и день", "«купить хлеб» 2026-12-24" in note, note)
check("запись системы говорит, что её писала не модель",
      L.saved_note(["x"]).strip().startswith("[system record, not written by you"), L.saved_note(["x"]))

print("\n2. Пересказ записанного — без напоминания")


def turn(user, *script):
    fm = FakeModel(*script)
    res = L.run_agent(T.Ctx.build(1, 1, NOW), L.stamp("Вова", NOW, user), client=fm)
    nudged = any(L.NUDGE_CLAIM in str(m["content"]) for r in fm.requests for m in r["messages"])
    return res, nudged, fm


res, nudged, _ = turn("ты точно удалил?", say("Да, удалил три смены Вовы: 24 и 25.12."))
check("«ты точно удалил?» → «да, удалил…» без напоминания", not nudged
      and res.text.startswith("Да, удалил"), res.text)
res, nudged, _ = turn("Удали смену Саши завтра", say("Смена Саши удалена."))
check("просьба удалить и «удалена» без инструмента → напоминание", nudged, res.text)
res, nudged, _ = turn("Nct 18.12 в 11", say("Добавил NCT."))
check("новое ложное «добавил» на просьбу с датой → напоминание", nudged, res.text)
# Requests without a command verb are checked too (24.12): the check is on
# for everything except thanks and a question about the past.
for t, reply in [("купить молоко", "Добавил: купить молоко."),
                 ("Севе бассейн", "Записал Севе бассейн."),
                 ("нужно к врачу", "Добавил: к врачу.")]:
    res, nudged, _ = turn(t, say(reply))
    check(f"«{t}» и ложное «{reply}» → напоминание", nudged, res.text)
res, nudged, _ = turn("ты уже добавил молоко?", say("Да, молоко добавлено."))
check("«ты уже добавил молоко?» → без напоминания", not nudged, res.text)
res, nudged, _ = turn("А зачем ты добавлял 6-7 если не был уверен",
                      say("Смена Саши 18:00–19:00 была добавлена после вашего ответа."))
check("«зачем ты добавлял» без «?» → без напоминания", not nudged, res.text)
check("NUDGE_CLAIM: пересказ записей истории оставить как есть",
      "retells changes those records show" in L.NUDGE_CLAIM
      and "in this answer" in L.NUDGE_CLAIM)
res, nudged, _ = turn("спасибо!", say("Рад помочь, всё добавлено."))
check("«спасибо!» → без напоминания", not nudged, res.text)
for t in ["ты точно удалил?", "уже перенёс?", "did you delete it?", "ты отменила стоматолога?",
          # Without "?" (agent_eval 24.12, №34).
          "А зачем ты добавлял 6-7 если не был уверен", "почему два раза", "ты же удалил",
          "why did you add it twice"]:
    check(f"«{t}» — вопрос о прошлом, проверки нет", L.skips_claim_check(t.lower()))
for t in ["купить молоко", "севе бассейн", "нужно к врачу", "удалил? и добавь хлеб",
          "можешь добавить молоко?", "а завтра?", "ок",
          "сева поменял смену на завтра 8-16", "к врачу, почему-то болит спина",
          "почему-то болит спина, запиши к врачу", "зачем-то перенесли кружок на пятницу",
          "почему не добавил? добавь хлеб"]:
    check(f"«{t}» — проверка включена", not L.skips_claim_check(t))

print("\n2б. Слова о системе в ответе — один раз переписать")


def rewrites(fm):
    return sum(L.NUDGE_SYSTEM_TALK in str(m["content"]) for m in fm.requests[-1]["messages"])


bad = ("Я ничего не добавлял на 06:00–07:00.\n\nОшибка в моём ответе: «Добавил смену» я написал "
       "до того, как инструмент подтвердил результат.")
res, nudged, fm = turn("А зачем ты добавлял 6-7 если не был уверен", say(bad),
                       say("На 06:00–07:00 ничего не добавлено: я спросил время, вы выбрали 18:00–19:00."))
check("«инструмент» в ответе (№34) → переписано", rewrites(fm) == 1
      and res.text.startswith("На 06:00") and not nudged, res.text)
res, _, fm = turn("Удали смену Саши завтра", say("Прошу прощения, вызов не прошёл."),
                  say("Извините, вызов не прошёл."))
check("просьба переписать — одна за ход", rewrites(fm) == 1
      and res.text == "Извините, вызов не прошёл.", res.text)
res, _, fm = turn("что за вызов сантехника?", say("Вызов сантехника — в четверг в 10:00."))
check("слово есть в словах человека → без переписывания", rewrites(fm) == 0, res.text)
made = T.create_task(ctx, "вызов мастера", member="Вова", date="2026-12-26")
check("дело «вызов мастера» записано", made.get("ok") and store.title_mentions(1, "вызов"), str(made))
res, _, fm = turn("что в субботу?", say("В субботу: вызов мастера в 10:00."))
check("слово из названия дела → без переписывания", rewrites(fm) == 0, res.text)
res, _, fm = turn("что в субботу?", say("В субботу: вызов мастера в 10:00. Инструмент сработал."))
check("другое слово о системе рядом → переписать", rewrites(fm) == 1, res.text)
res, nudged, fm = turn("Удали смену Саши завтра", say("Извини, смены Саши завтра нет."),
                       say("Смена Саши удалена."), say("Смены Саши завтра нет."))
check("после переписывания проверка «удалена» всё ещё работает", rewrites(fm) == 1 and nudged
      and res.text == "Смены Саши завтра нет.", res.text)
res, _, fm = turn("Гуд джоб", say("Рад помочь!"))
check("обычный ответ → без переписывания", rewrites(fm) == 0 and res.text == "Рад помочь!", res.text)

print("\n3. Спасибо / Гуд джоб — коротко, без инструментов")
res, nudged, fm = turn("Гуд джоб", call("list_calendar", date_from="2026-12-24", date_to="2026-12-25"),
                       say("Рад помочь!"))
check("инструменты отказывают", res.calls and not res.calls[0]["ok"]
      and "thanks" in str(res.calls[0]["error"]), str(res.calls))
check("ответ — одна строка", res.text == "Рад помочь!" and not nudged, res.text)
res, _, _ = turn("Спасибо! А добавь хлеб", call("create_task", title="хлеб"), say("Добавил хлеб."))
check("«спасибо» с просьбой — инструменты работают", res.calls and res.calls[0]["ok"], str(res.calls))
for t in ["спасибо", "Гуд джоб!", "👍", "thanks", "отлично"]:
    check(f"«{t}» — благодарность", L.is_small_talk(t))
for t in ["ок", "да", "спасибо, а завтра?", "отлично, перенеси на пятницу"]:
    check(f"«{t}» — не только благодарность", not L.is_small_talk(t))

print("\n+ Запись подтверждения: что именно")
CHAT = 900
store.link_chat(CHAT, 1, is_main=True)
with connect() as c:
    c.execute("UPDATE members SET telegram_user_id = 555 WHERE id = 1")
p = T.propose_shifts(T.Ctx.build(1, 1, NOW), member="Вова",
                     shifts=[{"date": "2026-12-24", "start": "07:00", "end": "13:00"}])
note, ok = L.on_confirm(CHAT, 555, p["action_id"], True, "✅")
with connect() as c:
    hist = c.execute("SELECT content FROM agent_messages WHERE role = 'assistant' "
                     "ORDER BY id DESC LIMIT 1").fetchone()["content"]
check("кнопка ✅: в истории, что подтверждено", ok and "confirmed and saved" in hist
      and "Thu 24.12 07:00–13:00" in hist and L.RECORD in hist, hist)
p = T.propose_shifts(T.Ctx.build(1, 1, NOW), member="Вова",
                     shifts=[{"date": "2026-12-25", "start": "11:00", "end": "15:00"}])
with connect() as c:
    pend = c.execute("SELECT * FROM pending_actions WHERE id = %s", (p["action_id"],)).fetchall()
rec = L.typed_record(T.Ctx.build(1, 1, NOW), pend, False)
check("«нет» текстом: запись «отклонено» с текстом предложения",
      "declined, nothing saved" in rec and "Fri 25.12 11:00–15:00" in rec, rec)

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
