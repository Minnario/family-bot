"""
Отрисовка сообщений и кнопок.

Вынесено отдельным модулем, потому что одни и те же сводки собирают
двое: планировщик при первой отправке и обработчик нажатий при
перерисовке. Если бы функции жили в scheduler.py, bot.py импортировал
бы планировщик ради вёрстки — связь не по делу.

Разметка HTML, не Markdown. Причина конкретная: в Markdown одиночное
подчёркивание или звёздочка в тексте задачи ломает отправку целиком
(мы на этом уже спотыкались на слове chat_id). В HTML достаточно
экранировать три символа, и текст пользователя становится безопасным.
"""

from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import sys
sys.path.insert(0, str(Path(__file__).parent))

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from db import (list_templates, tasks_backlog, tasks_beyond, tasks_daily,
                tasks_for_date, tasks_for_range, tasks_overdue,
                deadlines_soon, rule_tasks_after_window)

import calendar_view as cal
from zoneinfo import ZoneInfo

FAMILY_TZ = ZoneInfo("Europe/Dublin")


def _now_min(today: date) -> Optional[int]:
    """
    Минуты «сейчас», если сводка за сегодняшний день: начавшееся сегодня
    в сводку не идёт (Вова, 15.12). Для другого дня (тесты, вечерняя
    сводка на завтра) — None, ничего не скрываем.
    """
    now = datetime.now(FAMILY_TZ)
    return now.hour * 60 + now.minute if now.date() == today else None

ASSIGNEE_RU = {
    "seva": "Сева", "gleb": "Глеб", "kamilla": "Камилла",
    "vova": "Вова", "sasha": "Саша",
}

DAYPART_RU = {"morning": "утром", "afternoon": "днём", "evening": "вечером"}

# Тот же набор, но в форме для заголовка: «На вечер», а не «На вечером».
DAYPART_HEADING = {"morning": "утро", "afternoon": "день", "evening": "вечер"}

WEEKDAYS_SHORT = ["ПН", "ВТ", "СР", "ЧТ", "ПТ", "СБ", "ВС"]

MONTHS_RU = ["января", "февраля", "марта", "апреля", "мая", "июня",
             "июля", "августа", "сентября", "октября", "ноября", "декабря"]


# ------------------------------------------------------------------
# Мелкая вёрстка
# ------------------------------------------------------------------

def who(task: Dict[str, Any]) -> str:
    """
    Имя исполнителя или пустая строка для общих дел.

    Раньше возвращалось «дом». Смысла в этом оказалось мало: строка
    «дом — косить траву» ничего не добавляет к «косить траву», а в
    сводке из десяти дел половина начиналась одинаково и мешала читать.
    Отсутствие имени и так означает, что дело общее.
    """
    return ASSIGNEE_RU.get(task.get("assignee")) or ""


def name_prefix(task: Dict[str, Any], sep: str = " — ") -> str:
    """
    Имя с разделителем или пустая строка.

    Нужен, чтобы у общих дел не оставалось висящее тире: без имени
    строка начинается сразу с названия.
    """
    name = who(task)
    return f"{name}{sep}" if name else ""


def time_label(task: Dict[str, Any]) -> str:
    if task.get("time_start"):
        s = task["time_start"].strftime("%H:%M")
        if task.get("time_end"):
            return f"{s}–{task['time_end'].strftime('%H:%M')}"
        return s
    if task.get("daypart"):
        return DAYPART_RU.get(task["daypart"], "")
    return ""


def day_label(d: Optional[date], today: date) -> str:
    if not d:
        return ""
    delta = (d - today).days
    if delta == 0:
        return "сегодня"
    if delta == 1:
        return "завтра"
    if 2 <= delta <= 6:
        return WEEKDAYS_SHORT[d.weekday()]
    return f"{WEEKDAYS_SHORT[d.weekday()]} {d.strftime('%d.%m')}"


def task_line(t: Dict[str, Any]) -> str:
    """Одна строка задачи. Текст задачи экранируется — он от пользователя."""
    tl = time_label(t)
    prefix = f"{tl}  " if tl else ""
    return f"{prefix}{name_prefix(t)}{escape(t['title'])}"


# ------------------------------------------------------------------
# Кнопки
# ------------------------------------------------------------------
# Формат callback_data: действие:id[:параметр]
# Telegram ограничивает поле 64 байтами, здесь укладываемся с запасом.

def task_buttons(tasks: List[Dict[str, Any]]) -> Optional[InlineKeyboardMarkup]:
    """
    По ряду кнопок на задачу. Больше восьми задач — кнопок не будет:
    список станет длиннее самого сообщения и потеряет смысл.

    Время в ярлыке обязательно. Без него два «Сева · теннис» на разное
    время выглядят одинаково, и человек не знает, какую закрывает.

    Ежедневные пропускаются. Причина та же, по которой у них нет галочки
    в списке привычек: complete_task() ставит done навсегда, механизма
    сброса по дням нет, и нажатие означало бы «удалить привычку»,
    а не «сделал сегодня».

    Раньше это было неважно — ежедневные нигде не встречались с кнопками.
    Теперь встречаются: напоминание в момент начала несёт ✅, и без этой
    проверки первое же нажатие тихо закрыло бы привычку навсегда.

    Если после отсева ничего не осталось, клавиатуры нет вовсе.
    """
    if not tasks or len(tasks) > 8:
        return None
    rows = []
    for t in tasks:
        if t.get("list") == "daily":
            continue
        tl = time_label(t)
        label = (f"{tl} {name_prefix(t, ' · ')}{t['title']}" if tl
                 else f"{name_prefix(t, ' · ')}{t['title']}")
        # Telegram обрезает длинные ярлыки по-своему, лучше сделать это
        # самим — так видно, что текст сокращён.
        if len(label) > 30:
            label = label[:29] + "…"
        rows.append([
            InlineKeyboardButton(f"✅ {label}", callback_data=f"done:{t['id']}"),
            InlineKeyboardButton("⏰", callback_data=f"post:{t['id']}"),
        ])
    return InlineKeyboardMarkup(rows) if rows else None


def period_buttons(tasks: List[Dict[str, Any]],
                   today: date) -> Optional[InlineKeyboardMarkup]:
    """
    То же, что task_buttons, но с днём в ярлыке.

    Без дня «Сева · теннис» во вторник и в четверг выглядят одинаково,
    и человек закроет не ту. В дневной сводке этой проблемы нет — там
    день один на всё сообщение.

    Ежедневные пропускаются — как и в task_buttons, см. пояснение там.
    Если после отсева ничего не осталось, клавиатуры нет вовсе.
    """
    if not tasks or len(tasks) > 8:
        return None
    rows = []
    for t in tasks:
        if t.get("list") == "daily":
            continue
        parts = [day_label(t.get("date"), today), time_label(t),
                 f"{name_prefix(t, ' · ')}{t['title']}"]
        label = " ".join(x for x in parts if x)
        if len(label) > 30:
            label = label[:29] + "…"
        rows.append([
            InlineKeyboardButton(f"✅ {label}", callback_data=f"done:{t['id']}"),
            InlineKeyboardButton("⏰", callback_data=f"post:{t['id']}"),
        ])
    return InlineKeyboardMarkup(rows) if rows else None


def overdue_rows(tasks: List[Dict[str, Any]],
                 today: date) -> List[List[InlineKeyboardButton]]:
    """
    Ряды «✅ + ⏰» для просроченных — те же кнопки, что у дел на сегодня.

    Просроченные сами не закрываются: решение за человеком (см.
    tasks_overdue). Но раньше закрыть их можно было только фразой, по
    одной, и за три недели они копились до шести строк в каждой сводке.
    ⏰ открывает то же меню, где есть «Завтра», «Через неделю» и
    «Отменить задачу», так что один ряд покрывает все три решения.

    День в ярлыке обязателен: просроченные бывают из разных дней.

    Не больше восьми — самые старые. Это не та частичная клавиатура,
    от которой отказались в build_all: закрыл одно — сводка
    перерисуется, и снизу подтянется следующее.

    Возвращает ряды, а не клавиатуру: их приклеивают к кнопкам сводки.
    """
    rows = []
    for t in tasks[:8]:
        label = (f"{day_label(t.get('date'), today)} "
                 f"{name_prefix(t, ' · ')}{t['title']}")
        if len(label) > 30:
            label = label[:29] + "…"
        rows.append([
            InlineKeyboardButton(f"✅ {label}", callback_data=f"done:{t['id']}"),
            InlineKeyboardButton("⏰", callback_data=f"post:{t['id']}"),
        ])
    return rows


def _with_rows(kb: Optional[InlineKeyboardMarkup],
               extra: List[List[InlineKeyboardButton]]
               ) -> Optional[InlineKeyboardMarkup]:
    """Добавляет ряды к клавиатуре сводки. Пусто и там и там — None."""
    rows = [list(r) for r in kb.inline_keyboard] if kb else []
    rows += extra
    return InlineKeyboardMarkup(rows) if rows else None


# --- digest keyboards kept in digest_log (migration 014) ---
#
# Owner, 20.12: a task closed from a reminder or by the agent kept its
# ✅/⏰ row in the morning digest. The Bot API cannot read a message back,
# so the keyboard is stored as plain rows and pruned from that copy.

def markup_rows(kb: Optional[InlineKeyboardMarkup]) -> List[List[Dict[str, str]]]:
    """Keyboard → JSON-friendly rows of {text, callback_data}."""
    if kb is None:
        return []
    return [[{"text": b.text, "callback_data": b.callback_data or ""} for b in row]
            for row in kb.inline_keyboard]


def rows_markup(rows: List[List[Dict[str, str]]]) -> Optional[InlineKeyboardMarkup]:
    """Rows back to a keyboard. No rows — no keyboard."""
    if not rows:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(b["text"], callback_data=b["callback_data"])
                                  for b in row] for row in rows])


def row_task_id(row: List[Dict[str, str]]) -> Optional[int]:
    """The task a ✅/⏰ row belongs to, or None for any other row."""
    for b in row:
        action, _, rest = (b.get("callback_data") or "").partition(":")
        if action in ("done", "post") and rest.isdigit():
            return int(rest)
    return None


def prune_task_rows(rows: List[List[Dict[str, str]]], states: Dict[int, Dict[str, Any]],
                    day: date) -> List[List[Dict[str, str]]]:
    """
    Drop rows of tasks that no longer belong in the day's digest.

    A row stays while its task is open and dated on or before the digest
    day (overdue rows are from earlier days). Closed, cancelled, moved to
    a later day, made undated or gone — the row goes.
    """
    def keep(row: List[Dict[str, str]]) -> bool:
        tid = row_task_id(row)
        if tid is None:
            return True
        t = states.get(tid)
        return (t is not None and t["status"] == "pending"
                and t["date"] is not None and t["date"] <= day)
    return [row for row in rows if keep(row)]


def daily_buttons(tasks: List[Dict[str, Any]],
                  marked: frozenset = frozenset()
                  ) -> Optional[InlineKeyboardMarkup]:
    """
    Отметка «сделал сегодня» и удаление привычки.

    Отметка ничего не меняет в базе. Это мотиватор: нажал и видишь
    галочку. Ни статуса, ни истории, ни влияния на просрочку — привычка
    остаётся pending и придёт завтра как обычно.

    Отмеченные приходят в `marked` — набор берётся из habit_marks
    за сегодняшний день. Сначала состояние жило в самой клавиатуре,
    но каждая новая команда «ежедневные» создавала новое сообщение
    с чистыми галочками, и ставить их приходилось заново.

    Кнопка — переключатель: нажал по ошибке, нажал снова и снял.
    Одностороннее действие заставляло бы ждать следующего дня.

    Переноса у привычек нет: «перенести зарядку на завтра» ничего
    не значит, завтрашняя всё равно придёт.
    """
    if not tasks or len(tasks) > 8:
        return None
    rows = []
    for t in tasks:
        label = f"{name_prefix(t, ' · ')}{t['title']}"
        if len(label) > 26:
            label = label[:25] + "…"
        done = t["id"] in marked
        rows.append([
            InlineKeyboardButton(f"{'✅' if done else '☐'} {label}",
                                 callback_data=f"hmark:{t['id']}"),
            InlineKeyboardButton("🗑", callback_data=f"cancel:{t['id']}"),
        ])
    return InlineKeyboardMarkup(rows)


def clarify_buttons(options: List[str]) -> Optional[InlineKeyboardMarkup]:
    """
    Кнопки для переспроса. В callback_data идёт номер варианта, а не
    его текст: варианты бывают длинными («Сева, понедельник 15:00»),
    а поле ограничено 64 байтами, и кириллица занимает два байта
    на символ. Сам текст хранится в памяти бота до нажатия.
    """
    if not options:
        return None
    rows = [[InlineKeyboardButton(o[:40], callback_data=f"cl:{i}")]
            for i, o in enumerate(options[:6])]
    return InlineKeyboardMarkup(rows)


def postpone_options(task_id: int,
                     task: Optional[Dict[str, Any]] = None
                     ) -> InlineKeyboardMarkup:
    """
    Второй уровень: куда переносим. Показывается после нажатия ⏰.

    Первая строка называет задачу. Без неё меню висит под всей сводкой
    и выглядит как общие кнопки неизвестно к чему: в месячной сводке
    два десятка задач, а «Завтра» относится к одной из них.
    """
    rows = []
    if task:
        title = f"{name_prefix(task, ' · ')}{task['title']}"
        if len(title) > 30:
            title = title[:29] + "…"
        rows.append([InlineKeyboardButton(f"↓ переношу: {title}",
                                          callback_data="noop")])
    rows += [
        [InlineKeyboardButton("Завтра", callback_data=f"pto:{task_id}:1"),
         InlineKeyboardButton("Послезавтра", callback_data=f"pto:{task_id}:2")],
        [InlineKeyboardButton("Через неделю", callback_data=f"pto:{task_id}:7"),
         InlineKeyboardButton("Убрать дату", callback_data=f"pto:{task_id}:x")],
        [InlineKeyboardButton("Отменить задачу", callback_data=f"cancel:{task_id}"),
         InlineKeyboardButton("← Назад", callback_data="back")],
    ]
    return InlineKeyboardMarkup(rows)


# ------------------------------------------------------------------
# Сводки
# ------------------------------------------------------------------

def daily_line(task: Dict[str, Any]) -> str:
    """
    Одна строка ежедневного дела: время, имя, название.

    Раньше все привычки склеивались в одну строку через «·» и без
    времени вовсе. Отличить «зарядка в 07:00» от «чистить зубы вечером»
    было невозможно — в сводке они выглядели одинаково.
    """
    tl = time_label(task)
    return (f"  {tl + '  ' if tl else ''}"
            f"{name_prefix(task)}{escape(task['title'])}")


def build_morning(today: date, family_id: int
                  ) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    """Утренняя сводка. Возвращает готовый текст и кнопки.

    family_id — only this family's tasks, in both modes. Every build_*
    takes it: a summary without a family showed all families."""
    today_tasks = tasks_for_date(today, family_id)
    overdue = tasks_overdue(today, family_id)
    deadlines = deadlines_soon(today, days=1, family_id=family_id)
    daily = tasks_daily(family_id)

    lines = [f"☀️ <b>{WEEKDAYS_SHORT[today.weekday()]}, "
             f"{today.day} {MONTHS_RU[today.month - 1]}</b>", ""]

    if cal.unified():
        # Один календарь: смены, дела и ежедневные по времени (cal).
        # One rule everywhere (owner, 17.12): what already started is not
        # shown. Usually the digest comes before everything and hides
        # nothing; it matters when it comes late. Buttons follow the text.
        nm = _now_min(today)
        day = cal.day_lines(today, today_tasks, daily,
                            cal.blocks_for_range(today, today, family_id), task_line, nm)
        if nm is not None:
            today_tasks = [t for t in today_tasks if cal.task_ahead(t, nm)]
        lines += day or ["На сегодня ничего не запланировано."]
    elif today_tasks:
        lines += [f"  {task_line(t)}" for t in today_tasks]
    else:
        lines.append("На сегодня ничего не запланировано.")

    if deadlines:
        lines.append("")
        for t in deadlines:
            mark = "🔴 сегодня" if t["deadline"] == today else "⚡ завтра"
            lines.append(f"{mark} дедлайн: {name_prefix(t)}{escape(t['title'])}")

    if overdue:
        lines.append("")
        lines.append("🔴 <b>Просрочено:</b>")
        for t in overdue:
            lines.append(f"  {name_prefix(t)}{escape(t['title'])} "
                         f"({day_label(t['date'], today)})")

    if daily and not cal.unified():
        lines += ["", "☑️ <b>Ежедневно:</b>"]
        lines += [daily_line(t) for t in daily]

    return "\n".join(lines), _with_rows(task_buttons(today_tasks),
                                         overdue_rows(overdue, today))


def build_evening(today: date, family_id: int
                  ) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    """Вечерняя сверка: что осталось незакрытым. family_id — как в build_morning."""
    left = tasks_for_date(today, family_id)
    backlog = tasks_backlog(today, family_id)
    daily = tasks_daily(family_id)

    lines = [f"🌙 <b>Итоги дня, {today.day} {MONTHS_RU[today.month - 1]}</b>", ""]

    if left:
        lines.append("Не отмечено сегодня:")
        lines += [f"  {name_prefix(t)}{escape(t['title'])}" for t in left]
    else:
        lines.append("Всё на сегодня закрыто. ✅")

    if daily and not cal.unified():
        lines += ["", "<b>Ежедневные:</b>"]
        lines += [daily_line(t) for t in daily]

    if backlog:
        lines.append("")
        lines.append("📌 <b>Отдельные дела:</b>")
        for t in backlog:
            row = f"  {name_prefix(t)}{escape(t['title'])}"
            if t.get("deadline"):
                row += f"  ⏳ до {day_label(t['deadline'], today)}"
            # Счётчик виден с четвёртого переноса: задача, которую двигают
            # месяц, скорее всего не будет сделана никогда.
            if (t.get("postponed_count") or 0) >= 4:
                row += f"  ⚠️×{t['postponed_count']}"
            lines.append(row)

    return "\n".join(lines), task_buttons(left)


def _build_period(today: date, days: int, icon: str, heading: str, family_id: int
                  ) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    """
    Общая вёрстка для сводок на неделю и на месяц. Различаются только
    длиной отрезка и заголовком, поэтому тело одно: два почти одинаковых
    цикла разъехались бы при первой же правке.

    Сознательно короче дневной сводки: только день, время, кто и что.
    Дедлайны, просроченное и ежедневные сюда не попадают — они
    одинаковы каждый день, и тридцать повторов сделали бы сообщение
    нечитаемым. За ними идти в дневную сводку.

    Пустые дни пропускаются: строка «ЧТ 11.09 — ничего» занимает место
    и ничего не сообщает.
    """
    last = today + timedelta(days=days - 1)
    tasks = tasks_for_range(today, last, family_id)

    head = (f"{icon} <b>{heading}: {today.day} {MONTHS_RU[today.month - 1]} — "
            f"{last.day} {MONTHS_RU[last.month - 1]}</b>")

    if cal.unified():
        lines = [head] + _unified_days(today, last, tasks, family_id)
        if len(lines) == 1:
            return f"{head}\n\nНичего не запланировано.", None
        beyond = len(tasks_beyond(last, family_id))
        if beyond:
            lines += ["", f"<i>После {last.day} {MONTHS_RU[last.month - 1]} "
                          f"ещё {beyond} {plural_tasks(beyond)} — смотри «сводка вся».</i>"]
        # Review 17.12, item 14: buttons only for what the text shows —
        # today's tasks that already started are hidden from the text.
        nm = _now_min(today)
        shown = [t for t in tasks
                 if t["date"] != today or nm is None or cal.task_ahead(t, nm)]
        return "\n".join(lines), period_buttons(shown, today)

    if not tasks:
        return f"{head}\n\nНичего не запланировано.", None

    lines = [head]
    current: Optional[date] = None
    for t in tasks:
        if t["date"] != current:
            current = t["date"]
            # Заголовок дня собирается здесь, а не через day_label():
            # та для дальних дат уже включает число, и на месячной
            # сводке получалось «ВТ 06.10 06.10».
            delta = (current - today).days
            dm = current.strftime("%d.%m")
            if delta == 0:
                label = f"сегодня {dm}"
            elif delta == 1:
                label = f"завтра {dm}"
            else:
                label = f"{WEEKDAYS_SHORT[current.weekday()]} {dm}"
            lines.append("")
            lines.append(f"<b>{label}</b>")
        lines.append(f"  {task_line(t)}")

    # Что осталось за горизонтом. Не перечисляем — сводка и так длинная,
    # но и молчать нельзя: иначе задача на декабрь невидима до декабря,
    # и человек записывает её второй раз «на всякий случай».
    #
    # Куда идти за подробностями, говорим прямо: угадывать команду
    # по намёку человек не обязан.
    beyond = len(tasks_beyond(last, family_id))
    if beyond:
        lines.append("")
        lines.append(f"<i>После {last.day} {MONTHS_RU[last.month - 1]} "
                     f"ещё {beyond} {plural_tasks(beyond)} — "
                     f"смотри «сводка вся».</i>")

    return "\n".join(lines), period_buttons(tasks, today)


def _period_label(d: date, today: date) -> str:
    delta = (d - today).days
    dm = d.strftime("%d.%m")
    if delta == 0:
        return f"сегодня {dm}"
    if delta == 1:
        return f"завтра {dm}"
    return f"{WEEKDAYS_SHORT[d.weekday()]} {dm}"


def _unified_days(today: date, last: date, tasks: List[Dict[str, Any]],
                  family_id: int) -> List[str]:
    """
    Дни отрезка единым календарём (режим агента): смены, дела и
    ежедневные по времени. Ежедневные повторяются в каждом дне только
    на коротких отрезках, на длинных — одной строкой сверху.
    """
    blocks = cal.blocks_for_range(today, last, family_id)
    # Weekly series beyond the expansion window too (owner, 17.12).
    tasks = list(tasks) + rule_tasks_after_window(today, last, today, family_id)
    dailies = tasks_daily(family_id)
    per_day = (last - today).days + 1 <= cal.DAILY_PER_DAY_MAX_DAYS
    lines = [] if per_day else cal.daily_summary(dailies, task_line)
    d = today
    while d <= last:
        day = cal.day_lines(d, [t for t in tasks if t["date"] == d],
                            dailies if per_day else [], blocks, task_line,
                            _now_min(today) if d == today else None)
        if day:
            lines += ["", f"<b>{_period_label(d, today)}</b>"] + day
        d += timedelta(days=1)
    return lines


def build_week(today: date, family_id: int) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    """Неделя вперёд, сгруппированная по дням."""
    return _build_period(today, 7, "📅", "Неделя", family_id)


def build_month(today: date, family_id: int) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    """
    Месяц вперёд. Значок отличается от недельного намеренно: bot.py
    определяет по нему, какую сводку перерисовать после нажатия кнопки.
    Одинаковые значки означали бы, что месяц после галочки схлопнется
    в неделю.
    """
    return _build_period(today, 30, "🗓", "Месяц", family_id)


def build_backlog(today: date, family_id: int) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    """
    Отдельные дела — те, у которых нет даты.

    В сводки по дням они не попадают по определению, поэтому до сих пор
    их было видно только вечером в 21:00.
    """
    backlog = tasks_backlog(today, family_id)

    if not backlog:
        return "📌 <b>Отдельные дела</b>\n\nПусто.", None

    lines = ["📌 <b>Отдельные дела</b>", ""]
    for t in backlog:
        row = f"  {name_prefix(t)}{escape(t['title'])}"
        if t.get("deadline"):
            row += f"  ⏳ до {day_label(t['deadline'], today)}"
        if (t.get("postponed_count") or 0) >= 4:
            row += f"  ⚠️×{t['postponed_count']}"
        lines.append(row)

    return "\n".join(lines), task_buttons(backlog)


def build_all(today: date, family_id: int) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    """
    Всё сразу: месяц по дням, отдельные дела, ежедневные.

    Отличается от месячной сводки тем, что не отбрасывает списки без
    даты. Месячная показывает только запланированное по дням — отдельные
    дела и привычки в неё не попадают по определению, и человеку
    приходится спрашивать три раза.

    Кнопок к делам по дням нет намеренно. Задач тут обычно больше
    восьми, а частичная клавиатура (кнопки к первым восьми из двадцати)
    хуже, чем никакой: непонятно, почему у одних дел кнопка есть, а у
    других нет. Закрывать и переносить их — из дневной или недельной.

    Кнопки есть только у просроченных: это отдельный блок, и закрыть
    их больше негде. См. overdue_rows.
    """
    last = today + timedelta(days=29)
    scheduled = tasks_for_range(today, last, family_id)
    overdue = tasks_overdue(today, family_id)
    backlog = tasks_backlog(today, family_id)
    daily = tasks_daily(family_id)

    lines = [f"🧾 <b>Всё сразу: {today.day} {MONTHS_RU[today.month - 1]} — "
             f"{last.day} {MONTHS_RU[last.month - 1]}</b>"]

    if overdue:
        lines += ["", "🔴 <b>Просрочено:</b>"]
        lines += [f"  {day_label(t['date'], today)} {name_prefix(t)}"
                  f"{escape(t['title'])}" for t in overdue]

    if cal.unified():
        days = _unified_days(today, last, scheduled, family_id)
        lines += days or ["", "На ближайший месяц ничего не запланировано."]
    elif scheduled:
        current = None
        for t in scheduled:
            if t["date"] != current:
                current = t["date"]
                lines += ["", f"<b>{day_label(current, today)}</b>"]
            tl = time_label(t)
            lines.append(f"  {tl + '  ' if tl else ''}"
                         f"{name_prefix(t)}{escape(t['title'])}")
    else:
        lines += ["", "На ближайший месяц ничего не запланировано."]

    # Всё, что за горизонтом месяца. Общая сводка на то и общая:
    # если задача записана, она должна быть здесь видна, даже если
    # до неё полгода. Потолка по датам нет.
    #
    # Дата собирается через day_label(): для дальних дат она уже даёт
    # «ЧТ 23.10», то есть день недели с числом — отдельная группировка
    # по месяцам не нужна.
    beyond = tasks_beyond(last, family_id)
    if beyond:
        lines += ["", "📆 <b>Дальше:</b>"]
        for t in beyond:
            tl = time_label(t)
            lines.append(f"  {far_date(t['date'], today)}"
                         f"{'  ' + tl if tl else ''}  "
                         f"{name_prefix(t)}{escape(t['title'])}")

    if backlog:
        lines += ["", "📌 <b>Отдельные дела:</b>"]
        for t in backlog:
            row = f"  {name_prefix(t)}{escape(t['title'])}"
            if t.get("deadline"):
                row += f"  ⏳ до {day_label(t['deadline'], today)}"
            lines.append(row)

    if daily and not cal.unified():
        lines += ["", "🔁 <b>Ежедневные:</b>"]
        lines += [daily_line(t) for t in daily]

    return "\n".join(lines), _with_rows(None, overdue_rows(overdue, today))


def plural_tasks(n: int) -> str:
    """
    «1 задача», «3 задачи», «5 задач».

    Нужно ровно в одном месте — в счётчике за горизонтом сводки, — но
    «ещё 3 задач» в сообщении, которое семья видит каждый день, читается
    как недоделка.
    """
    if n % 10 == 1 and n % 100 != 11:
        return "задача"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return "задачи"
    return "задач"


def far_date(value: date, today: date) -> str:
    """
    Дата для блока «Дальше»: «ЧТ 23.10», а для другого года «01.03.27».

    Без года «01.03» непонятно: это первое марта следующего года или
    уже прошедшее. В обычных сводках такого не бывает — их горизонт
    месяц, — а здесь потолка нет вовсе.
    """
    if value.year != today.year:
        return value.strftime("%d.%m.%y")
    return f"{WEEKDAYS_SHORT[value.weekday()]} {value.strftime('%d.%m')}"


def rule_label(tpl: Dict[str, Any]) -> str:
    """
    Правило одной строкой: «Сева — домашка, ПН СР ЧТ 17:00».

    Дни вместо даты — у правила её нет. Время показывается так же,
    как у задач, через time_label().
    """
    when = " ".join(x for x in (
        " ".join(WEEKDAYS_SHORT[d] for d in tpl["weekdays"]),
        time_label(tpl)) if x)
    return f"{name_prefix(tpl)}{escape(tpl['title'])}, {when}"


def rule_buttons(rules: List[Dict[str, Any]]
                 ) -> Optional[InlineKeyboardMarkup]:
    """
    По ряду на правило: пауза или возврат плюс удаление.

    Пауза нужна отдельно от удаления: каникулы и отпуск — не повод
    терять расписание, которое потом придётся набирать заново.

    Значок слева зависит от состояния, поэтому кнопка одна и та же
    по месту, но разная по действию: ⏸ у действующего правила,
    ▶️ у приостановленного.
    """
    if not rules or len(rules) > 8:
        return None
    rows = []
    for r in rules:
        label = rule_label(r)
        if len(label) > 28:
            label = label[:27] + "…"
        toggle = ("⏸", f"tpl_off:{r['id']}") if r["active"] \
            else ("▶️", f"tpl_on:{r['id']}")
        rows.append([
            InlineKeyboardButton(f"{toggle[0]} {label}", callback_data=toggle[1]),
            InlineKeyboardButton("🗑", callback_data=f"tpl_del:{r['id']}"),
        ])
    return InlineKeyboardMarkup(rows)


def build_rules(family_id: int) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    """
    Список правил недели с кнопками управления.

    Показываются и приостановленные: иначе правило на паузе исчезает
    из вида, и вернуть его можно только через базу.
    """
    rules = list_templates(family_id, active_only=False)
    if not rules:
        return ("📋 <b>Правила недели</b>\n\n"
                "Пока ни одного. Правило заводится фразой: назови три дня "
                "и больше или скажи «каждый вторник».", None)

    active = [r for r in rules if r["active"]]
    paused = [r for r in rules if not r["active"]]

    lines = ["📋 <b>Правила недели</b>", ""]
    lines += [f"  {rule_label(r)}" for r in active]
    if paused:
        lines += ["", "<b>На паузе:</b>"]
        lines += [f"  {rule_label(r)}" for r in paused]
    lines += ["", "<i>⏸ пауза · ▶️ вернуть · 🗑 удалить совсем</i>"]

    return "\n".join(lines), rule_buttons(active + paused)


def build_daily(marked: frozenset, family_id: int
                ) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    """
    Ежедневные дела с отметками «сделал сегодня».

    Аргумент today не нужен: у ежедневных нет даты. А `marked` — это
    набор отмеченных сегодня, его читает вызывающая сторона из базы:
    вёрстка сама в базу за отметками не ходит, чтобы её можно было
    проверять без подключения.

    Значения по умолчанию у `marked` нет намеренно. Сначала было
    пустое множество — и один из трёх вызовов остался без отметок:
    команда «ежедневные» рисовала чистые галочки, а нажатие на такую
    кнопку снимало отметку, которая на самом деле стояла. Забыть
    аргумент теперь нельзя, Python не даст.
    """
    daily = tasks_daily(family_id)

    if not daily:
        return ("🔁 <b>Ежедневные дела</b>\n\nПусто.\n"
                "Чтобы завести, напиши «Севе читать 20 минут каждый день».",
                None)

    lines = ["🔁 <b>Ежедневные дела</b>", ""]
    lines += [daily_line(t) for t in daily]
    lines.append("")
    lines.append("<i>☐ отметить сделанное, нажать снова — снять · "
                 "🗑 убрать привычку насовсем</i>")

    return "\n".join(lines), daily_buttons(daily, marked)


def build_help() -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    """
    Короткая инструкция для того, кто зашёл в чат впервые.

    Живёт здесь, а не в bot.py, потому что нужна двоим: команде
    «инструкция» и обработчику /start. В двух местах текст однажды
    разъехался бы.

    Сознательно коротко. Подробности — в README проекта; человеку
    в чате нужно понять за полминуты, что писать.
    """
    text = (
        "🤖 <b>Семейный помощник</b>\n"
        "\n"
        "Пиши обычными фразами, команды со слэшем не нужны.\n"
        "\n"
        "<b>Записать дело</b>\n"
        "  Севе теннис во вторник в 3\n"
        "  купить цемент до пятницы\n"
        "  Глебу зарядка каждый день\n"
        "\n"
        "<b>Закрыть, перенести, отменить</b>\n"
        "  сделал уроки\n"
        "  перенеси теннис на четверг\n"
        "  отмени тренировку\n"
        "\n"
        "<b>Посмотреть</b>\n"
        "  Сводка дня · Сводка недели · Сводка месяца\n"
        "  Список дел — то, что без даты\n"
        "  Ежедневные — привычки\n"
        "\n"
        "<b>Про время</b>\n"
        "Числа читаются как дневные: «в 3» это 15:00.\n"
        "Нужно утро — скажи словом: «в 7 утра», «утром в 8».\n"
        "\n"
        "Имя в начале — задача на человека, без имени — общая.\n"
        "Сводки приходят сами в 08:00 и 21:00."
    )
    return text, None


# Подписи ступеней напоминания.
#
# Текст фиксированный, а не посчитанный из разницы во времени. Раньше
# считался: планировщик просыпался по своему циклу, в окно попадал
# на несколько десятков секунд позже ровной отметки, остаток округлялся
# вниз — и вместо «через 10 мин» приходило «через 9 мин».
#
# Отдельный значок у последней ступени не для красоты: только под ней
# есть кнопки, и глазом это должно быть видно до нажатия.
REMINDER_LABELS = {
    "lead_60": "⏰ через 1 час",
    "lead_30": "⏰ через 30 минут",
    "lead_10": "⏰ через 10 минут",
    "start":   "🔔 сейчас",
}


def build_reminder(task: Dict[str, Any], stage: str
                   ) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    """
    Напоминание одной ступени.

    Кнопки — только у ступени 'start'. До начала события отмечать
    «сделано» нечего, а случайное нажатие закрывает задачу молча:
    напоминаний по ней больше не придёт, и человек узнает об этом,
    когда событие уже прошло.
    """
    if stage in REMINDER_LABELS:
        label = REMINDER_LABELS[stage]
    else:                       # свои настройки: lead_15, lead_120… (режим агента)
        from agent.reminders import label as lead_label
        label = lead_label(stage)
    text = (f"{label}: {name_prefix(task)}"
            f"<b>{escape(task['title'])}</b>  ({time_label(task)})")
    return text, (task_buttons([task]) if stage == "start" else None)
