#!/usr/bin/env python3
"""
Цикл агента с поддельной моделью: без сети и без затрат.

Модель здесь — сценарий: «на первый запрос вызови такой-то инструмент,
на второй ответь текстом». Проверяется механика вокруг неё: кто пишет,
выполнение инструментов, кнопки подтверждения, история, кеш, учёт
токенов, недоступность API, лимит шагов, сводки по времени семьи.

Насколько хорошо НАСТОЯЩАЯ модель выбирает инструменты, проверяет
tests/agent_eval.py — он ходит в API и стоит денег.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_agent_loop.py
"""

import asyncio
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

fresh_db()

import anthropic  # noqa: E402
try:                     # SDK 2.x ходит в сеть через httpx2, старые — через httpx
    import httpx2 as httpx  # noqa: E402
except ImportError:
    import httpx  # noqa: E402

from agent import loop as L  # noqa: E402
from agent import store, tools as T  # noqa: E402
from db import connect  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'✓' if cond else '✗'} {name}" + ("" if cond else f"\n      {detail}"))
    if not cond:
        failures.append(name)


# ------------------------------------------------------------------
# Поддельная модель
# ------------------------------------------------------------------

def usage():
    return NS(input_tokens=100, output_tokens=20,
              cache_read_input_tokens=80, cache_creation_input_tokens=0)


def say(text):
    return NS(content=[NS(type="text", text=text)], stop_reason="end_turn", usage=usage())


def call(name, **args):
    return NS(content=[NS(type="thinking", thinking="", signature="sig"),
                       NS(type="tool_use", id=f"tu_{name}", name=name, input=args)],
              stop_reason="tool_use", usage=usage())


class FakeModel:
    """Отвечает по списку. Запоминает, что ему отправили в каждый запрос."""

    def __init__(self, *script):
        self.script = list(script)
        self.requests = []
        self.messages = self

    def create(self, **kw):
        marks = [(i, j) for i, m in enumerate(kw["messages"]) if isinstance(m["content"], list)
                 for j, b in enumerate(m["content"])
                 if isinstance(b, dict) and "cache_control" in b]
        self.requests.append({**kw, "messages": list(kw["messages"]), "marks": marks})
        step = self.script.pop(0) if self.script else say("ok")
        if isinstance(step, Exception):
            raise step
        return step


class Forever(FakeModel):
    def create(self, **kw):
        super().create(**kw)
        return call("get_family")


def sql(q, *a):
    with connect() as c:
        return c.execute(q, a).fetchall()


CHAT = 777
VOVA_TG, SASHA_TG = 555, 556
store.link_chat(CHAT, 1, is_main=True)

print("\nКто пишет")
r = L.handle_agent_message("привет", 999, user_id=123)
check("чат без семьи — так и говорим", r.text == L.t("no_family", True), r)
r = L.handle_agent_message("привет", CHAT, user_id=VOVA_TG)
names = [row[0].text for row in r.markup.inline_keyboard] if r.markup else []
check("незнакомый — «Кто ты?» с именами тех, кому можно писать",
      names == ["Вова", "Саша", "Сева"], names)
check("на «Кто ты?» модель не звали (ни строки в журнале)",
      sql("SELECT count(*) AS n FROM message_log")[0]["n"] == 0)
check("выбрал Вову", "Вова" in L.on_pick_member(CHAT, VOVA_TG, 1, True))
check("второй раз Вову не выбрать", L.on_pick_member(CHAT, 999, 1, True) == L.t("taken", True))
check("уже выбранный не выберет второго", L.on_pick_member(CHAT, VOVA_TG, 2, True) == L.t("taken", True))
L.on_pick_member(CHAT, SASHA_TG, 2, True)
sql("UPDATE members SET telegram_user_id = 444 WHERE name = 'Глеб' RETURNING id")
r = L.handle_agent_message("привет", CHAT, user_id=444)
check("Глебу писать агенту нельзя", r.text == L.t("not_allowed", True), r)

print("\nСоздание дела")
m = FakeModel(call("create_task", title="врач <b>", member="Сева", date="2038-01-15", hour=15),
              say("Записал <b>врач</b> для Севы <script>alert(1)</script>"))
r = L.handle_agent_message("Севе врач 15 января в 3", CHAT, user_id=VOVA_TG, client=m)
rows = sql("SELECT title, member_id, date, time_start FROM tasks WHERE title LIKE 'врач%%'")
check("дело в базе: Сева, 15.01, 15:00", len(rows) == 1 and rows[0]["member_id"] == 3
      and str(rows[0]["time_start"]) == "15:00:00", rows)
check("ответ: <b> оставлен, <script> обезврежен",
      "<b>врач</b>" in r.text and "&lt;script&gt;" in r.text and r.html, r.text)
second = m.requests[1]["messages"]
check("блок размышлений возвращён модели без изменений",
      any(getattr(b, "type", "") == "thinking" for b in second[-2]["content"]), second[-2])
res = second[-1]["content"][0]
check("результат инструмента: tool_result без ошибки",
      res["type"] == "tool_result" and res["is_error"] is False and '"ok": true' in res["content"], res)
check("первое сообщение Вовы агенту — пометка для знакомства в system",
      L.FIRST_MESSAGE_NOTE in m.requests[0]["system"][1]["text"]
      and all(L.FIRST_MESSAGE_NOTE in q["system"][1]["text"] for q in m.requests))
check("правила и инструменты помечены для кеша",
      "cache_control" in m.requests[0]["system"][0] and "cache_control" not in m.requests[0]["system"][1])
check("метка кеша только на последнем блоке",
      all(len(q["marks"]) == 1 and q["marks"][0][0] == len(q["messages"]) - 1 for q in m.requests),
      [q["marks"] for q in m.requests])
check("лишних полей в схемах нет: additionalProperties false у всех",
      all(s["input_schema"]["additionalProperties"] is False for s in m.requests[0]["tools"]))
log = sql("SELECT model, input_tokens, output_tokens, parse_ok, parsed FROM message_log ORDER BY id DESC LIMIT 1")[0]
check("журнал: модель, токены за оба запроса, вызовы",
      log["model"] == L.MODEL and log["input_tokens"] == 200 and log["output_tokens"] == 40
      and log["parse_ok"] and log["parsed"]["calls"][0]["tool"] == "create_task", log)

print("\nИстория")
m = FakeModel(say("Да, у Севы врач 15.01 в 15:00."))
L.handle_agent_message("а что у Севы?", CHAT, user_id=SASHA_TG, client=m)
msgs = m.requests[0]["messages"]
check("в запросе прошлая пара реплик и новое сообщение",
      [x["role"] for x in msgs] == ["user", "assistant", "user"], [x["role"] for x in msgs])
first = msgs[0]["content"] if isinstance(msgs[0]["content"], str) else msgs[0]["content"][0]["text"]
last = msgs[-1]["content"][0]["text"]
check("кто и когда писал — в начале реплики", first.startswith("[Вова,") and last.startswith("[Саша,"),
      (first, last))
check("первое сообщение Саши — пометка есть, хотя в чате уже писал Вова",
      L.FIRST_MESSAGE_NOTE in m.requests[0]["system"][1]["text"])
check("о семье модель знает сразу (сегодняшняя дата в system)",
      date.today().isoformat()[:4] in m.requests[0]["system"][1]["text"]
      and "Сева" in m.requests[0]["system"][1]["text"])

print("\nПереспрос")
m = FakeModel(call("create_task", title="зарядка", day="tomorrow", hour=9),
              say("Во сколько: 09:00 или 21:00?"))
r = L.handle_agent_message("зарядка завтра в 9", CHAT, user_id=VOVA_TG, client=m)
check("варианты из инструмента — кнопками", r.options == ["09:00", "21:00"] and r.markup is None, r)
check("второе сообщение Вовы — пометки знакомства нет",
      L.FIRST_MESSAGE_NOTE not in m.requests[0]["system"][1]["text"])

print("\nПодтверждение")
tpl = T.create_series(T.Ctx.build(1, 1), "тренировка гейлик", [2], member="Глеб", hour=18)["series_id"]
before = sql("SELECT count(*) AS n FROM tasks WHERE template_id = %s", tpl)[0]["n"]
m = FakeModel(call("cancel_series", series_id=tpl), say("Удалю все тренировки Глеба. Нажми ✅."))
r = L.handle_agent_message("отмени все тренировки Глеба", CHAT, user_id=VOVA_TG, client=m)
btn = r.markup.inline_keyboard[0] if r.markup else []
check("кнопки ✅ Да / ✖ Нет под ответом", [b.text for b in btn] == ["✅ Да", "✖ Нет"], btn)
aid = int(btn[0].callback_data.split(":")[1])
check("до кнопки серия цела", sql("SELECT count(*) AS n FROM tasks WHERE template_id = %s", tpl)[0]["n"] == before > 0)
note, ok = L.on_confirm(CHAT, 444, aid, True, r.text)
check("Глеб (без права) подтвердить не может", not ok and note == L.t("no_rights", True), note)
note, ok = L.on_confirm(CHAT, 444, aid, False, r.text)
check("…и отклонить тоже (review 17.12, item 2)", not ok and note == L.t("no_rights", True), note)
note, ok = L.on_confirm(CHAT, VOVA_TG, aid, True, r.text)
check("Вова нажал ✅ — серия удалена", ok and note.startswith("✅")
      and not sql("SELECT 1 FROM task_templates WHERE id = %s", tpl), note)
note, ok = L.on_confirm(CHAT, VOVA_TG, aid, True, r.text)
check("второе нажатие ничего не делает", not ok and note == L.t("gone", True), note)
hist = sql("SELECT content FROM agent_messages ORDER BY id DESC LIMIT 2")
check("нажатие попало в историю агента", "pressed Yes" in hist[1]["content"], hist)

print("\nТекст до вызова инструмента")


def say_and_call(text, name, **args):
    return NS(content=[NS(type="text", text=text),
                       NS(type="tool_use", id=f"tu_{name}", name=name, input=args)],
              stop_reason="tool_use", usage=usage())


m = FakeModel(say_and_call("I'll remember the rota name with remember().",
                           "remember", fact="В графике Вова — Volodymyr S.", member="Вова"),
              say("Твои смены: Пт 18.12 12:00–20:00, Вт 22.12 16:00–23:00. Добавить?"))
r = L.handle_agent_message("мой график, я Volodymyr S.", CHAT, user_id=VOVA_TG, client=m)
check("служебная заметка модели перед вызовом не показана", "remember" not in r.text
      and "Пт 18.12 12:00–20:00" in r.text, r.text)
m = FakeModel(say_and_call("Записал NCT на пятницу 11:00.", "get_family"),
              NS(content=[], stop_reason="end_turn", usage=usage()))
r = L.handle_agent_message("NCT", CHAT, user_id=VOVA_TG, client=m)
check("финальный ответ пуст — показан последний текст модели", r.text == "Записал NCT на пятницу 11:00.", r.text)

print("\nФото и PDF")
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 100
m = FakeModel(say("Нашёл смены: Пт 18.12 12:00–20:00. Добавить?"))
r = L.handle_agent_message("мой график", CHAT, user_id=VOVA_TG, client=m,
                           attachments=[("image/png", PNG)])
last = m.requests[0]["messages"][-1]["content"]
check("картинка ушла модели перед текстом",
      last[0]["type"] == "image" and last[0]["source"]["media_type"] == "image/png"
      and last[1]["type"] == "text" and "мой график" in last[1]["text"], [b["type"] for b in last])
saved = sql("SELECT content FROM agent_messages WHERE role = 'user' ORDER BY id DESC LIMIT 1")[0]["content"]
check("в историю — пометка «прочитано, доверяй ответу», а не сама картинка",
      "Trust what you wrote" in saved and "PNG" not in saved, saved)
m = FakeModel(say("ok"))
L.handle_agent_message("", CHAT, user_id=VOVA_TG, client=m, attachments=[("application/pdf", b"%PDF-1.4")])
blk = m.requests[0]["messages"][-1]["content"][0]
check("PDF — блоком document", blk["type"] == "document", blk["type"])
r = L.handle_agent_message("", CHAT, user_id=VOVA_TG, client=FakeModel(),
                           attachments=[("image/png", b"0" * (L.MAX_ATTACHMENT_BYTES + 1))])
check("слишком большой файл — отказ без модели, по-русски", r.text == L.t("too_big", True), r.text)
r = L.handle_agent_message("", CHAT, user_id=VOVA_TG, client=FakeModel(),
                           attachments=[("application/zip", b"PK")])
check("непонятный тип — отказ", r.text == L.t("bad_type", True), r.text)

print("\nСмены с фото → «да» текстом")


class NoModel(FakeModel):
    def create(self, **kw):
        raise AssertionError("модель не должна вызываться")


# Fixed future dates (review 17.12, item 18): 2027 dates stopped being in
# the future in January 2027. 2038 has the same calendar as 2027
# (15.01 is a Friday), so the weekday checks below stay the same.
SH = [{"date": "2038-01-15", "start": "12:00", "end": "20:00"},
      {"date": "2038-01-16", "start": "07:00", "end": "15:00"}]
m = FakeModel(call("propose_shifts", member="Вова", shifts=SH),
              say("Нашёл 2 смены на следующей неделе. Добавить?"))
r = L.handle_agent_message("мой график", CHAT, user_id=VOVA_TG, client=m,
                           attachments=[("image/png", PNG)])
check("список смен с часами выводит код, под ним ✅/✖",
      "• Пт 15.01  12:00–20:00" in r.text and "• Сб 16.01  07:00–15:00" in r.text
      and r.markup and r.markup.inline_keyboard[0][0].callback_data.startswith("act:"), r.text)
hist = sql("SELECT content FROM agent_messages WHERE role = 'assistant' ORDER BY id DESC LIMIT 1")[0]["content"]
check("список — и в истории агента", "Пт 15.01  12:00–20:00" in hist, hist)
r = L.handle_agent_message("да, добавь", CHAT, user_id=VOVA_TG, client=NoModel())
blocks = sql("SELECT date FROM blocks WHERE kind = 'work' AND date >= '2038-01-01' ORDER BY date")
check("«да, добавь» текстом — код подтвердил сам, без модели",
      r.text.startswith("✅") and [str(b["date"]) for b in blocks] == ["2038-01-15", "2038-01-16"],
      (r.text, blocks))
m = FakeModel(say("Хорошо."))
L.handle_agent_message("да", CHAT, user_id=VOVA_TG, client=m)
check("следующее «да» без вопроса — уходит модели", len(m.requests) == 1)

m = FakeModel(call("propose_shifts", member="Вова", shifts=[{"date": "2038-01-25", "start": "08:00", "end": "16:00"},
                                                          {"date": "2038-01-26", "start": "08:00", "end": "16:00"}]),
              say("2 смены. Добавить?"))
L.handle_agent_message("график", CHAT, user_id=VOVA_TG, client=m, attachments=[("image/png", PNG)])
L.on_pick_member(CHAT, 557, 3, True)                  # Сева: may write, may not edit
r = L.handle_agent_message("да", CHAT, user_id=557, client=FakeModel())
check("«да» текстом без права — бот отвечает, а не молчит (review 17.12, item 2)",
      r.text == L.t("no_rights", True)
      and not sql("SELECT 1 FROM blocks WHERE date = '2038-01-25'"), r.text)
m = FakeModel(call("propose_shifts", member="Вова", shifts=[{"date": "2038-01-20", "start": "08:00", "end": "16:00"},
                                                          {"date": "2038-01-21", "start": "08:00", "end": "16:00"}]),
              say("2 смены. Добавить?"))
L.handle_agent_message("ещё график", CHAT, user_id=VOVA_TG, client=m, attachments=[("image/png", PNG)])
m = FakeModel(say("Понял, поправлю субботу."))
r = L.handle_agent_message("да, но в субботу с 8", CHAT, user_id=VOVA_TG, client=m)
check("«да, но…» — не подтверждение, уходит модели", len(m.requests) == 1 and r.text == "Понял, поправлю субботу.")
m = FakeModel(say("Хорошо, не трогаю."))
L.handle_agent_message("нет", CHAT, user_id=VOVA_TG, client=m)
check("«нет» через ход после вопроса — уже не ответ на кнопки, уходит модели",
      len(m.requests) == 1)
m = FakeModel(call("propose_shifts", member="Вова", shifts=[{"date": "2038-02-01", "start": "08:00", "end": "16:00"},
                                                          {"date": "2038-02-02", "start": "08:00", "end": "16:00"}]),
              say("2 смены. Добавить?"))
L.handle_agent_message("график февраль", CHAT, user_id=VOVA_TG, client=m, attachments=[("image/png", PNG)])
r = L.handle_agent_message("нет", CHAT, user_id=VOVA_TG, client=NoModel())
check("«нет» сразу после вопроса — отказ кодом, смен нет", r.text.startswith("✖")
      and not sql("SELECT 1 FROM blocks WHERE date >= '2038-02-01'"), r.text)

print("\nДвойной вызов и язык ответа")
twice = NS(content=[NS(type="tool_use", id="a1", name="propose_shifts",
                       input={"member": "Вова", "shifts": [{"date": "2038-03-01", "start": "08:00", "end": "16:00"},
                                                          {"date": "2038-03-02", "start": "08:00", "end": "16:00"}]}),
                    NS(type="tool_use", id="a2", name="propose_shifts",
                       input={"member": "Вова", "shifts": [{"date": "2038-03-01", "start": "08:00", "end": "16:00"},
                                                          {"date": "2038-03-02", "start": "08:00", "end": "16:00"}]})],
           stop_reason="tool_use", usage=usage())
m = FakeModel(twice, say("2 смены. Добавить?"))
r = L.handle_agent_message("график март", CHAT, user_id=VOVA_TG, client=m, attachments=[("image/png", PNG)])
check("одинаковый вызов дважды — один список и одна пара кнопок",
      r.text.count("Пн 01.03") == 1 and len(r.markup.inline_keyboard) == 1, r.text)
check("модель получила результат на оба вызова", len(m.requests[1]["messages"][-1]["content"]) == 2)
L.handle_agent_message("нет", CHAT, user_id=VOVA_TG, client=NoModel())
for phrase, lang in (("Nct 10.12 в 11", "Russian or Ukrainian"), ("Запиши стоматолог, мы придём в пятницу", "Russian"),
                     ("Додай басейн у суботу і неділю", "Ukrainian"),
                     ("Додай басейн у суботу", "Russian or Ukrainian"),
                     ("Add swimming on Saturday", None)):
    m = FakeModel(say("ok"))
    L.handle_agent_message(phrase, CHAT, user_id=VOVA_TG, client=m)
    brief = m.requests[0]["system"][1]["text"]
    line = brief.split("Reply language: ")[-1] if "Reply language: " in brief else ""
    ok = (line.startswith(lang) or (lang in line and "Russian or Ukrainian" in lang)) if lang else not line
    check(f"язык ответа для «{phrase}»: {lang or 'как у человека'}", ok, brief[-160:])

print("\nПоказать календарь")
m = FakeModel(call("show_calendar", date_from="2038-01-15", date_to="2038-01-16"),
              say("Вот календарь."))
r = L.handle_agent_message("календарь весь", CHAT, user_id=VOVA_TG, client=m)
check("календарь нарисован кодом, текста модели нет",
      r.text.startswith("<b>Пт 15.01</b>") and "<b>Пт 15.01</b>" in r.text
      and "12:00–20:00  💼 Вова — работа" in r.text, r.text[:300])
hist = sql("SELECT content FROM agent_messages WHERE role = 'assistant' ORDER BY id DESC LIMIT 1")[0]["content"]
check("в истории — отметка, а не весь календарь", "[calendar 2038-01-15..2038-01-16 shown" in hist
      and "💼" not in hist, hist)

m = FakeModel(call("show_calendar", date_from="2038-01-15", date_to="2038-01-16"),
              say("Теперь всё создано, инструмент подтвердил каждую задачу:\n"
                  "- Thu 17.12: отменить подписку\n\nСводка на неделю ниже."))
r = L.handle_agent_message("Сводка на эту неделю", CHAT, user_id=VOVA_TG, client=m)
check("просили сводку — длинного текста модели нет, только календарь (15.12)",
      r.text.startswith("<b>Пт 15.01</b>") and "Теперь всё создано" not in r.text, r.text[:200])
m = FakeModel(call("show_calendar", date_from="2038-01-15", date_to="2038-01-16"),
              say("Сводка на неделю 14–20.12 ниже."))
r = L.handle_agent_message("Сводка на эту неделю", CHAT, user_id=VOVA_TG, client=m)
check("только смотрели — даже короткой строки нет (17.12)",
      r.text.startswith("<b>Пт 15.01</b>") and "Сводка на неделю" not in r.text, r.text[:120])
m = FakeModel(call("create_task", title="ёлка", date="2038-01-15", hour=10, part_of_day="morning"),
              call("show_calendar", date_from="2038-01-15", date_to="2038-01-16"),
              say("Записал ёлку."))
r = L.handle_agent_message("ёлка 15.01 в 10 утра и покажи календарь", CHAT, user_id=VOVA_TG, client=m)
check("записал и показал — одна короткая строка остаётся",
      r.text.startswith("Записал ёлку.") and "<b>Пт 15.01</b>" in r.text, r.text[:120])
SEVA_TG = 557                     # linked above; his «да» there was saved
sql("DELETE FROM agent_messages WHERE member_id = 3 RETURNING id")   # as if never written
intro = "Привет! Я Остин, ваш семейный AI-помощник."
m = FakeModel(call("show_calendar", date_from="2038-01-15", date_to="2038-01-16"),
              say(f"{intro}\nВот календарь."))
r = L.handle_agent_message("что у меня на неделе", CHAT, user_id=SEVA_TG, client=m)
check("первое сообщение с календарём — строка знакомства остаётся, остальной текст нет",
      r.text.startswith(intro) and "<b>Пт 15.01</b>" in r.text and "Вот календарь" not in r.text,
      r.text[:200])
m = FakeModel(call("show_calendar", date_from="2038-01-15", date_to="2038-01-16"),
              say(f"{intro}\nВот календарь."))
r = L.handle_agent_message("а на следующей?", CHAT, user_id=SEVA_TG, client=m)
check("второе — пометки нет, лишнее знакомство не пропускаем",
      L.FIRST_MESSAGE_NOTE not in m.requests[0]["system"][1]["text"]
      and r.text.startswith("<b>Пт 15.01</b>"), r.text[:120])
check("короткая строка остаётся, длинная и многострочная — нет",
      L.short_line("В четверг пересечение.") == "В четверг пересечение."
      and L.short_line("а\nб") == "" and L.short_line("x" * 200) == "")

print("\nЧто записано — в истории (15.12)")
m = FakeModel(call("create_task", title="Christmas Party", member="Вова", date="2038-02-20",
                   hour=7, part_of_day="evening"), say("Записал."))
L.handle_agent_message("Vova - Christmas Party 20.02 7pm", CHAT, user_id=VOVA_TG, client=m)
hist = sql("SELECT content FROM agent_messages WHERE role = 'assistant' ORDER BY id DESC LIMIT 1")[0]["content"]
check("в истории: дело сохранено в базе, с днём и временем",
      "[saved in the database: create_task #" in hist and "«Christmas Party» 2038-02-20 19:00, Вова" in hist,
      hist)
m = FakeModel(call("create_task", title="Christmas Party", member="Вова", date="2038-02-20",
                   hour=7, part_of_day="evening"), say("Записал."))
L.handle_agent_message("Vova - Christmas Party 20.02 7pm", CHAT, user_id=VOVA_TG, client=m)
n = sql("SELECT count(*) AS n FROM tasks WHERE title = 'Christmas Party' AND status = 'pending'")[0]["n"]
hist = sql("SELECT content FROM agent_messages WHERE role = 'assistant' ORDER BY id DESC LIMIT 1")[0]["content"]
check("второй раз то же — одно дело, в истории «already existed»",
      n == 1 and "already existed #" in hist, (n, hist))

print("\nRepeated look-ups after a change (review 17.12, item 4)")
tid = T.create_task(T.Ctx.build(1, 1), "молоко купить")["task"]["id"]
m = FakeModel(call("find_tasks", query="молоко"), call("complete_task", task_id=tid),
              call("find_tasks", query="молоко"), say("Готово."))
r = L.run_agent(T.Ctx.build(1, 1), "закрой молоко", client=m)
second = json.loads(m.requests[3]["messages"][-1]["content"][0]["content"])
check("find_tasks after complete_task runs again and sees no task",
      [c["tool"] for c in r.calls] == ["find_tasks", "complete_task", "find_tasks"]
      and not second["tasks"] and "repeated" not in second, second)

print("\nОбещанная кнопка, которой нет")
m = FakeModel(call("propose_shifts", member="Петя", shifts=[{"date": "2038-04-01", "start": "08:00", "end": "16:00"},
                                                          {"date": "2038-04-02", "start": "08:00", "end": "16:00"}]),
              say("Нашёл 2 смены. Нажми ✅, чтобы добавить."),
              say("Нажми ✅, чтобы добавить."))      # и после напоминания — то же
r = L.handle_agent_message("график апрель", CHAT, user_id=VOVA_TG, client=m, attachments=[("image/png", PNG)])
check("инструмент вернул ошибку — к ответу честная строка, кнопок нет",
      r.markup is None and L.t("no_button", True) in r.text, r.text)

print("\nНапоминание модели, если она ничего не сделала")
SH2 = [{"date": "2038-05-07", "start": "12:00", "end": "20:00"},
       {"date": "2038-05-08", "start": "07:00", "end": "15:00"}]
m = FakeModel(say("Смены Volodymyr S.: Fri 07/05 12–20, Sat 08/05 7–15. Год 2038."),
              call("propose_shifts", member="Вова", shifts=SH2),
              say("Нашёл 2 смены. Добавить?"))
r = L.handle_agent_message("график май", CHAT, user_id=VOVA_TG, client=m, attachments=[("image/png", PNG)])
check("фото без единого вызова → одно напоминание → модель предложила смены",
      len(m.requests) == 3 and "(system) You have not called any tool" in str(m.requests[1]["messages"][-1])
      and r.markup is not None and "Пт 07.05" in r.text and "Смены Volodymyr" not in r.text, r.text)
L.handle_agent_message("нет", CHAT, user_id=VOVA_TG, client=NoModel())
m = FakeModel(say("Нажми ✅, чтобы добавить."), say("Нажми ✅ ещё раз."))
r = L.handle_agent_message("добавь мои смены", CHAT, user_id=VOVA_TG, client=m)
check("«нажми ✅» без подтверждения → напоминание один раз, потом честная строка",
      len(m.requests) == 2 and L.t("no_button", True) in r.text, (len(m.requests), r.text))
m = FakeModel(say("Привет! Чем помочь?"))
L.handle_agent_message("привет", CHAT, user_id=VOVA_TG, client=m)
check("обычный ответ без фото и без ✅ — без напоминаний", len(m.requests) == 1)

print("\nМодель остановилась на лимите, но с вызовами")
cut = NS(content=[NS(type="tool_use", id="x1", name="remember",
                     input={"fact": "в графике Вова — Volodymyr S.", "member": "Вова"}),
                  NS(type="tool_use", id="x2", name="propose_shifts",
                     input={"member": "Вова", "shifts": [{"date": "2038-06-04", "start": "12:00", "end": "20:00"},
                                                         {"date": "2038-06-05", "start": "07:00", "end": "15:00"}]})],
         stop_reason="max_tokens", usage=usage())
m = FakeModel(cut, say("2 смены. Добавить?"))
r = L.handle_agent_message("график июнь", CHAT, user_id=VOVA_TG, client=m, attachments=[("image/png", PNG)])
after = m.requests[1]["messages"][-1]["content"]
check("вызовы выполнены, сразу за ними — их результаты (иначе API 400)",
      [b["tool_use_id"] for b in after] == ["x1", "x2"] and r.markup is not None, after)
L.handle_agent_message("нет", CHAT, user_id=VOVA_TG, client=NoModel())

print("\nЧасть суток — только если человек её сказал")
m = FakeModel(call("create_task", title="зарядка", day="tomorrow", hour=9, part_of_day="morning"),
              say("Во сколько: 09:00 или 21:00?"))
r = L.handle_agent_message("зарядка завтра в 9", CHAT, user_id=VOVA_TG, client=m)
res_ = m.requests[1]["messages"][-1]["content"][0]["content"]
check("«зарядка в 9» + догадка модели «утром» → код спрашивает 09:00/21:00",
      '"ask"' in res_ and r.options == ["09:00", "21:00"], res_)
m = FakeModel(call("create_task", title="зарядка", day="tomorrow", hour=9, part_of_day="morning"),
              say("Записал на 09:00."))
L.handle_agent_message("09:00", CHAT, user_id=VOVA_TG, client=m)
res_ = m.requests[1]["messages"][-1]["content"][0]["content"]
check("ответ кнопкой «09:00» — это сказано, записано без вопроса", '"ok": true' in res_, res_)
m = FakeModel(call("create_task", title="бег", day="tomorrow", hour=7, part_of_day="morning"),
              say("Записал."))
L.handle_agent_message("бег завтра в 7 утра", CHAT, user_id=VOVA_TG, client=m)
res_ = m.requests[1]["messages"][-1]["content"][0]["content"]
check("«в 7 утра» — сказано словом, записано без вопроса", '"07:00"' in res_ and '"ok": true' in res_, res_)
m = FakeModel(call("create_task", title="swimming", member="Глеб", weekday=5, hour=10, part_of_day="morning"),
              say("Added."))
L.handle_agent_message("Add swimming for Gleb on Saturday at 10am", CHAT, user_id=VOVA_TG, client=m)
res_ = m.requests[1]["messages"][-1]["content"][0]["content"]
check("«at 10am» — утро сказано, записано без вопроса", '"10:00"' in res_ and '"ok": true' in res_, res_)

print("\nСбои")
err = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
r = L.handle_agent_message("Глебу футбол", CHAT, user_id=VOVA_TG, client=FakeModel(err))
check("API недоступен — понятный ответ", r.text == L.t("unavailable", True), r)
check("сбой записан в журнал", sql("SELECT parse_ok FROM message_log ORDER BY id DESC LIMIT 1")[0]["parse_ok"] is False)
r = L.handle_agent_message("Gleb football", CHAT, user_id=VOVA_TG, client=FakeModel(err))
check("по-английски — по-английски", r.text == L.t("unavailable", False), r)
# 18.12: a local agent_eval hung 40 minutes on one API call. The client now
# has a timeout; when it fires, the person gets a short "try again".
tmo = anthropic.APITimeoutError(request=httpx.Request("POST", "https://api.anthropic.com"))
r = L.handle_agent_message("Глебу футбол", CHAT, user_id=VOVA_TG, client=FakeModel(tmo))
check("API не ответил вовремя — коротко, просим повторить",
      r.text == L.t("timeout", True) and "Повтори" in r.text, r)
check("таймаут записан в журнал", sql("SELECT parse_ok FROM message_log ORDER BY id DESC LIMIT 1")[0]["parse_ok"] is False)
r = L.handle_agent_message("Gleb football", CHAT, user_id=VOVA_TG, client=FakeModel(tmo))
check("timeout in English — English", r.text == L.t("timeout", False), r)
made = {}
real_client = L.anthropic.Anthropic


class Capture:
    def __init__(self, **kw):
        made.update(kw)
        raise tmo
try:
    L.anthropic.Anthropic = Capture
    r = L.handle_agent_message("Глебу футбол", CHAT, user_id=VOVA_TG)
finally:
    L.anthropic.Anthropic = real_client
check("клиент создаётся с timeout=90 и max_retries=2",
      made == {"timeout": 90, "max_retries": 2} and r.text == L.t("timeout", True), (made, r))
fm = Forever()
r = L.handle_agent_message("сделай что-нибудь", CHAT, user_id=VOVA_TG, client=fm)
check(f"зациклившаяся модель остановлена ({L.MAX_TOOL_ROUNDS} вызовов)",
      len(fm.requests) == L.MAX_TOOL_ROUNDS + 1 and r.text.startswith(L.t("unfinished", True)),
      (len(fm.requests), r.text))

print("\nНастройки модели и разметка")
check("Sonnet 5.5: between_tools + effort, без temperature",
      L._model_params("claude-sonnet-5-5")["extra_body"]["thinking"] == {"type": "between_tools"})
check("Haiku 4.5: без новых полей", L._model_params("claude-haiku-4-5-20251001") == {})
check("незакрытый тег снят", L.to_html("<b>жирный") == "жирный", L.to_html("<b>жирный"))
check("**markdown** → <b>", L.to_html("**да**") == "<b>да</b>")
check("длинный ответ обрезан под Telegram", len(L.to_html("а" * 5000)) <= L.TELEGRAM_LIMIT + 1)

print("\nСводки по времени семьи")
import scheduler  # noqa: E402


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text))


with connect() as c:
    c.execute("""INSERT INTO tasks (family_id, title, list, date, time_mode)
                 VALUES (2, 'секрет другой семьи', 'scheduled', '2026-12-14', 'allday'),
                        (1, 'наше дело', 'scheduled', '2026-12-14', 'allday')""")
bot = FakeBot()
def at(h, mi, d=14):
    return datetime(2026, 12, d, h, mi, tzinfo=timezone.utc)   # Дублин зимой = UTC

n1 = asyncio.run(scheduler.family_digests(bot, at(8, 3)))
n2 = asyncio.run(scheduler.family_digests(bot, at(8, 4)))
check("08:03 — утренняя ушла, через минуту не повторилась", n1 == 1 and n2 == 0, (n1, n2))
check("в сводке только своя семья", "наше дело" in bot.sent[0][1]
      and "секрет" not in bot.sent[0][1] and bot.sent[0][0] == CHAT, bot.sent)
check("опоздание больше 10 минут — не шлём", asyncio.run(scheduler.family_digests(bot, at(21, 15))) == 0)
T.set_summary_time(T.Ctx.build(1, 1), "morning", "07:30")
check("новое время 07:30 действует со следующего дня",
      asyncio.run(scheduler.family_digests(bot, at(7, 31, 15))) == 1)
T.set_summary_time(T.Ctx.build(1, 1), "evening")
check("выключенная вечерняя не приходит", asyncio.run(scheduler.family_digests(bot, at(21, 1, 15))) == 0)

print()
if failures:
    print(f"ПРОВАЛЕНО: {len(failures)}")
    sys.exit(1)
print("Все проверки прошли.")
