#!/usr/bin/env python3
"""
Обработчики bot.py с поддельным Telegram: сообщение → ответ → кнопка.

Проверяет связку, которую не видят остальные тесты: что on_message
передаёт, кто пишет, что кнопки ✅/✖ и «Кто ты?» доходят до агента,
и что в старом режиме всё идёт прежним путём.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_bot_glue.py
"""

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

fresh_db()

import bot  # noqa: E402
from agent import loop as L  # noqa: E402
from agent import store  # noqa: E402
from db import connect  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'✓' if cond else '✗'} {name}" + ("" if cond else f"\n      {detail}"))
    if not cond:
        failures.append(name)


CHAT = -100500


class FakeBot:
    def __init__(self):
        self.sent = []
        self._next = 1000
        self.edits = []
        self.refuse = None      # an exception to raise on edit, like Telegram does

    async def send_chat_action(self, *a, **k):
        pass

    async def send_message(self, chat_id, text, **kw):
        self._next += 1
        self.sent.append(NS(chat_id=chat_id, text=text, **kw))
        return NS(message_id=self._next, chat_id=chat_id)

    async def edit_message_reply_markup(self, chat_id, message_id, reply_markup=None):
        if self.refuse:
            raise self.refuse
        self.edits.append(NS(chat_id=chat_id, message_id=message_id, reply_markup=reply_markup))


class FakeMessage:
    def __init__(self, text, user_id, replies):
        self.text, self.chat_id, self.message_id = text, CHAT, 1
        self.from_user = NS(id=user_id)
        self._replies = replies

    async def reply_text(self, text, **kw):
        self._replies.append(NS(text=text, **kw))
        return NS(message_id=len(self._replies) + 2000, chat_id=CHAT)


class FakeQuery:
    def __init__(self, data, user_id, text, markup=None, message_id=2001):
        self.data = data
        self.from_user = NS(id=user_id)
        self.message = NS(chat_id=CHAT, message_id=message_id, text=text, text_html=text,
                          reply_markup=markup)
        self.answers, self.edits = [], []

    async def answer(self, text=""):
        self.answers.append(text)

    async def edit_message_text(self, text, **kw):
        self.edits.append(NS(text=text, **kw))

    async def edit_message_reply_markup(self, **kw):
        self.edits.append(NS(text=None, **kw))


def ctx_obj(b):
    return NS(bot=b, bot_data={})


def say(text):
    return NS(content=[NS(type="text", text=text)], stop_reason="end_turn",
              usage=NS(input_tokens=1, output_tokens=1, cache_read_input_tokens=0,
                       cache_creation_input_tokens=0))


def call(name, **args):
    return NS(content=[NS(type="tool_use", id="t", name=name, input=args)],
              stop_reason="tool_use", usage=NS(input_tokens=1, output_tokens=1,
                                               cache_read_input_tokens=0,
                                               cache_creation_input_tokens=0))


class Script:
    """Подменяет anthropic.Anthropic: каждый новый клиент читает общий сценарий."""
    queue: list = []

    def __init__(self, *a, **k):
        self.messages = self

    def create(self, **kw):
        return Script.queue.pop(0) if Script.queue else say("ok")


L.anthropic.Anthropic = Script


async def message(text, user_id, b, ctx=None):
    replies = []
    ctx = ctx or ctx_obj(b)
    await bot.on_message(NS(message=FakeMessage(text, user_id, replies)), ctx)
    return replies, ctx


async def press(data, user_id, b, text="", markup=None, ctx=None, message_id=2001):
    q = FakeQuery(data, user_id, text, markup, message_id)
    await bot.on_callback(NS(callback_query=q), ctx or ctx_obj(b))
    return q


async def main():
    b = FakeBot()

    # The .env group is linked to family 1 at startup in both modes
    # (bot.link_env_chat); without a link a chat sees nobody's data.
    store.link_chat(CHAT, 1, is_main=True)

    print("\nСтарый режим (MODE=legacy)")
    os.environ["MODE"] = "legacy"
    replies, _ = await message("что сегодня", 555, b)
    check("команда «что сегодня» отвечает утренней сводкой", replies and replies[0].text.startswith("☀"),
          replies)

    print("\nРежим агента (MODE=agent)")
    os.environ["MODE"] = "agent"
    replies, _ = await message("привет", 555, b)
    kb = replies[0].reply_markup
    check("незнакомый получает «Кто ты?» с кнопками", kb and kb.inline_keyboard[0][0].text == "Вова",
          replies)
    q = await press(kb.inline_keyboard[0][0].callback_data, 555, b, text=replies[0].text)
    check("нажал «Вова» — привязан", "Вова" in q.edits[0].text
          and store.member_by_telegram(555)["name"] == "Вова", q.edits)

    Script.queue = [call("create_series", title="гейлик", weekdays=[2], member="Глеб", hour=18),
                    say("Готово.")]
    replies, _ = await message("Глебу гейлик по средам в 6", 555, b)
    # Vova's first message to the agent: the code puts the introduction first.
    check("агент ответил HTML-текстом", replies[0].text.endswith("Готово.") and replies[0].parse_mode == "HTML",
          replies)
    with connect() as c:
        tpl = c.execute("SELECT id FROM task_templates").fetchone()["id"]

    Script.queue = [call("cancel_series", series_id=tpl), say("Удалю гейлик. Нажми ✅.")]
    replies, _ = await message("отмени гейлик насовсем", 555, b)
    kb = replies[0].reply_markup
    yes = kb.inline_keyboard[0][0]
    check("под ответом кнопки ✅/✖", yes.callback_data.startswith("act:"), kb)
    q = await press(yes.callback_data, 555, b, text=replies[0].text, markup=kb)
    with connect() as c:
        gone = c.execute("SELECT count(*) AS n FROM task_templates").fetchone()["n"] == 0
    check("✅ — серия удалена, кнопки убраны, итог дописан",
          gone and q.edits[-1].reply_markup is None and "Готово" in q.edits[-1].text, q.edits)

    Script.queue = [call("create_task", title="зарядка", day="tomorrow", hour=9),
                    say("09:00 или 21:00?")]
    replies, ctx = await message("зарядка завтра в 9", 555, b)
    kb = replies[0].reply_markup
    check("переспрос — кнопками с вариантами", [r[0].text for r in kb.inline_keyboard]
          == ["09:00", "21:00"], kb)
    saved = list(ctx.bot_data.get("clarify", {}))
    check("варианты запомнены по чату и сообщению", saved and all(
        isinstance(k, tuple) and k[0] == CHAT for k in saved), saved)
    # Another family's group may have a message with the same number.
    ctx.bot_data["clarify"] = {(CHAT + 1, 2001): {"original": "чужая фраза",
                                                  "options": ["x", "y"]}}
    q = await press("cl:0", 555, b, text=replies[0].text, ctx=ctx)
    check("вариант из другого чата с тем же номером не берётся",
          (CHAT + 1, 2001) in ctx.bot_data["clarify"], ctx.bot_data["clarify"])
    ctx.bot_data["clarify"] = {(CHAT, 2001): {"original": "зарядка завтра в 9",
                                              "options": ["09:00", "21:00"]}}
    Script.queue = [call("create_task", title="зарядка", day="tomorrow", hour=9,
                         part_of_day="morning"), say("Записал на 09:00.")]
    q = await press("cl:0", 555, b, text=replies[0].text, ctx=ctx)
    check("выбор варианта ушёл агенту, ответ пришёл новым сообщением",
          b.sent and b.sent[-1].text == "Записал на 09:00.", b.sent[-1:] if b.sent else b.sent)
    with connect() as c:
        row = c.execute("SELECT time_start FROM tasks WHERE title = 'зарядка'").fetchone()
    check("зарядка записана на 09:00", row and str(row["time_start"]) == "09:00:00", row)

    Script.queue = [say("x")]
    replies, _ = await message("что сегодня", 555, b)
    check("команды чтения в режиме агента работают без модели",
          replies[0].text.startswith("☀") and len(Script.queue) == 1, replies)

    print("\nФото в Telegram")

    class TgFile:
        async def download_as_bytearray(self):
            return bytearray(b"\xff\xd8\xff" + b"0" * 20)

    def photo_msg(caption, replies, size=1000):
        m = FakeMessage(None, 555, replies)
        m.caption = caption
        m.document = None

        async def get_file():
            return TgFile()
        m.photo = [NS(file_size=10, get_file=get_file), NS(file_size=size, get_file=get_file)]
        return m

    seen = {}

    class Spy(Script):
        def create(self, **kw):
            seen.setdefault("content", kw["messages"][-1]["content"])   # первый запрос
            return say("Вижу смены: Пт 18.12 12–20. Добавить?")

    L.anthropic.Anthropic = Spy
    replies = []
    await bot.on_media(NS(message=photo_msg("график на неделю", replies)), ctx_obj(b))
    check("фото скачано, ушло агенту картинкой, ответ пришёл",
          seen.get("content", [{}])[0].get("type") == "image" and replies
          and replies[0].text.startswith("Вижу смены"), (replies, seen))
    replies = []
    await bot.on_media(NS(message=photo_msg("", replies, size=6 * 1024 * 1024)), ctx_obj(b))
    check("огромный файл — не скачиваем, просим фото", replies
          and replies[0].text == L.t("too_big", True), replies)
    os.environ["MODE"] = "legacy"
    replies = []
    await bot.on_media(NS(message=photo_msg("график", replies)), ctx_obj(b))
    check("в старом режиме фото молча пропускается, как раньше", replies == [], replies)
    os.environ["MODE"] = "agent"
    L.anthropic.Anthropic = Script

    print("\nПравка сообщения")
    got = {}

    class EditSpy(Script):
        def create(self, **kw):
            got["text"] = kw["messages"][-1]["content"][-1]["text"]
            return say("Исправил: теннис в 17:00.")

    L.anthropic.Anthropic = EditSpy
    replies = []
    m = FakeMessage("Севе теннис завтра в 5", 555, replies)
    await bot.on_edited(NS(edited_message=m), ctx_obj(b))
    check("в режиме агента правка уходит агенту с пометкой (edited)",
          "(edited) Севе теннис завтра в 5" in got.get("text", "")
          and replies and replies[0].text == "Исправил: теннис в 17:00.", (got, replies))
    os.environ["MODE"] = "legacy"
    replies = []
    await bot.on_edited(NS(edited_message=FakeMessage("x", 555, replies)), ctx_obj(b))
    check("в старом режиме — прежний ответ", replies and "Правку я не вижу" in replies[0].text)
    os.environ["MODE"] = "agent"
    L.anthropic.Anthropic = Script

    await digest_buttons(b)


def task_rows(kb_or_rows):
    """Task ids of the ✅/⏰ rows of a keyboard or of stored rows."""
    from ui import markup_rows, row_task_id
    rows = kb_or_rows if isinstance(kb_or_rows, list) else markup_rows(kb_or_rows)
    return [row_task_id(r) for r in rows]


async def digest_buttons(b):
    import scheduler
    from telegram.error import BadRequest

    print("\nКнопки в сводке дня (миграция 014)")
    today = scheduler.family_today(1)
    with connect() as c:
        ids = [c.execute("""
            INSERT INTO tasks (family_id, member_id, title, list, date, time_mode)
            VALUES (1, 1, %s, 'scheduled', %s, 'allday') RETURNING id
        """, (title, today)).fetchone()["id"] for title in ("аптека", "химчистка", "почта")]
    pharmacy, cleaning, post = ids
    b.edits = []
    await scheduler.morning_digest(b, CHAT)
    digest = b.sent[-1]
    rows = store.digest_messages(1, today)
    check("утренняя сводка сохранена: чат, message_id и кнопки",
          len(rows) == 1 and rows[0]["message_id"] == b._next and rows[0]["chat_id"] == CHAT
          and {pharmacy, cleaning, post} <= set(task_rows(digest.reply_markup)), rows)

    q = await press(f"done:{pharmacy}", 555, b, text="⏰ через 10 минут: аптека")
    with connect() as c:
        st = c.execute("SELECT status, completed_at FROM tasks WHERE id = %s",
                       (pharmacy,)).fetchone()
    edit = b.edits[-1] if b.edits else None
    check("закрыли из напоминания → в сводке её ряда нет, остальные на месте",
          st["status"] == "done" and edit and edit.message_id == rows[0]["message_id"]
          and pharmacy not in task_rows(edit.reply_markup)
          and {cleaning, post} <= set(task_rows(edit.reply_markup)), (st, b.edits))

    n = len(b.edits)
    q = await press(f"done:{pharmacy}", 555, b, text="⏰ через 10 минут: аптека",
                    message_id=777)
    with connect() as c:
        st2 = c.execute("SELECT status, completed_at FROM tasks WHERE id = %s",
                        (pharmacy,)).fetchone()
    check("повторное ✅ не меняет статус и время закрытия",
          q.answers == ["Уже закрыто"] and st2 == st and len(b.edits) == n, (q.answers, st2))

    Script.queue = [call("complete_task", task_id=cleaning), say("Закрыл химчистку.")]
    await message("химчистку сделал", 555, b)
    kb = b.edits[-1].reply_markup if len(b.edits) > n else None
    check("агент закрыл задачу → её ряд убран из сводки",
          kb is not None and cleaning not in task_rows(kb) and post in task_rows(kb), b.edits)

    print("  (сводка удалена — Telegram не даёт править)")
    from telegram.error import TimedOut
    b.refuse = TimedOut()
    with connect() as c:
        c.execute("UPDATE tasks SET date = date + 1 WHERE id = %s", (post,))
    await scheduler.refresh_digests(b, 1)
    check("Telegram не ответил — копия не тронута, следующий раз повторим",
          post in task_rows(store.digest_messages(1, today)[0]["markup"]))
    b.refuse = BadRequest("Message to edit not found")
    try:
        edited = await scheduler.refresh_digests(b, 1)
        ok = edited == 0
    except Exception as exc:       # noqa: BLE001
        ok, edited = False, exc
    b.refuse = None
    check("Telegram отказал — тихо пропущено, без ошибки", ok, edited)
    check("перенос на завтра тоже убирает ряд (в сохранённой копии)",
          post not in task_rows(store.digest_messages(1, today)[0]["markup"]),
          store.digest_messages(1, today))

    m = store.digest_messages(1, today)[0]
    store.set_digest_markup(1, m["chat_id"], m["message_id"], [], expected=[["stale"]])
    check("устаревшая копия не перезаписывает новую (два нажатия разом)",
          store.digest_messages(1, today)[0]["markup"] == m["markup"])

    with connect() as c:
        dentist = c.execute("""
            INSERT INTO tasks (family_id, member_id, title, list, date, time_mode)
            VALUES (1, 1, 'зубной', 'scheduled', %s, 'allday') RETURNING id
        """, (today,)).fetchone()["id"]
    await scheduler.evening_digest(b, CHAT)
    evening = b.sent[-1]
    q = await press(f"done:{dentist}", 555, b, text=evening.text,
                    message_id=b._next)
    stored = [m for m in store.digest_messages(1, today) if m["kind"] == "evening"][0]
    check("✅ в самой сводке: сообщение перерисовано, сохранённая копия совпадает",
          q.edits and dentist not in task_rows(q.edits[-1].reply_markup)
          and task_rows(stored["markup"]) == task_rows(q.edits[-1].reply_markup),
          (q.edits, stored))


asyncio.run(main())

print()
if failures:
    print(f"ПРОВАЛЕНО: {len(failures)}")
    sys.exit(1)
print("Все проверки прошли.")
