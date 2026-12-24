"""
Арифметика времени для инструментов агента.

Чистые функции: ни базы, ни сети, ни модели. Всё, что здесь решается,
решается одинаково на любом языке и при любом порядке слов во фразе —
поэтому оно и вынесено из промпта в код (docs/agent-spec.md, «Правила
семьи»). Проверяется tests/test_timecalc.py.

Время внутри — минуты от полуночи (0…1440). Так проще складывать,
вычитать и сравнивать интервалы, чем объектами time.
"""

from dataclasses import dataclass
from datetime import date, time, timedelta
from typing import Iterable, List, Optional, Sequence, Tuple

DAY = 1440

# Тихие часы по умолчанию, пока семья не задала свои. Повторяют то, как
# месяцами работал старый бот: часы 1–7 без части суток — вечер
# («1.30» → 13:30, «в 7» → 19:00), 8–11 — переспрос. Отсюда 08:00:
# всё до восьми утра без слова «утра» считается невозможным.
# Это не правило семьи и в базу не пишется. Своё правило тихих часов
# его заменяет.
DEFAULT_QUIET = (23 * 60, 8 * 60)

PARTS = ("morning", "afternoon", "evening", "night")


def to_min(t: time) -> int:
    return t.hour * 60 + t.minute


def to_time(m: int) -> time:
    m %= DAY
    return time(m // 60, m % 60)


def fmt(m: int) -> str:
    m %= DAY
    return f"{m // 60:02d}:{m % 60:02d}"


def parse_hhmm(s: str) -> int:
    """'07:30' → 450. ValueError на всё, что не HH:MM в пределах суток."""
    hh, mm = s.strip().split(":")
    h, m = int(hh), int(mm)
    if not (0 <= h <= 24 and 0 <= m < 60) or (h == 24 and m):
        raise ValueError(f"время вне суток: {s}")
    return h * 60 + m


# ------------------------------------------------------------------
# Дни
# ------------------------------------------------------------------

def next_weekday(today: date, weekday: int) -> date:
    """
    Ближайший такой день недели, исключая сегодня (0 = понедельник).

    9 сентября (среда) «в четверг» дало 17-е вместо 10-го — лишняя
    неделя. А «в среду», сказанное в среду, — это следующая среда:
    про сегодня говорят «сегодня».
    """
    if not 0 <= weekday <= 6:
        raise ValueError("weekday должен быть 0…6")
    delta = (weekday - today.weekday()) % 7
    return today + timedelta(days=delta or 7)


RELATIVE_DAYS = {"today": 0, "tomorrow": 1, "day_after_tomorrow": 2}


def resolve_day(today: date, *, iso: Optional[str] = None,
                weekday: Optional[int] = None,
                relative: Optional[str] = None) -> Optional[date]:
    """
    День из того, что передал агент. Ровно один способ, иначе ошибка.
    None — день не назван.
    """
    given = [x is not None for x in (iso, weekday, relative)]
    if sum(given) > 1:
        raise ValueError("укажи день одним способом: date, weekday или day")
    if iso is not None:
        return date.fromisoformat(iso)
    if weekday is not None:
        return next_weekday(today, weekday)
    if relative is not None:
        if relative not in RELATIVE_DAYS:
            raise ValueError(f"day: одно из {', '.join(RELATIVE_DAYS)}")
        return today + timedelta(days=RELATIVE_DAYS[relative])
    return None


# ------------------------------------------------------------------
# Окна и интервалы
# ------------------------------------------------------------------

def inside(m: int, start: int, end: int) -> bool:
    """
    Внутри окна [start, end), с переходом через полночь.

    Начало входит, конец — нет: «спим с 23 до 8» — 23:00 уже ночь,
    08:00 ещё нет. Боевой случай 13.12: «Nct 18.12 в 11» переспрашивал
    «11:00 или 23:00?», потому что 23:00 как край ночью не считалось.
    Запись на 23:00 почти не бывает; «в 8» по-прежнему спросит 08/20.
    """
    if start <= end:
        return start <= m < end
    return m >= start or m < end


@dataclass
class ClockResult:
    status: str                       # ok | ask | invalid
    minutes: Optional[int] = None
    options: Tuple[int, ...] = ()
    in_quiet: bool = False
    reason: str = ""


def resolve_clock(hour: int, minute: int = 0, part: Optional[str] = None,
                  quiet: Sequence[Tuple[int, int]] = (DEFAULT_QUIET,)
                  ) -> ClockResult:
    """
    Час, как его сказал человек, → точное время.

    Агент передаёт час как есть («в 7» → hour=7) и часть суток, если
    она прозвучала. Переводить 7 в 19 агент не должен: это решается
    здесь, по правилам семьи.

      * часть суток названа — она решает, даже если время попадает
        в тихие часы («в 5 утра» человек назвал сам);
      * 0 и 13–23 — уже однозначно;
      * 1–12 без части суток — два варианта; тот, что в тихих часах,
        отбрасывается. Остался один — берём. Два — спрашиваем.
        Оба в тихих часах — тоже спрашиваем.
    """
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return ClockResult("invalid", reason="час 0–23, минуты 0–59")
    if part is not None and part not in PARTS:
        return ClockResult("invalid", reason=f"part_of_day: одно из {', '.join(PARTS)}")

    def quiet_hit(m: int) -> bool:
        return any(inside(m, s, e) for s, e in quiet)

    if part is not None:
        h = hour
        if part == "morning":
            h = 0 if hour == 12 else hour
        elif part in ("afternoon", "evening"):
            h = hour if hour >= 12 else hour + 12
        elif part == "night":
            # «в 11 ночи» — 23:00, «в 2 ночи» — 02:00, «в 12 ночи» — 00:00
            h = 0 if hour == 12 else (hour if hour <= 5 or hour >= 13 else hour + 12)
        m = h * 60 + minute
        return ClockResult("ok", m, in_quiet=quiet_hit(m))

    if hour == 0 or hour >= 13:
        m = hour * 60 + minute
        return ClockResult("ok", m, in_quiet=quiet_hit(m))

    am = (0 if hour == 12 else hour) * 60 + minute
    pm = (12 if hour == 12 else hour + 12) * 60 + minute
    pair = (pm, am) if hour == 12 else (am, pm)   # полдень первым: «в 12» почти всегда день
    alive = [m for m in pair if not quiet_hit(m)]
    if len(alive) == 1:
        return ClockResult("ok", alive[0])
    return ClockResult("ask", options=tuple(sorted(pair)),
                       reason="оба варианта возможны" if alive else "оба в тихих часах")


def daytime_clock(hour: int, minute: int = 0) -> int:
    """
    A bare hour 1–12 at a doctor, a school or a kindergarten: they work in
    the daytime, so 7–11 is the morning and 12–6 the day (owner, 24.12:
    «врач, школа, садик без утра/вечера: 7–11 утро, 12–6 день, не
    спрашивай»). The caller decides that the task is such a place.
    """
    if not (1 <= hour <= 12 and 0 <= minute <= 59):
        raise ValueError("час 1–12, минуты 0–59")
    h = hour if hour >= 7 else hour + 12
    return h * 60 + minute


def block_minutes_on(day: date, block_date: Optional[date],
                     weekdays: Optional[Iterable[int]],
                     start: int, end: int) -> List[Tuple[int, int]]:
    """
    Какие минуты дня `day` занимает блок.

    Блок через полночь (сон 23:00–07:00) занимает хвост своего дня и
    начало следующего. Поэтому смотрим и на сам день, и на вчерашний.
    """
    def applies(d: date) -> bool:
        if block_date is not None:
            return d == block_date
        return d.weekday() in set(weekdays or ())

    out: List[Tuple[int, int]] = []
    if start < end:
        if applies(day):
            out.append((start, end))
    else:
        if applies(day):
            out.append((start, DAY))
        if applies(day - timedelta(days=1)) and end > 0:
            out.append((0, end))
    return out


def free_runs(busy: Iterable[Tuple[int, int]], lo: int = 0, hi: int = DAY
              ) -> List[Tuple[int, int]]:
    """Свободные промежутки внутри [lo, hi) за вычетом занятых."""
    cur = lo
    out: List[Tuple[int, int]] = []
    for s, e in sorted((max(s, lo), min(e, hi)) for s, e in busy if e > lo and s < hi):
        if s > cur:
            out.append((cur, s))
        cur = max(cur, e)
    if cur < hi:
        out.append((cur, hi))
    return out


def intersect(a: List[Tuple[int, int]], b: List[Tuple[int, int]]
              ) -> List[Tuple[int, int]]:
    """Общее свободное время двух людей."""
    out, i, j = [], 0, 0
    while i < len(a) and j < len(b):
        s, e = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if s < e:
            out.append((s, e))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return out


def slot_starts(runs: List[Tuple[int, int]], duration: int, step: int = 30
                ) -> List[int]:
    """
    Первое начало на ровной получасовой отметке в каждом промежутке,
    куда помещается дело. Одно на промежуток: десять вариантов
    «16:00, 16:30, 17:00…» из одного окна человеку не нужны.
    """
    out = []
    for s, e in runs:
        start = -(-s // step) * step
        if start + duration <= e:
            out.append(start)
    return out
