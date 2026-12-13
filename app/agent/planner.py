"""
План недели для целей: «5 раз математика с Севой по 30 минут».

Чистая логика без базы и без модели: на вход — цели, люди, занятость
по дням; на выход — предложения «день, время, кто ведёт». Сам план
ничего не записывает. Его показывают человеку, и в календарь он
попадает только после кнопки «Да» (docs/agent-spec.md, «Цели недели»).

Правила расстановки:
  * занятие ребёнка ставится, когда свободны и ребёнок, и тот, кто
    ведёт: названный в цели или любой свободный родитель;
  * между родителями нагрузка делится поровну — выбирается тот,
    у кого на этой неделе меньше занятий;
  * занятия разносятся по дням: сначала дни, где этой цели ещё нет,
    и подальше от уже занятых;
  * не больше max_per_day в день, только в окне цели (или в окне для
    занятий из правил семьи); гибкая цель при нехватке места выходит
    за окно в любое свободное время;
  * уже стоящие и сделанные на этой неделе занятия засчитываются.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from agent.timecalc import DAY, free_runs, intersect, slot_starts

Span = Tuple[int, int]

CHILD_ROLES = {"son", "daughter", "child"}
PARENT_ROLES = {"father", "mother", "parent"}


@dataclass
class Goal:
    id: int
    title: str
    per_week: int
    duration: int
    member_id: Optional[int]          # с кем или для кого
    lead_id: Optional[int]            # кто ведёт; None — любой свободный родитель
    max_per_day: int = 1
    window: Optional[Span] = None
    flexible: bool = False


@dataclass
class Session:
    goal_id: int
    title: str
    day: date
    start: int
    end: int
    member_id: Optional[int]
    lead_id: Optional[int]


@dataclass
class Plan:
    sessions: List[Session] = field(default_factory=list)
    # Сколько занятий цели не поместилось: {goal_id: число}
    missing: Dict[int, int] = field(default_factory=dict)


def _spread_order(days: Sequence[date], used: List[date], counts: Dict[date, int]
                  ) -> List[date]:
    """Дни в порядке предпочтения: меньше занятий этой цели, дальше от занятых."""
    def key(d: date):
        gap = min((abs((d - u).days) for u in used), default=7)
        return (counts.get(d, 0), -gap, d)
    return sorted(days, key=key)


def plan_week(goals: List[Goal],
              roles: Dict[int, str],
              days: List[date],
              busy: Callable[[int, date], List[Span]],
              existing: List[Tuple[int, date, Optional[int]]],
              earliest: Optional[Tuple[date, int]] = None,
              windows: Optional[Callable[[Goal, date], Optional[Span]]] = None,
              ) -> Plan:
    """
    roles     — {member_id: роль}; по ней видно ребёнка и родителей.
    days      — дни, куда можно ставить (без запретных).
    busy      — занятость человека в день, минуты [начало, конец).
    existing  — уже стоящие занятия целей: (goal_id, день, кто ведёт).
    earliest  — (сегодня, минута): раньше этого не ставим.
    windows   — окно для цели в этот день, если у цели своего нет.
    """
    plan = Plan()
    parents = sorted(m for m, r in roles.items() if r in PARENT_ROLES)
    load: Dict[int, int] = {p: 0 for p in parents}
    for _, _, lead in existing:
        if lead in load:
            load[lead] += 1
    added: Dict[Tuple[int, date], List[Span]] = {}

    def busy_now(mid: int, d: date) -> List[Span]:
        return busy(mid, d) + added.get((mid, d), [])

    def free(mid: int, d: date, lo: int, hi: int) -> List[Span]:
        if earliest and d == earliest[0]:
            lo = max(lo, earliest[1])
        return free_runs(busy_now(mid, d), lo, hi) if lo < hi else []

    for g in goals:
        done_days = [d for gid, d, _ in existing if gid == g.id]
        need = g.per_week - len(done_days)
        counts: Dict[date, int] = {}
        for d in done_days:
            counts[d] = counts.get(d, 0) + 1
        used = list(done_days)

        child = g.member_id is not None and roles.get(g.member_id) in CHILD_ROLES
        for _ in range(max(need, 0)):
            placed = False
            candidates = [d for d in days if counts.get(d, 0) < g.max_per_day]
            for d in _spread_order(candidates, used, counts):
                win = g.window or (windows(g, d) if windows else None)
                tries = [win or (0, DAY)]
                if g.flexible and win:
                    tries.append((0, DAY))
                for lo, hi in tries:
                    base = (free(g.member_id, d, lo, hi) if g.member_id is not None
                            else [(lo, hi)])
                    leads: List[Optional[int]]
                    if g.lead_id:
                        leads = [g.lead_id]
                    elif child:
                        leads = sorted(parents, key=lambda p: (load[p], p))
                    else:
                        leads = [None]
                    for lead in leads:
                        runs = intersect(base, free(lead, d, lo, hi)) if lead else base
                        if g.member_id is None and lead is None:
                            runs = []          # не с кем и не для кого — ставить некуда
                        starts = slot_starts(runs, g.duration)
                        if not starts:
                            continue
                        s = starts[0]
                        span = (s, s + g.duration)
                        for who in (g.member_id, lead):
                            if who is not None:
                                added.setdefault((who, d), []).append(span)
                        plan.sessions.append(Session(g.id, g.title, d, s, s + g.duration,
                                                     g.member_id, lead))
                        if lead in load:
                            load[lead] += 1
                        counts[d] = counts.get(d, 0) + 1
                        used.append(d)
                        placed = True
                        break
                    if placed:
                        break
                if placed:
                    break
            if not placed:
                plan.missing[g.id] = plan.missing.get(g.id, 0) + 1

    plan.sessions.sort(key=lambda s: (s.day, s.start))
    return plan


def week_days(ref: date, today: date) -> List[date]:
    """Дни недели, в которую попадает ref, начиная не раньше сегодня."""
    mon = ref - timedelta(days=ref.weekday())
    return [mon + timedelta(days=i) for i in range(7) if mon + timedelta(days=i) >= today]
