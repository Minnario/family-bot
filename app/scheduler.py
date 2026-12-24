"""
Планировщик Family Assistant.

Решает ТОЛЬКО когда и что отправить. Никакого LLM: расписание —
детерминированная работа, и модель здесь не нужна ни для выбора
момента, ни для формулировок. Модель разбирает язык на входе,
планировщик считает время на выходе.

Каждую функцию можно запустить руками, не дожидаясь 08:00:

    python3 app/scheduler.py morning
    python3 app/scheduler.py evening
    python3 app/scheduler.py timed
    python3 app/scheduler.py daypart evening
    python3 app/scheduler.py expand
"""

import asyncio
import logging
import os
import sys
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).parent))

from db import (EXPAND_DAYS, expand_templates, family_by_chat, record_reminder,
                reminder_sent, tasks_daypart_now, tasks_timed_today)
from ui import (DAYPART_HEADING, build_evening, build_morning, build_reminder,
                markup_rows, name_prefix, prune_task_rows, row_task_id, rows_markup)
from parser import TZ

ROOT = Path(__file__).parent.parent
load_dotenv(ROOT / ".env")

log = logging.getLogger("scheduler")

# ------------------------------------------------------------------
# Настройки времени — те, что зафиксировали при проектировании
# ------------------------------------------------------------------

DIGEST_MORNING = time(8, 0)
DIGEST_EVENING = time(21, 0)

# Развёртка правил недели в задачи. Ночью, до утренней сводки:
# к 08:00 задачи на сегодня уже должны существовать.
EXPAND_AT = time(3, 30)

# Горизонт развёртки EXPAND_DAYS берётся из db.py: разворачивает не
# только это задание, но и handle.py при создании правила.

# Вне этого окна бот молчит. Задача с напоминанием на 23:30 останется
# в базе и попадёт в сводку, но ночного пинга не будет.
QUIET_FROM = time(23, 0)
QUIET_TO = time(6, 0)

# Начало частей дня. Утро не пингуем отдельно: в 08:00 уходит сводка,
# которая эти задачи и так показывает — второе сообщение было бы шумом.
DAYPART_START = {"afternoon": time(12, 0), "evening": time(17, 0)}

# ------------------------------------------------------------------
# Лестница напоминаний
# ------------------------------------------------------------------
#
# Четыре ступени на задачу: за час, за полчаса, за десять минут
# и в момент начала. Порядок от дальней к ближней — due_stage() идёт
# по списку сверху вниз и останавливается на первом совпадении.
#
# Второй элемент пары — значение reminder_kind в базе. Виды разные
# намеренно: защита от дублей стоит на ключе (task_id, kind, sent_date),
# и под общим 'timed' вторая ступень дня не прошла бы.
REMINDER_LADDER = [
    (60, "lead_60"),
    (30, "lead_30"),
    (10, "lead_10"),
    (0,  "start"),
]

# Как часто планировщик проверяет задачи, в секундах. Было 300.
# При пятиминутном опросе ступень пришлось бы ловить окном той же
# ширины, и «через 30 минут» уезжало бы на пять минут в любую сторону.
# Запрос индексированный и лёгкий, минута обходится дёшево.
POLL_INTERVAL = 60

# Ширина окна ступени в минутах. Попасть ровно в 60.000 невозможно,
# поэтому ступень 60 ловится при остатке от 58 до 60 включительно.
# Две минуты при опросе раз в минуту гарантируют, что окно не проскочит
# между проверками. Повтор внутри окна отсекает reminder_sent().
STAGE_WINDOW = 2


def is_quiet(now: datetime) -> bool:
    """Ночное окно пересекает полночь, поэтому проверка через ИЛИ."""
    t = now.time()
    return t >= QUIET_FROM or t < QUIET_TO


# ------------------------------------------------------------------
# Сводки
# ------------------------------------------------------------------

async def morning_digest(bot, chat_id: int, now: Optional[datetime] = None) -> None:
    """
    Одно сообщение со всем, что нужно знать про день.

    Вместо семи отдельных пингов — сводка. Если каждая задача станет
    отдельным сообщением, группу отключат в первую же неделю.
    """
    now = now or datetime.now(TZ)
    fid = family_by_chat(chat_id)
    if fid is None:
        log.error("утренняя сводка: чат %s не привязан к семье — не отправлена", chat_id)
        return
    text, kb = build_morning(now.date(), fid)
    msg = await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=kb)
    _remember_digest(fid, "morning", now.date(), chat_id, msg, kb)
    log.info("утренняя сводка отправлена")


async def evening_digest(bot, chat_id: int, now: Optional[datetime] = None) -> None:
    """
    Что осталось незакрытым. Кнопки те же, что в утренней сводке:
    вечером можно закрыть или перенести прямо отсюда.
    """
    now = now or datetime.now(TZ)
    fid = family_by_chat(chat_id)
    if fid is None:
        log.error("вечерняя сверка: чат %s не привязан к семье — не отправлена", chat_id)
        return
    text, kb = build_evening(now.date(), fid)
    msg = await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=kb)
    _remember_digest(fid, "evening", now.date(), chat_id, msg, kb)
    log.info("вечерняя сверка отправлена")


# Сколько минут после назначенного времени сводку ещё можно отправить.
# Бот перезапускался в 08:03 — утренняя всё равно придёт. В 11:00 —
# уже нет: сводка «на сегодня» к обеду только мешает.
DIGEST_GRACE_MIN = 10


async def family_digests(bot, now_utc: Optional[datetime] = None) -> int:
    """
    Сводки семей по их собственному времени (режим агента).

    Время у каждой семьи своё и меняется фразой («утреннюю в 7:30»),
    поэтому вместо двух фиксированных заданий — проверка раз в минуту.
    От повтора защищает digest_log: отметка ставится до отправки.
    """
    from zoneinfo import ZoneInfo
    from agent import store

    sent = 0
    for fam in store.main_chats():
        if fam.get("closed_at"):
            continue                      # closed (DELETE /family): silent
        # One family's error (bad data, Telegram refusing its chat) must
        # not stop the others: before, an exception ended the whole loop.
        try:
            sent += await _family_digest(bot, fam, now_utc)
        except Exception:
            log.exception("сводка семьи %s не отправлена", fam["id"])
    return sent


async def _family_digest(bot, fam: Dict[str, Any], now_utc: Optional[datetime]) -> int:
    from zoneinfo import ZoneInfo
    from agent import store

    sent = 0
    tz = ZoneInfo(fam["timezone"])
    now = (now_utc.astimezone(tz) if now_utc else datetime.now(tz))
    minutes = now.hour * 60 + now.minute
    for kind, at, build in (("morning", fam["morning_digest"], build_morning),
                            ("evening", fam["evening_digest"], build_evening)):
        if at is None:
            continue                      # сводка выключена
        start = at.hour * 60 + at.minute
        if not start <= minutes < start + DIGEST_GRACE_MIN:
            continue
        if not store.claim_digest(fam["id"], kind, now.date()):
            continue
        text, kb = build(now.date(), fam["id"])
        msg = await bot.send_message(fam["chat_id"], text, parse_mode="HTML", reply_markup=kb)
        _remember_digest(fam["id"], kind, now.date(), fam["chat_id"], msg, kb)
        log.info("сводка %s семье %s отправлена", kind, fam["id"])
        sent += 1
    return sent


def _remember_digest(fid: int, kind: str, day: date, chat_id: int, msg, kb) -> None:
    """
    Keep the digest's message id and keyboard for refresh_digests.

    The digest is already sent: a failure here must not look like a
    failed send, so it is only logged.
    """
    from agent import store
    try:
        store.save_digest_message(fid, kind, day, chat_id, msg.message_id, markup_rows(kb))
    except Exception:
        log.exception("сводка %s семьи %s: не сохранён message_id", kind, fid)


def family_today(fid: int) -> date:
    """Today in the family's own timezone (TZ if it has none)."""
    from zoneinfo import ZoneInfo
    from agent import store
    fam = store.family(fid)
    tz = ZoneInfo(fam["timezone"]) if fam and fam.get("timezone") else TZ
    return datetime.now(tz).date()


async def refresh_digests(bot, family_id: int, day: Optional[date] = None) -> int:
    """
    Remove rows of changed tasks from today's morning/evening digests.

    Owner, 20.12: ✅/⏰ redrew only the message where they were pressed;
    a task closed from a reminder or by the agent kept its buttons in the
    digest, and a second press said "Уже закрыто". Called after every
    button and every routed message: the task state in the database is
    the truth, whichever path changed it.

    Only reply_markup changes: the digest text stays as sent. A message
    Telegram will not edit (deleted, older than 48 h) is skipped quietly.
    Returns how many digests got a new keyboard.
    """
    from telegram.error import BadRequest, Forbidden, TelegramError
    from agent import store

    day = day or await asyncio.to_thread(family_today, family_id)
    msgs = await asyncio.to_thread(store.digest_messages, family_id, day)
    ids = sorted({tid for m in msgs for row in m["markup"]
                  for tid in [row_task_id(row)] if tid is not None})
    if not ids:
        return 0
    states = await asyncio.to_thread(store.task_states, family_id, ids)
    edited = 0
    for m in msgs:
        rows = prune_task_rows(m["markup"], states, day)
        if rows == m["markup"]:
            continue
        try:
            await bot.edit_message_reply_markup(chat_id=m["chat_id"], message_id=m["message_id"],
                                                reply_markup=rows_markup(rows))
            edited += 1
        except (BadRequest, Forbidden) as exc:
            # Permanent: deleted, too old, bot removed. Nothing to retry.
            log.info("сводка %s семьи %s не обновлена: %s", m["kind"], family_id, exc)
        except TelegramError as exc:
            # Timeout, network, flood limit: keep the old copy, so the
            # next refresh sees the difference and tries again.
            log.warning("сводка %s семьи %s: Telegram не ответил: %s", m["kind"], family_id, exc)
            continue
        await asyncio.to_thread(store.set_digest_markup, family_id,
                                m["chat_id"], m["message_id"], rows, m["markup"])
    return edited


async def family_reminders(bot, now_utc: Optional[datetime] = None) -> int:
    """
    Напоминания режима агента: по настройкам людей и тихим часам семьи.

    15.12 Вова: дело с одним временем — за час, за 10 минут и в момент
    начала; дело с промежутком и смена — только за час; свои настройки
    человека важнее (agent/reminders.py). В тихие часы семьи (у Вовы
    23:00–07:00) — ни одного сообщения; дневной сон ребёнка тихими
    часами не считается — он не правило семьи, а дело.
    """
    from agent import store

    sent = 0
    for fam in store.main_chats():
        if fam.get("closed_at"):
            continue                      # closed (DELETE /family): silent
        # Each family separately: an error in one must not stop the others.
        try:
            sent += await _family_reminders_one(bot, fam, now_utc)
        except Exception:
            log.exception("напоминания семьи %s не отправлены", fam["id"])
    return sent


def _family_now(fam: Dict[str, Any], now_utc: Optional[datetime]) -> datetime:
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(fam["timezone"])
    return now_utc.astimezone(tz) if now_utc else datetime.now(tz)


def _family_quiet(fid: int, minute: float) -> bool:
    """Inside this family's own quiet hours (its rule, else the default); see quiet.py."""
    import quiet
    return quiet.is_quiet(fid, minute)


async def _family_reminders_one(bot, fam: Dict[str, Any], now_utc: Optional[datetime]) -> int:
    import calendar_view as cal
    from agent import reminders as R
    from agent import store
    from agent.timecalc import to_min
    from db import tasks_timed_on

    sent = 0
    now = _family_now(fam, now_utc)
    day, minute = now.date(), now.hour * 60 + now.minute + now.second / 60
    if _family_quiet(fam["id"], minute):
        return 0
    prefs = store.reminder_prefs(fam["id"])
    chat = fam["chat_id"]
    for t in await asyncio.to_thread(tasks_timed_on, day, fam["id"]):
        leads = R.leads_for_task(prefs, t)
        lead = R.due_lead(to_min(t["time_start"]) - minute, leads)
        if lead is None:
            continue
        kind = R.kind_name(lead)
        if reminder_sent(t["id"], kind, day):
            continue
        text, kb = build_reminder(t, kind)
        # One refused send must not stop the family's other reminders
        # (review 24.12, finding 15): logged, the next task goes on. Not
        # recorded, so the stage is tried again while its window lasts.
        try:
            msg = await bot.send_message(chat, text, parse_mode="HTML", reply_markup=kb)
        except Exception:
            log.exception("напоминание %s по задаче #%s не отправлено", kind, t["id"])
            continue
        record_reminder(t["id"], chat, msg.message_id, kind, day)
        sent += 1
        log.info("напоминание %s по задаче #%s", kind, t["id"])

    # Смены, школа, «занят» — по настройке для промежутков (по
    # умолчанию за час). Школа детей — тоже: родителям выходить.
    for b in cal.blocks_on(day, cal.blocks_for_range(day, day, fam["id"])):
        leads = R.leads_for(prefs, b["member_id"], "range")
        lead = R.due_lead(to_min(b["time_start"]) - minute, leads)
        if lead is None:
            continue
        kind = R.kind_name(lead)
        if store.block_reminder_sent(b["id"], kind, day):
            continue
        text = f"{R.label(kind)}: {cal.block_line(b)}"
        try:
            msg = await bot.send_message(chat, text, parse_mode="HTML")
        except Exception:
            log.exception("напоминание %s по смене #%s не отправлено", kind, b["id"])
            continue
        store.record_block_reminder(b["id"], kind, day, chat, msg.message_id)
        sent += 1
        log.info("напоминание %s по смене #%s", kind, b["id"])
    return sent


# ------------------------------------------------------------------
# Точечные напоминания
# ------------------------------------------------------------------

def due_stage(left_min: float) -> Optional[str]:
    """
    Какая ступень наступила при таком остатке до начала, в минутах.

    Возвращает вид напоминания или None, если сейчас ни одна ступень
    не подошла. Остаток отрицательный означает, что событие уже началось:
    ступень 'start' ловится в окне от 0 до −2 минут.

    Окно, а не точка: попасть ровно в 60.000 невозможно, поэтому ступень
    60 срабатывает при остатке от 58 до 60 включительно.

    Если бот был выключен и окно ступени прошло — она не сработает
    вовсе. Это осознанно: написать «через час» за сорок минут до начала
    хуже, чем промолчать, а следующая ступень всё равно придёт.
    """
    for offset, kind in REMINDER_LADDER:
        if offset - STAGE_WINDOW < left_min <= offset:
            return kind
    return None


async def timed_reminders(bot, chat_id: int, now: Optional[datetime] = None) -> int:
    """
    Задачи с конкретным временем — четыре ступени на каждую.

    Запускается раз в POLL_INTERVAL секунд, перебирает все задачи дня
    и для каждой считает, какая ступень подошла. reminder_sent()
    обязателен: окно ступени шире шага опроса, задача попадёт в него
    дважды.

    Кнопки приходят только с последней ступенью — это решает
    build_reminder(), здесь клавиатура просто передаётся дальше
    и может быть None.
    """
    now = now or datetime.now(TZ)
    if is_quiet(now):
        return 0
    fid = family_by_chat(chat_id)
    if fid is None:
        log.error("напоминания: чат %s не привязан к семье — не отправлены", chat_id)
        return 0

    sent = 0
    for t in tasks_timed_today(now, fid):
        left = (datetime.combine(now.date(), t["time_start"]) -
                datetime.combine(now.date(), now.time()))
        stage = due_stage(left.total_seconds() / 60)
        if stage is None:
            continue
        if reminder_sent(t["id"], stage, now.date()):
            continue

        text, kb = build_reminder(t, stage)
        msg = await bot.send_message(chat_id, text, parse_mode="HTML",
                                     reply_markup=kb)
        # Запись ПОСЛЕ успешной отправки: если сделать раньше и отправка
        # упадёт, напоминание потеряется молча.
        record_reminder(t["id"], chat_id, msg.message_id, stage, now.date())
        sent += 1
        log.info("напоминание %s по задаче #%s", stage, t["id"])

    return sent


async def daypart_reminders(bot, chat_id: int, daypart_name: str,
                            now: Optional[datetime] = None) -> int:
    """Один пинг в начале части дня для задач без точного времени.

    Legacy mode: tasks of the family of chat_id only. Agent mode uses
    family_dayparts() instead: every family to its own chat."""
    now = now or datetime.now(TZ)
    if is_quiet(now):
        return 0
    fid = family_by_chat(chat_id)
    if fid is None:
        log.error("пинг на %s: чат %s не привязан к семье — не отправлен",
                  daypart_name, chat_id)
        return 0
    return await _daypart_ping(bot, chat_id, daypart_name, now, fid)


async def _daypart_ping(bot, chat_id: int, daypart_name: str, now: datetime,
                        fid: int) -> int:
    tasks = [t for t in tasks_daypart_now(now, daypart_name, fid)
             if not reminder_sent(t["id"], "timed", now.date())]
    if not tasks:
        return 0

    from ui import task_buttons
    from html import escape

    label = DAYPART_HEADING.get(daypart_name, daypart_name)
    lines = [f"⏰ На {label}:"] + [
        f"  {name_prefix(t)}{escape(t['title'])}" for t in tasks]

    msg = await bot.send_message(chat_id, "\n".join(lines),
                                 parse_mode="HTML",
                                 reply_markup=task_buttons(tasks))
    for t in tasks:
        record_reminder(t["id"], chat_id, msg.message_id, "timed", now.date())

    log.info("напоминание на %s: %d задач", label, len(tasks))
    return len(tasks)


async def family_dayparts(bot, now_utc: Optional[datetime] = None) -> int:
    """
    Daypart pings in agent mode: each family to its own main chat, at the
    start of the part of day in the family's own time zone, never in its
    quiet hours. Before, one job sent every family's tasks to the .env chat.

    Checked every minute; the ping goes in the first DIGEST_GRACE_MIN
    minutes of the part of day. reminder_sent() stops repeats.
    """
    from agent import store

    sent = 0
    for fam in store.main_chats():
        if fam.get("closed_at"):
            continue                      # closed (DELETE /family): silent
        try:
            now = _family_now(fam, now_utc)
            minutes = now.hour * 60 + now.minute
            for name, start in DAYPART_START.items():
                begin = start.hour * 60 + start.minute
                if not begin <= minutes < begin + DIGEST_GRACE_MIN:
                    continue
                if _family_quiet(fam["id"], minutes):
                    continue
                sent += await _daypart_ping(bot, fam["chat_id"], name, now, fam["id"])
        except Exception:
            log.exception("пинг на часть дня семье %s не отправлен", fam["id"])
    return sent


async def expand_week_templates(bot=None, now: Optional[datetime] = None) -> int:
    """
    Разворачивает правила недели в задачи. Возвращает число созданных.

    В чат ничего не пишет: человек узнаёт о задачах из сводки, а не из
    служебного сообщения. Аргумент bot принимается только ради
    однообразия с остальными заданиями.

    Запускается ночью и ещё раз при старте бота. Второе важнее: если
    процесс простоял сутки, к утренней сводке задачи на сегодня должны
    появиться, не дожидаясь 03:30. Повторный вызов безвреден —
    expand_templates() идемпотентна.
    """
    now = now or datetime.now(TZ)
    created = await asyncio.to_thread(expand_templates, now.date(), EXPAND_DAYS)
    if created:
        log.info("развёртка правил: создано задач %d", created)
    return created


# ------------------------------------------------------------------
# Регистрация в боте
# ------------------------------------------------------------------

def register_jobs(app, chat_id: int) -> None:
    """
    Вешает задания на JobQueue из python-telegram-bot.

    JobQueue живёт внутри процесса бота — отдельный системный cron не
    нужен. Обратная сторона: упал процесс, встали и напоминания.
    Поэтому на сервере нужен systemd, который поднимает его обратно.

    Времена передаются с tzinfo, иначе JobQueue возьмёт время сервера.
    На Oracle это UTC, и летом сводка ушла бы на час раньше.
    """
    jq = app.job_queue

    # JobQueue поставляется отдельным дополнением к python-telegram-bot.
    # Без него app.job_queue равен None, и обращение к нему валит бота
    # стектрейсом про NoneType. Проверяем явно и говорим, что делать.
    if jq is None:
        log.error("JobQueue не установлен — расписание не запущено.\n"
                  '  Поставь: pip3 install "python-telegram-bot[job-queue]"\n'
                  "  Бот продолжит отвечать на сообщения, но сводок не будет.")
        return

    from agent.config import AGENT, current_mode
    agent_mode = current_mode() == AGENT

    if agent_mode:
        # Время сводок — из настроек семьи (families), не из констант.
        jq.run_repeating(lambda ctx: family_digests(ctx.bot),
                         interval=POLL_INTERVAL, first=20, name="digests")
    else:
        jq.run_daily(lambda ctx: morning_digest(ctx.bot, chat_id),
                     time=DIGEST_MORNING.replace(tzinfo=TZ), name="morning")

        jq.run_daily(lambda ctx: evening_digest(ctx.bot, chat_id),
                     time=DIGEST_EVENING.replace(tzinfo=TZ), name="evening")

    if agent_mode:
        # По настройкам людей и тихим часам семьи (family_reminders).
        jq.run_repeating(lambda ctx: family_reminders(ctx.bot),
                         interval=POLL_INTERVAL, first=30, name="timed")
    else:
        jq.run_repeating(lambda ctx: timed_reminders(ctx.bot, chat_id),
                         interval=POLL_INTERVAL, first=30, name="timed")

    jq.run_daily(lambda ctx: expand_week_templates(ctx.bot),
                 time=EXPAND_AT.replace(tzinfo=TZ), name="expand")

    # Разово через 10 секунд после старта. Если бот простоял сутки,
    # ждать 03:30 нельзя: задачи на сегодня нужны уже сейчас.
    jq.run_once(lambda ctx: expand_week_templates(ctx.bot), when=10,
                name="expand_now")

    if agent_mode:
        # Every family to its own chat, in its own time zone and quiet hours.
        jq.run_repeating(lambda ctx: family_dayparts(ctx.bot),
                         interval=POLL_INTERVAL, first=40, name="dayparts")
    else:
        for name, start in DAYPART_START.items():
            jq.run_daily(
                lambda ctx, n=name: daypart_reminders(ctx.bot, chat_id, n),
                time=start.replace(tzinfo=TZ), name=f"daypart_{name}")

    log.info("расписание: сводки %s, проверка задач каждые %d сек, "
             "напоминания: %s, развёртка правил в %s на %d дней",
             "по настройкам семьи" if agent_mode else
             f"{DIGEST_MORNING.strftime('%H:%M')} и {DIGEST_EVENING.strftime('%H:%M')}",
             POLL_INTERVAL,
             "по настройкам людей (по умолчанию 60, 10, 0; промежутки и смены 60)"
             if agent_mode else ", ".join(str(o) for o, _ in REMINDER_LADDER),
             EXPAND_AT.strftime("%H:%M"), EXPAND_DAYS)


# ------------------------------------------------------------------
# Ручной запуск
# ------------------------------------------------------------------

async def _main() -> None:
    from telegram import Bot

    if len(sys.argv) < 2:
        sys.exit("Использование: python3 app/scheduler.py "
                 "morning|evening|timed|expand|daypart <утро|день|вечер>")

    token = os.environ.get("TELEGRAM_TOKEN_DEV")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID_DEV")
    if not token or not chat_id:
        sys.exit("Нужны TELEGRAM_TOKEN_DEV и TELEGRAM_CHAT_ID_DEV в .env")

    bot = Bot(token)
    chat_id = int(chat_id)
    cmd = sys.argv[1]

    if cmd == "morning":
        await morning_digest(bot, chat_id)
    elif cmd == "evening":
        await evening_digest(bot, chat_id)
    elif cmd == "timed":
        n = await timed_reminders(bot, chat_id)
        print(f"отправлено: {n}")
    elif cmd == "expand":
        n = await expand_week_templates()
        print(f"создано задач: {n}")
    elif cmd == "daypart":
        dp = sys.argv[2] if len(sys.argv) > 2 else "evening"
        n = await daypart_reminders(bot, chat_id, dp)
        print(f"отправлено задач: {n}")
    else:
        sys.exit(f"неизвестная команда: {cmd}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)-7s %(message)s")
    # httpx логирует полный URL запроса, а токен бота — часть этого URL.
    # Без этой строки токен попадает в вывод терминала и в файлы логов
    # на сервере. Ровно так он и утёк на скриншоте.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(_main())
