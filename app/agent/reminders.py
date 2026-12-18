"""
Какие напоминания у дела — правила по умолчанию и настройки людей.

15.12 Вова: «по умолчанию за час, за 10 минут и в момент начала;
смены и дела с промежутком — только за час. Если человек сказал, какие
напоминания ему нужны, — его дела подстраиваются».

Порядок: своя настройка человека → настройка семьи → по умолчанию.
Настройка действует на все дела человека, и новые, и уже стоящие:
решение принимается в момент отправки, а не при создании дела.
"""

from typing import Dict, Iterable, List, Optional, Sequence

# point — дело с одним временем («в 16:00»);
# range — дело с промежутком («с 16 до 18») и смены, школа, «занят».
DEFAULT_LEADS: Dict[str, List[int]] = {"point": [60, 10, 0], "range": [60]}

# Сколько минут можно выбрать. Для каждой есть вид в reminder_kind
# (миграции 001 и 009) — без него напоминание не записать.
ALLOWED = (0, 5, 10, 15, 20, 30, 45, 60, 90, 120, 180)

# Ширина окна ступени, минут: опрос раз в минуту, окно в две минуты
# не даёт ступени проскочить между проверками (как в scheduler).
WINDOW = 2


def applies_to(time_end) -> str:
    return "range" if time_end else "point"


def leads_for(prefs: Iterable[Dict], member_id: Optional[int], kind: str) -> List[int]:
    """Минуты напоминаний для дела этого человека (или общего, member_id=None)."""
    own = family = None
    for p in prefs:
        if p["applies_to"] != kind:
            continue
        if member_id is not None and p["member_id"] == member_id:
            own = p
        elif p["member_id"] is None:
            family = p
    chosen = own or family
    return sorted(chosen["leads"], reverse=True) if chosen else list(DEFAULT_LEADS[kind])


def leads_for_task(prefs: Iterable[Dict], task: Dict) -> List[int]:
    """
    Reminders of one task: its own list wins (migration 013: "only at the
    start for the balloon task"), else the person's, family's or default.
    An empty own list means no reminders at all.
    """
    own = task.get("reminder_leads")
    if own is not None:
        return sorted({int(x) for x in own}, reverse=True)
    return leads_for(prefs, task.get("member_id"), applies_to(task.get("time_end")))


def due_lead(left_min: float, leads: Sequence[int]) -> Optional[int]:
    """
    Какая ступень наступила при таком остатке до начала.

    Ступень ловится в окне (lead − 2, lead]: «за час» — при остатке от
    58 до 60 минут. Прошедшее окно не догоняется: «через час» за сорок
    минут до начала хуже, чем промолчать.
    """
    for lead in sorted(leads, reverse=True):
        if lead - WINDOW < left_min <= lead:
            return lead
    return None


def kind_name(lead: int) -> str:
    return "start" if lead == 0 else f"lead_{lead}"


def label(kind: str, ru: bool = True) -> str:
    """«⏰ через 1 час», «⏰ через 15 минут», «🔔 сейчас»."""
    if kind == "start":
        return "🔔 сейчас" if ru else "🔔 now"
    m = int(kind.split("_")[1])
    if ru:
        if m % 60 == 0:
            h = m // 60
            return f"⏰ через {h} час" + ("" if h == 1 else ("а" if h < 5 else "ов"))
        if m == 90:
            return "⏰ через 1,5 часа"
        return f"⏰ через {m} минут"
    if m % 60 == 0:
        h = m // 60
        return f"⏰ in {h} hour" + ("" if h == 1 else "s")
    return f"⏰ in {m} min"


def describe(leads: Sequence[int], ru: bool = True) -> str:
    """Для ответа человеку: «за 1 час, за 10 минут и в момент начала»."""
    if not leads:
        return "без напоминаний" if ru else "no reminders"
    parts = []
    for m in sorted(leads, reverse=True):
        if m == 0:
            parts.append("в момент начала" if ru else "at the start")
        elif m % 60 == 0:
            parts.append(f"за {m // 60} ч" if ru else f"{m // 60} h before")
        else:
            parts.append(f"за {m} мин" if ru else f"{m} min before")
    return ", ".join(parts)
