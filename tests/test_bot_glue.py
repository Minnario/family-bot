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

    async def send_chat_action(self, *a, **k):
        pass

    async def send_message(self, chat_id, text, **kw):
        self._next += 1
        self.sent.append(NS(chat_id=chat_id, text=text, **kw))
        return NS(message_id=self._next)


class FakeMessage:
    def __init__(self, text, user_id, replies):
        self.text, self.chat_id, self.message_id = text, CHAT, 1
        self.from_user = NS(id=user_id)
        self._replies = replies

    async def reply_text(self, text, **kw):
        self._replies.append(NS(text=text, **kw))
        return NS(message_id=len(self._replies) + 2000)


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


async def press(data, user_id, b, text="", markup=None, ctx=None):
    q = FakeQuery(data, user_id, text, markup)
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
    check("агент ответил HTML-текстом", replies[0].text == "Готово." and replies[0].parse_mode == "HTML",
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
    ctx.bot_data["clarify"] = {2001: {"original": "зарядка завтра в 9",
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


asyncio.run(main())

print()
if failures:
    print(f"ПРОВАЛЕНО: {len(failures)}")
    sys.exit(1)
print("Все проверки прошли.")
