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
