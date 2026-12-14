"""
Единый календарь дня: дела, смены, школа и ежедневные — одним списком.

Боевой случай 14.12: смены Вовы с фото попали в календарь агента, но
сводки их не видели — сводка строилась только из дел, а ежедневные шли
отдельным блоком в конце. Вова: «Календарь и сводка — одно и то же.
Отдельные остаются, они без дат».

Работает в режиме агента (MODE=agent). В старом режиме сводки прежние:
у старого бота смен нет, и поведение не меняется.

Строки дня сортируются по времени начала:
    07:00–13:00  💼 Вова — работа
    07:00  Вова — зарядка
    11:00  аудиология
    13:00  Камилла — дневной сон
    вечером  чистить зубы
Сон (ночной) не показывается — он каждый день и только мешает читать.
"""

from datetime import date
from html import escape
from typing import Any, Dict, List, Optional, Tuple

from agent.config import AGENT, current_mode
from db import connect

BLOCK_LABEL = {"work": ("💼", "работа"), "school": ("🏫", "школа"), "other": ("⏳", "занят")}

# Куда в дне встаёт дело без точного времени, но с «утром / днём / вечером»:
# после дел, начинающихся в это же время, но до следующего часа.
DAYPART_MIN = {"morning": 9 * 60, "afternoon": 13 * 60, "evening": 19 * 60}
NO_TIME = 24 * 60

# Сколько ежедневных дел повторять в каждом дне. В неделе — всегда,
# в месяце (30 дней × 5 привычек = 150 строк) сообщение перевалило бы
# за предел Telegram в 4096 символов, поэтому там они одной строкой.
DAILY_PER_DAY_MAX_DAYS = 7


def unified() -> bool:
    return current_mode() == AGENT


def blocks_for_range(d1: date, d2: date, family_id: Optional[int] = None
                     ) -> List[Dict[str, Any]]:
    """Смены, школа и прочая занятость (без сна) с именами людей."""
    with connect() as c:
        return c.execute("""
            SELECT b.*, m.name AS member
              FROM blocks b JOIN members m ON m.id = b.member_id
             WHERE b.kind <> 'sleep'
               AND (%(fid)s::int IS NULL OR b.family_id = %(fid)s)
               AND (b.date BETWEEN %(d1)s AND %(d2)s OR b.weekdays IS NOT NULL)
             ORDER BY b.time_start, m.sort_order
        """, {"fid": family_id, "d1": d1, "d2": d2}).fetchall()


def blocks_on(day: date, blocks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Блоки, которые начинаются в этот день (ночная смена — в день начала)."""
    return [b for b in blocks
            if b["date"] == day or (b["date"] is None and b["weekdays"]
                                    and day.weekday() in b["weekdays"])]


def _minutes(t: Dict[str, Any]) -> float:
    if t.get("time_start"):
        return t["time_start"].hour * 60 + t["time_start"].minute
    if t.get("daypart") in DAYPART_MIN:
        return DAYPART_MIN[t["daypart"]] + 0.5
    return NO_TIME


def block_line(b: Dict[str, Any]) -> str:
    icon, label = BLOCK_LABEL.get(b["kind"], ("⏳", "занят"))
    what = escape(b["title"]) if b.get("title") else label
    span = f"{b['time_start'].strftime('%H:%M')}–{b['time_end'].strftime('%H:%M')}"
    return f"{span}  {icon} {escape(b['member'])} — {what}"


def day_lines(day: date, tasks: List[Dict[str, Any]], dailies: List[Dict[str, Any]],
              blocks: List[Dict[str, Any]], task_line) -> List[str]:
    """
    Строки одного дня по времени. task_line — та же функция, что в
    остальных сводках (ui.task_line), чтобы дела выглядели одинаково.
    Блок идёт перед делом с тем же временем: смена с 07:00 — фон дня.
    """
    items: List[Tuple[float, int, str]] = []
    for b in blocks_on(day, blocks):
        items.append((b["time_start"].hour * 60 + b["time_start"].minute, 0, block_line(b)))
    for t in tasks:
        items.append((_minutes(t), 1, task_line(t)))
    for t in dailies:
        items.append((_minutes(t), 1, task_line(t)))
    items.sort(key=lambda x: (x[0], x[1]))
    return [f"  {line}" for _, _, line in items]


def daily_summary(dailies: List[Dict[str, Any]], task_line) -> List[str]:
    """Ежедневные одной строкой — для месяца, где повторять их в каждом дне нельзя."""
    if not dailies:
        return []
    parts = [task_line(t).replace("  ", " ") for t in sorted(dailies, key=_minutes)]
    return ["", "🔁 <i>Каждый день: " + " · ".join(parts) + "</i>"]


# ------------------------------------------------------------------
# Календарь по просьбе человека (инструмент агента show_calendar)
# ------------------------------------------------------------------
# Боевой случай 14.12: на «Календарь весь» модель сама сверстала ответ —
# ежедневные списком внизу, пустые дни строками. Как и список смен,
# календарь теперь рисует код: одинаково каждый раз, в любом языке.

WD = {True: ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"],
      False: ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]}
PART = {True: {"morning": "утром", "afternoon": "днём", "evening": "вечером"},
        False: {"morning": "morning", "afternoon": "afternoon", "evening": "evening"}}
BLOCK = {True: {"work": "работа", "school": "школа", "other": "занят"},
         False: {"work": "work", "school": "school", "other": "busy"}}
WORDS = {True: {"today": "сегодня", "tomorrow": "завтра", "undated": "Отдельные дела",
                "empty": "Ничего не запланировано.", "every": "Каждый день"},
         False: {"today": "today", "tomorrow": "tomorrow", "undated": "Tasks without a date",
                 "empty": "Nothing planned.", "every": "Every day"}}

# До двух недель ежедневные стоят в каждом дне. Дальше (до месяца) —
# одной строкой сверху: 30 дней × 5 привычек — это 150 одинаковых строк.
AGENT_DAILY_PER_DAY_MAX_DAYS = 14


def _row_line(t: Dict[str, Any], ru: bool) -> str:
    """Строка дела из store (у него есть имя человека, а не старый ключ)."""
    if t.get("time_start"):
        tl = t["time_start"].strftime("%H:%M")
        if t.get("time_end"):
            tl += "–" + t["time_end"].strftime("%H:%M")
    else:
        tl = PART[ru].get(t.get("daypart") or "", "")
    who = t.get("member") or ""
    if t.get("partner"):
        who = f"{who} + {t['partner']}" if who else t["partner"]
    name = f"{escape(who)} — " if who else ""
    return f"{tl + '  ' if tl else ''}{name}{escape(t['title'])}"


def _block_row(b: Dict[str, Any], ru: bool) -> str:
    icon = BLOCK_LABEL.get(b["kind"], ("⏳", ""))[0]
    what = escape(b["title"]) if b.get("title") else BLOCK[ru].get(b["kind"], "")
    span = f"{b['time_start'].strftime('%H:%M')}–{b['time_end'].strftime('%H:%M')}"
    return f"{span}  {icon} {escape(b['member'])} — {what}"


def render_range(family_id: int, d1: date, d2: date, today: date, ru: bool = True,
                 member_id: Optional[int] = None, undated: bool = True) -> str:
    """
    Календарь семьи за период: дни по порядку, в каждом — смены, дела
    и ежедневные по времени; внизу — дела без даты. Пустые дни
    пропускаются. HTML для Telegram (теги только <b> и <i>).
    """
    from datetime import timedelta
    from agent import store

    tasks = store.tasks_between(family_id, d1, d2, member_id)
    undated_rows = store.undated_tasks(family_id, member_id)
    dailies = [t for t in undated_rows if t["list"] == "daily"]
    backlog = [t for t in undated_rows if t["list"] != "daily"]
    blocks = [b for b in blocks_for_range(d1, d2, family_id)
              if member_id is None or b["member_id"] == member_id]
    per_day = (d2 - d1).days < AGENT_DAILY_PER_DAY_MAX_DAYS
    w = WORDS[ru]

    lines: List[str] = []
    if dailies and not per_day:
        parts = [_row_line(t, ru).replace("  ", " ") for t in sorted(dailies, key=_minutes)]
        lines += [f"🔁 <i>{w['every']}: " + " · ".join(parts) + "</i>"]
    d = d1
    while d <= d2:
        items: List[Tuple[float, int, str]] = []
        for b in blocks_on(d, blocks):
            items.append((b["time_start"].hour * 60 + b["time_start"].minute, 0, _block_row(b, ru)))
        day_tasks = [t for t in tasks if t["date"] == d] + (dailies if per_day else [])
        for t in day_tasks:
            items.append((_minutes(t), 1, _row_line(t, ru)))
        if items:
            items.sort(key=lambda x: (x[0], x[1]))
            delta = (d - today).days
            head = f"{WD[ru][d.weekday()]} {d.strftime('%d.%m')}"
            if delta == 0:
                head += f" · {w['today']}"
            elif delta == 1:
                head += f" · {w['tomorrow']}"
            lines += ["", f"<b>{head}</b>"] + [f"  {x[2]}" for x in items]
        d += timedelta(days=1)
    if not any(line.startswith("<b>") for line in lines):
        lines += ["", w["empty"]]
    if undated and backlog:
        lines += ["", f"📌 <b>{w['undated']}:</b>"]
        for t in backlog:
            row = f"  {_row_line(t, ru)}"
            if t.get("deadline"):
                row += f"  ⏳ {t['deadline'].strftime('%d.%m')}"
            lines.append(row)
    return "\n".join(lines).strip("\n")
