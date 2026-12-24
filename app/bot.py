"""
Telegram-бот Family Assistant.

Сознательно тонкий слой: принять сообщение → вызвать route_message()
→ отправить ответ. Вся содержательная логика живёт в handle.py и уже
проверена из командной строки. Если бот замолчит, искать причину надо
здесь; если ответит неправильно — в handle.py.

Запуск:
    python3 app/bot.py          тестовый бот (TELEGRAM_TOKEN_DEV)
    python3 app/bot.py --prod   рабочий  (TELEGRAM_TOKEN_PROD)
"""

import asyncio
import logging
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from html import escape

from telegram import InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.constants import ChatAction
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          ContextTypes, MessageHandler, filters)

sys.path.insert(0, str(Path(__file__).parent))

from db import (cancel_task, complete_task, delete_template,
                drop_future_instances, expand_templates, get_task,
                marked_habits, pause_template, reschedule_task,
                resume_template, toggle_habit_mark)
from agent.config import AGENT, current_mode
import permissions
from handle import NO_FAMILY, try_command
from router import resolve_family, route_media, route_message
from parser import TZ
from scheduler import refresh_digests, register_jobs
from ui import (build_all, build_backlog, build_daily, build_evening,
                build_help, build_month, build_morning, build_rules,
                build_week, clarify_buttons, markup_rows, postpone_options)

ROOT = Path(__file__).parent.parent
load_dotenv(ROOT / ".env")

logging.basicConfig(
    format="%(asctime)s  %(levelname)-7s %(name)s  %(message)s",
    level=logging.INFO,
)
# httpx на каждый запрос к Telegram пишет строку в лог. При long polling
# это запрос каждые несколько секунд — полезные сообщения утонут.
logging.getLogger("httpx").setLevel(logging.WARNING)

log = logging.getLogger("familybot")

# Buttons that read or change one family's tasks and rules.
FAMILY_BUTTONS = ("done", "post", "pto", "cancel", "hmark", "tpl_off", "tpl_on", "tpl_del")


# ------------------------------------------------------------------
# Команды
# ------------------------------------------------------------------

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Тот же текст, что и по слову «инструкция». Один источник на двоих:
    иначе через месяц /start и «инструкция» будут рассказывать разное.
    """
    text, _ = build_help()
    await update.message.reply_text(text, parse_mode="HTML")


async def cmd_chatid(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Номер чата. Понадобится, чтобы планировщик знал, куда слать сводки.
    У групп он отрицательный, у личной переписки — положительный.

    Без parse_mode намеренно. С Markdown слово «chat_id» ломало отправку:
    одиночное подчёркивание Telegram считает открывающим маркером курсива,
    не находит парного и отклоняет сообщение целиком. Разметка здесь
    ничего не даёт, а сломать может.
    """
    chat = update.effective_chat
    await update.message.reply_text(
        f"chat id: {chat.id}\n"
        f"тип: {chat.type}\n"
        f"название: {chat.title or '—'}"
    )


async def cmd_ping(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Эхо. Проверяет, что privacy mode отключён: если бот отвечает на
    /ping, но молчит на обычный текст — значит настройка не применилась.
    """
    await update.message.reply_text("жив")


# ------------------------------------------------------------------
# Обычные сообщения
# ------------------------------------------------------------------

# Предел Telegram — 4096 символов. Календарь на две-три недели с
# ежедневными в каждом дне бывает длиннее: делим по пустым строкам
# (между днями), а если и день не влез — по строкам. Теги <b>/<i>
# у нас внутри одной строки, поэтому деление их не рвёт.
TG_LIMIT = 4000


def split_message(text: str, limit: int = TG_LIMIT) -> list:
    if len(text) <= limit:
        return [text]
    parts, cur = [], ""
    for block in text.split("\n\n"):
        piece = block if not cur else "\n\n" + block
        if len(cur) + len(piece) <= limit:
            cur += piece
            continue
        if cur:
            parts.append(cur)
        cur = ""
        for line in block.split("\n"):
            add = line if not cur else "\n" + line
            if len(cur) + len(add) > limit and cur:
                parts.append(cur)
                cur = line[:limit]
            else:
                cur += add
    if cur:
        parts.append(cur)
    return parts


async def send_long(send, text: str, reply_markup=None, parse_mode=None):
    """Отправляет частями; кнопки — под последней. Возвращает последнее сообщение."""
    chunks = split_message(text)
    for chunk in chunks[:-1]:
        await send(chunk, parse_mode=parse_mode)
    return await send(chunks[-1], reply_markup=reply_markup, parse_mode=parse_mode)


async def _refresh(bot, chat_id: int, user_id: Optional[int],
                   family_id: Optional[int] = None) -> None:
    """
    Prune today's digests after a message or button (refresh_digests).

    Runs after every routed message, not only after complete_task /
    update_task / cancel_tasks: the database says what changed, so a
    phrase of the old parser or a typed «да» is covered too. Never lets
    an error reach the person: the reply is already sent.
    """
    try:
        if family_id is None:
            family_id = await asyncio.to_thread(resolve_family, chat_id, user_id)
        if family_id is not None:
            await refresh_digests(bot, family_id)
    except Exception:
        log.exception("сводки не обновлены")


async def on_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if not msg or not msg.text:
        return

    text = msg.text.strip()
    if not text:
        return

    log.info("вход: chat=%s %r", msg.chat_id, text)

    # Разбор занимает секунду-две. Без индикатора человек не понимает,
    # дошло сообщение или нет, и пишет его повторно.
    await ctx.bot.send_chat_action(msg.chat_id, ChatAction.TYPING)

    # route_message синхронная: внутри сетевой вызов к Anthropic и
    # запросы к Postgres. Прямой вызов заблокировал бы весь бот на это
    # время — второе сообщение не начало бы обрабатываться, пока не
    # закончится первое. to_thread уводит её в отдельный поток.
    try:
        reply = await asyncio.to_thread(
            route_message, text, msg.chat_id, msg.message_id,
            msg.from_user.id if msg.from_user else None
        )
    except Exception:
        # Полный стектрейс в лог, короткая фраза человеку. Показывать
        # внутреннюю ошибку в семейном чате бессмысленно.
        log.exception("сбой обработки")
        await msg.reply_text("Что-то сломалось. Попробуй ещё раз.")
        # The agent may have changed a task before failing.
        await _refresh(ctx.bot, msg.chat_id, msg.from_user.id if msg.from_user else None)
        return

    log.info("ответ: %r", reply.text.replace("\n", " | "))

    # Сводки приходят с уже собранной разметкой и HTML внутри текста.
    # Обычные ответы — с options (или без) и без разметки: там текст
    # задачи не экранирован, и parse_mode="HTML" сломал бы отправку
    # на первом же символе < в названии.
    kb = reply.markup or (clarify_buttons(reply.options)
                          if reply.options else None)
    sent = await send_long(msg.reply_text, reply.text, reply_markup=kb,
                           parse_mode="HTML" if reply.html else None)

    # Варианты переспроса храним в памяти бота, привязав к отправленному
    # сообщению: в callback_data влезает только номер варианта.
    # Перезапуск бота их теряет — тогда на нажатие честно ответим,
    # что уточнение устарело.
    if reply.options:
        ctx.bot_data.setdefault("clarify", {})[(sent.chat_id, sent.message_id)] = {
            "original": text,
            "options": reply.options,
        }
    await _refresh(ctx.bot, msg.chat_id, msg.from_user.id if msg.from_user else None)


async def on_media(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Фото, скриншот или PDF — только в режиме агента.

    Боевой случай 13.12: график смен приходит картинкой, а агент
    отвечал «фото мне не прочитать». Старый разбор вложения не понимает —
    в старом режиме они, как и раньше, молча пропускаются.
    """
    msg = update.message
    if not msg or current_mode() != AGENT:
        return
    from agent.loop import MAX_ATTACHMENT_BYTES, is_ru, t

    if msg.photo:
        item, media_type = msg.photo[-1], "image/jpeg"     # последнее — самое крупное
    elif msg.document:
        item, media_type = msg.document, (msg.document.mime_type or "")
    else:
        return
    caption = (msg.caption or "").strip()
    log.info("вход: chat=%s вложение %s %s байт, подпись %r",
             msg.chat_id, media_type, item.file_size, caption)

    # Большой файл не скачиваем: модель его всё равно не примет.
    if item.file_size and item.file_size > MAX_ATTACHMENT_BYTES:
        await msg.reply_text(t("too_big", is_ru(caption) if caption else True))
        return

    await ctx.bot.send_chat_action(msg.chat_id, ChatAction.TYPING)
    try:
        tg_file = await item.get_file()
        data = bytes(await tg_file.download_as_bytearray())
        reply = await asyncio.to_thread(
            route_media, caption, msg.chat_id, msg.message_id,
            msg.from_user.id if msg.from_user else None, [(media_type, data)])
    except Exception:
        log.exception("сбой обработки вложения")
        await msg.reply_text("Что-то сломалось. Попробуй ещё раз.")
        await _refresh(ctx.bot, msg.chat_id, msg.from_user.id if msg.from_user else None)
        return
    if reply is None:
        return

    log.info("ответ: %r", reply.text.replace("\n", " | "))
    kb = reply.markup or (clarify_buttons(reply.options) if reply.options else None)
    sent = await send_long(msg.reply_text, reply.text, reply_markup=kb,
                           parse_mode="HTML" if reply.html else None)
    if reply.options:
        ctx.bot_data.setdefault("clarify", {})[(sent.chat_id, sent.message_id)] = {
            "original": caption, "options": reply.options}
    await _refresh(ctx.bot, msg.chat_id, msg.from_user.id if msg.from_user else None)


async def on_edited(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Отредактированное сообщение.

    Telegram присылает правку отдельным полем edited_message, а не
    message. Разбирать её как новую фразу нельзя: исходная задача уже
    в базе, и получился бы дубль. Найти и заменить ту задачу тоже
    непросто — связь message_id → task_id сейчас нигде не хранится.

    Поэтому честно говорим, что правка не учтена. Молчание хуже:
    человек думает, что бот перечитал текст и согласился.
    """
    msg = update.edited_message
    if not msg or not msg.text:
        return

    log.info("правка: chat=%s %r", msg.chat_id, msg.text)
    if current_mode() == AGENT:
        # Агент помнит разговор и сам исправит сделанное по старой
        # версии (боевой случай 14.12: на правку отвечал старый текст).
        reply = await asyncio.to_thread(
            route_message, f"(edited) {msg.text}", msg.chat_id, msg.message_id,
            msg.from_user.id if msg.from_user else None)
        await send_long(msg.reply_text, reply.text, reply_markup=reply.markup or (
            clarify_buttons(reply.options) if reply.options else None),
            parse_mode="HTML" if reply.html else None)
        await _refresh(ctx.bot, msg.chat_id, msg.from_user.id if msg.from_user else None)
        return
    await msg.reply_text(
        "Правку я не вижу — Telegram присылает её отдельно от сообщения.\n"
        "Напиши фразу заново, а старую задачу отмени."
    )


async def on_error(update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Ошибки самого Telegram-слоя: сеть, лимиты, битые апдейты."""
    log.error("ошибка Telegram", exc_info=ctx.error)


# ------------------------------------------------------------------
# Нажатия на кнопки
# ------------------------------------------------------------------

async def _safe_edit(coro) -> bool:
    """
    Правка сообщения, которая переживает «Message is not modified».

    Telegram считает ошибкой попытку заменить сообщение на точно такое
    же. Для нас это норма: перерисовка сводки после нажатия ✅ на уже
    закрытой задаче даёт тот же текст, и убрать клавиатуру, которой
    нет, — тоже.

    Ловилось так: два нажатия на один вариант переспроса с разницей
    в три секунды. Второе честно отвечало «уточнение устарело», потом
    падало на снятии несуществующей клавиатуры, а общий except пытался
    ответить второй раз на уже отвеченный запрос.

    Возвращает False, если правка была лишней. Остальные ошибки
    пробрасываются: глушить их скопом — верный способ спрятать
    настоящую поломку.
    """
    try:
        await coro
        return True
    except BadRequest as exc:
        if "not modified" in str(exc).lower():
            return False
        raise


async def _answer(query, text: str = "") -> None:
    """
    Ответ на нажатие, безопасный при повторе.

    Telegram разрешает отвечать на запрос один раз. Вторая попытка —
    из блока except, например — сама бросает исключение и уводит
    внимание от настоящей причины.
    """
    try:
        await query.answer(text)
    except BadRequest:
        pass


async def _rerender(query, chat_id: int, family_id: Optional[int] = None) -> None:
    """
    Перерисовывает сообщение, под которым нажали кнопку.

    Вместо отправки нового «Готово!» правим исходное: закрытая задача
    из него исчезает, кнопки обновляются. Чат остаётся читаемым, а
    сводка всегда показывает актуальное состояние.

    Какую сводку собрать, определяем по первому символу текста —
    хранить это отдельно негде: callback_data привязан к кнопке,
    а не к сообщению.
    """
    today = datetime.now(TZ).date()
    head = (query.message.text or "")[:2]

    # Only the family of this chat, in both modes. Before the fix only
    # the agent's morning/evening were filtered; the rest showed everyone.
    if family_id is None:
        family_id = await asyncio.to_thread(
            resolve_family, chat_id, query.from_user.id if query.from_user else None)
    if family_id is None:
        return

    if head.startswith("🌙"):
        text, kb = build_evening(today, family_id)
    elif head.startswith("☀"):
        text, kb = build_morning(today, family_id)
    elif head.startswith("📅"):
        text, kb = build_week(today, family_id)
    elif head.startswith("🗓"):
        text, kb = build_month(today, family_id)
    elif head.startswith("🧾"):
        text, kb = build_all(today, family_id)
    elif head.startswith("📌"):
        text, kb = build_backlog(today, family_id)
    elif head.startswith("📋"):
        text, kb = build_rules(family_id)
    elif head.startswith("🔁"):
        text, kb = build_daily(marked_habits(today, family_id), family_id)
    else:
        # Точечное напоминание или пинг на часть дня: задача закрыта,
        # перерисовывать нечего — убираем кнопки и помечаем сообщение.
        await _safe_edit(query.edit_message_text(
            (query.message.text_html or query.message.text) + "\n✅",
            parse_mode="HTML"))
        return

    await _safe_edit(
        query.edit_message_text(text, parse_mode="HTML", reply_markup=kb))
    if head.startswith(("☀", "🌙")):
        # A scheduled digest redrawn here: its stored keyboard must match,
        # or refresh_digests would later put back rows from the old copy.
        # No row for a «что сегодня» reply — the update changes nothing.
        # The message is already redrawn: a failure here must not turn
        # the press into «Что-то сломалось».
        from agent import store
        try:
            await asyncio.to_thread(store.set_digest_markup, family_id, chat_id,
                                    query.message.message_id, markup_rows(kb))
        except Exception:
            log.exception("сводка: сохранённая клавиатура не обновлена")


# Bot wording of permissions.edit_refusal() reasons.
REFUSAL_TEXT = {
    permissions.NOT_MEMBER: "Сначала напиши что-нибудь боту и выбери себя",
    permissions.OTHER_FAMILY: "Эти кнопки — для участников этой семьи",
    permissions.HABIT_NOT_FOUND: "Привычка не найдена",
    permissions.NO_HABIT_ACCESS: "Отмечать привычки тебе пока нельзя — попроси владельца семьи.",
    permissions.OTHERS_HABIT: "Чужую привычку отмечает только тот, кому можно менять дела.",
    permissions.NO_EDIT: "Менять дела тебе пока нельзя — попроси владельца семьи.",
}


def _edit_refusal(family_id: int, user_id: Optional[int],
                  habit_id: Optional[int] = None) -> Optional[str]:
    """
    Why this person may not press a task/rule button here, or None if they may.

    Agent mode: the presser must be a member of the chat's family (linked
    via «Кто ты?»); the rule itself lives in permissions.edit_refusal(),
    shared with the app API. Before the fix anyone who could see a summary
    could close, move or delete anything.

    Legacy mode keeps the old behaviour: the old bot never linked
    Telegram users to members, so there is nobody to check. The family
    check (task belongs to the chat's family) still applies.
    """
    if current_mode() != AGENT:
        return None
    from agent import store
    member = store.member_by_telegram(user_id) if user_id is not None else None
    reason = permissions.edit_refusal(member, family_id, habit_id)
    return REFUSAL_TEXT[reason] if reason else None


async def on_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data = query.data or ""
    log.info("кнопка: chat=%s %r", query.message.chat_id, data)

    try:
        if data == "noop":
            # Кнопка-заголовок в меню переноса: нужна только чтобы
            # показать, какую задачу переносим. Нажатие ничего не меняет,
            # но ответить обязательно — иначе висят «часики».
            await query.answer()
            return

        if data == "back":
            # Возврат из меню переноса: восстанавливаем обычные кнопки
            await _rerender(query, query.message.chat_id)
            await query.answer()
            return

        action, _, rest = data.partition(":")

        if action == "cl":
            # By chat and message: two groups of different families can
            # have messages with the same number (review 24.12, finding 9).
            pending = ctx.bot_data.get("clarify", {}).pop(
                (query.message.chat_id, query.message.message_id), None)
            if not pending:
                await _answer(query, "Уточнение устарело, повтори фразу")
                await _safe_edit(
                    query.edit_message_reply_markup(reply_markup=None))
                return
            choice = pending["options"][int(rest)]
            await query.answer(choice[:60])

            # Сначала проверяем вариант по таблице команд. «Посмотреть
            # список дел» — это запрос на чтение, и склеивать его
            # с исходной фразой нельзя: парсер снова не поймёт и снова
            # предложит тот же переспрос.
            family_id = await asyncio.to_thread(
                resolve_family, query.message.chat_id, query.from_user.id)
            reply = await asyncio.to_thread(try_command, choice, family_id)

            if reply is None and current_mode() == AGENT:
                # Агент помнит разговор: ему достаточно самого ответа
                # («21:00»), склеивать с исходной фразой не нужно.
                reply = await asyncio.to_thread(
                    route_message, choice, query.message.chat_id, None,
                    query.from_user.id)

            if reply is None:
                # Обычный случай: вариант уточняет исходную фразу
                # («09:00» к «пилатес в 9»). Склеиваем и разбираем.
                # Формат с отдельной строкой «Уточнение:», а не через
                # тире. Тире между числами парсер читал как диапазон:
                # «пилатес в 9 — 21:00» превращалось в 09:00–21:00.
                combined = f"{pending['original']}\nУточнение: {choice}"
                reply = await asyncio.to_thread(
                    route_message, combined, query.message.chat_id, None,
                    query.from_user.id)

            await _safe_edit(
                query.edit_message_text(f"{query.message.text}\n\n→ {choice}"))
            # Агент может переспросить ещё раз («сегодня или завтра?») —
            # тогда снова кнопки. Старый разбор так не делает, у него
            # поведение прежнее.
            again = reply.options if current_mode() == AGENT else None
            chat = query.message.chat_id
            sent = await send_long(
                lambda t, **kw: ctx.bot.send_message(chat, t, **kw), reply.text,
                reply_markup=reply.markup or (clarify_buttons(again) if again else None),
                parse_mode="HTML" if reply.html else None)
            if again:
                ctx.bot_data.setdefault("clarify", {})[(sent.chat_id, sent.message_id)] = {
                    "original": choice, "options": again}
            await _refresh(ctx.bot, chat, query.from_user.id)
            return

        if action == "act":
            # ✅ / ✖ под ответом агента. Выполняет код, а не модель.
            from agent.loop import on_confirm
            aid, _, yn = rest.partition(":")
            note, ok = await asyncio.to_thread(
                on_confirm, query.message.chat_id, query.from_user.id,
                int(aid), yn == "y", query.message.text or "")
            await _answer(query, note[:180])
            # Убираем только ряд этого подтверждения: под одним ответом
            # их бывает несколько.
            kb = query.message.reply_markup
            rows = [row for row in (kb.inline_keyboard if kb else [])
                    if not any((b.callback_data or "").startswith(f"act:{aid}:")
                               for b in row)]
            await _safe_edit(query.edit_message_text(
                f"{query.message.text_html}\n\n{escape(note)}", parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(rows) if rows else None))
            await _refresh(ctx.bot, query.message.chat_id, query.from_user.id)
            return

        if action == "iam":
            # «Кто ты?» — человек выбрал себя из списка семьи.
            # Not in a closed family's chat (DELETE /family): a quiet answer,
            # no new text in the bot (review 24.12).
            import db as _db
            if await asyncio.to_thread(_db.family_by_chat, query.message.chat_id) is None:
                await _answer(query)
                return
            from agent.loop import is_ru, on_pick_member
            note = await asyncio.to_thread(
                on_pick_member, query.message.chat_id, query.from_user.id,
                int(rest), is_ru(query.message.text or ""))
            await _answer(query, note[:180])
            await _safe_edit(query.edit_message_text(note))
            return

        if action not in FAMILY_BUTTONS:
            await query.answer("Не понял кнопку")
            return

        # Family isolation: the family is the chat's, resolved once here.
        # Every change below is filtered by it in SQL, so a task or rule
        # id of another family finds nothing and changes nothing.
        chat = query.message.chat_id
        family_id = await asyncio.to_thread(resolve_family, chat, query.from_user.id)
        if family_id is None:
            await _answer(query, NO_FAMILY)
            return
        refusal = await asyncio.to_thread(
            _edit_refusal, family_id, query.from_user.id,
            int(rest) if action == "hmark" else None)
        if refusal:
            await _answer(query, refusal)
            return

        if action == "done":
            task = await asyncio.to_thread(complete_task, int(rest), family_id=family_id)
            await query.answer("Закрыто" if task else "Уже закрыто")
            await _rerender(query, chat, family_id)
            await _refresh(ctx.bot, chat, query.from_user.id, family_id)

        elif action == "post":
            # Первый уровень: показываем варианты, текст не трогаем.
            # Задачу подтягиваем, чтобы меню назвало её: под месячной
            # сводкой иначе не видно, к чему относится «Завтра».
            task = await asyncio.to_thread(get_task, int(rest), family_id=family_id)
            if task is None:
                await query.answer("Задача не найдена")
                return
            await _safe_edit(query.edit_message_reply_markup(
                reply_markup=postpone_options(int(rest), task)))
            await query.answer()

        elif action == "pto":
            tid, _, when = rest.partition(":")
            if when == "x":
                new_date = None      # убрать дату → отдельные дела
            else:
                new_date = datetime.now(TZ).date() + timedelta(days=int(when))
            task = await asyncio.to_thread(reschedule_task, int(tid), new_date,
                                           family_id=family_id)
            await query.answer("Перенесено" if task else "Задача не найдена")
            await _rerender(query, chat, family_id)
            await _refresh(ctx.bot, chat, query.from_user.id, family_id)

        elif action == "cancel":
            task = await asyncio.to_thread(cancel_task, int(rest), family_id=family_id)
            await query.answer("Отменено" if task else "Задача не найдена")
            await _rerender(query, chat, family_id)
            await _refresh(ctx.bot, chat, query.from_user.id, family_id)

        elif action == "hmark":
            # Отметка привычки. Пишется в habit_marks и больше никуда:
            # статус привычки не меняется, напоминания и сводки её
            # не видят. Подробности в миграции 003.
            today = datetime.now(TZ).date()
            on = await asyncio.to_thread(toggle_habit_mark, int(rest), today,
                                         family_id=family_id)
            if on is None:
                await _answer(query, "Привычка не найдена")
                return
            marked = await asyncio.to_thread(marked_habits, today, family_id)
            text, kb = await asyncio.to_thread(build_daily, marked, family_id)
            await _safe_edit(query.edit_message_text(
                text, parse_mode="HTML", reply_markup=kb))
            await _answer(query, "Отмечено" if on else "Снято")

        # --- правила недели ---
        #
        # Пауза и удаление обе убирают незакрытые экземпляры от сегодня:
        # иначе правило перестало действовать, а задачи на эту неделю
        # остались бы висеть, и человек не понял бы, почему.
        #
        # Прошедшие экземпляры не трогаются ни в одном случае. Это
        # история: «домашка была в среду и сделана» остаётся правдой,
        # даже если расписание потом отменили.
        elif action == "tpl_off":
            tpl = await asyncio.to_thread(pause_template, int(rest), family_id=family_id)
            if tpl:
                await asyncio.to_thread(drop_future_instances, int(rest),
                                        datetime.now(TZ).date(), family_id=family_id)
            await query.answer("На паузе" if tpl else "Уже на паузе")
            await _rerender(query, chat, family_id)

        elif action == "tpl_on":
            tpl = await asyncio.to_thread(resume_template, int(rest), family_id=family_id)
            # Задачи создаст развёртка при ближайшем прогоне; ждать
            # 03:30 незачем, человек только что вернул правило.
            if tpl:
                await asyncio.to_thread(expand_templates,
                                        datetime.now(TZ).date())
            await query.answer("Вернул" if tpl else "Уже действует")
            await _rerender(query, chat, family_id)

        elif action == "tpl_del":
            await asyncio.to_thread(drop_future_instances, int(rest),
                                    datetime.now(TZ).date(), family_id=family_id)
            tpl = await asyncio.to_thread(delete_template, int(rest), family_id=family_id)
            await query.answer("Удалено" if tpl else "Правило не найдено")
            await _rerender(query, chat, family_id)

    except Exception:
        log.exception("сбой обработки кнопки")
        # answer() обязателен: без него у человека висит «часики» на кнопке
        # до таймаута, и кажется, что бот завис.
        await _answer(query, "Что-то сломалось")
        # The task may have changed before the failure (e.g. in _rerender).
        await _refresh(ctx.bot, query.message.chat_id,
                       query.from_user.id if query.from_user else None)


# ------------------------------------------------------------------

def link_env_chat(chat_id: int) -> Optional[int]:
    """
    The group from .env is the main chat of one family. Returns that family.

    Linked in BOTH modes now: legacy mode also finds the family by chat
    (family isolation), and before the fix the link existed only in agent
    mode. An already linked chat is never moved to another family.

    Which family: AGENT_FAMILY_ID if set. Without it, family 1 — the only
    family that existed before families were added (migration 004). This
    default is explicit and logged, so family 1 keeps working after deploy
    with no .env change; it is listed in docs/family-isolation-plan.md.
    """
    from agent import store
    linked = store.family_by_chat(chat_id)
    if linked is not None:
        return linked
    raw = os.environ.get("AGENT_FAMILY_ID")
    if raw is None:
        log.warning("chat %s is not linked to a family; AGENT_FAMILY_ID not set — "
                    "linking it to family 1 (the original family)", chat_id)
        raw = "1"
    fid = int(raw)
    if store.family(fid) is None:
        log.error("family %s does not exist — chat %s left unlinked, it will be refused",
                  fid, chat_id)
        return None
    store.link_chat(chat_id, fid, is_main=True)
    return store.family_by_chat(chat_id)


def main() -> None:
    prod = "--prod" in sys.argv
    var = "TELEGRAM_TOKEN_PROD" if prod else "TELEGRAM_TOKEN_DEV"
    token = os.environ.get(var)

    if not token or token.startswith("..."):
        sys.exit(
            f"Нет {var}.\n"
            f"Добавь в {ROOT / '.env'} строку:\n"
            f"  {var}=токен_от_BotFather"
        )

    log.info("запуск: %s", "РАБОЧИЙ бот" if prod else "тестовый бот")

    app = Application.builder().token(token).build()

    # Планировщик знает, куда слать сводки, только из настроек: в 08:00
    # никто боту не пишет, и взять chat_id из входящего сообщения неоткуда.
    chat_var = "TELEGRAM_CHAT_ID_PROD" if prod else "TELEGRAM_CHAT_ID_DEV"
    chat_id = os.environ.get(chat_var)
    if chat_id:
        link_env_chat(int(chat_id))
    if chat_id:
        register_jobs(app, int(chat_id))
    else:
        log.warning("нет %s — расписание не запущено, "
                    "бот только отвечает на сообщения", chat_var)

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("chatid", cmd_chatid))
    app.add_handler(CommandHandler("ping", cmd_ping))
    # ~filters.COMMAND — всё, что не команда. Иначе обработчик перехватит
    # и /start тоже, и парсер получит «/start» как текст задачи.
    #
    # UpdateType здесь обязателен. Без него первый обработчик забирает
    # и правки тоже: MessageHandler смотрит на effective_message, куда
    # попадает и edited_message. Дальше on_message читает update.message,
    # получает None и молча выходит — ровно то поведение, из-за которого
    # правки выглядели проигнорированными.
    app.add_handler(MessageHandler(
        filters.UpdateType.MESSAGE & filters.TEXT & ~filters.COMMAND,
        on_message))
    app.add_handler(MessageHandler(
        filters.UpdateType.EDITED_MESSAGE & filters.TEXT & ~filters.COMMAND,
        on_edited))
    # Фото и файлы (график смен картинкой или PDF) — агенту.
    app.add_handler(MessageHandler(
        filters.UpdateType.MESSAGE & (filters.PHOTO | filters.Document.IMAGE
                                      | filters.Document.PDF),
        on_media))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_error_handler(on_error)

    log.info("слушаю сообщения, Ctrl+C для остановки")

    # Long polling: бот сам опрашивает Telegram. Публичный HTTPS-адрес
    # не нужен, поэтому работает с ноутбука без ngrok и деплоя.
    # drop_pending_updates — не разгребать то, что накопилось, пока бот
    # лежал. Иначе после паузы в чат прилетит пачка ответов на старое.
    app.run_polling(allowed_updates=Update.ALL_TYPES,
                    drop_pending_updates=True)


if __name__ == "__main__":
    main()
