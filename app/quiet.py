"""
Quiet hours of a family and of one person: when nothing is sent.

One rule for the bot's reminders (scheduler.py) and the app's push
(push.py). The family's own rule (family_rules, kind quiet_hours, no
member), else the default 23:00–08:00 of timecalc. For push, the
person's own quiet hours (a rule with their member_id) are added.
"""

from typing import List, Optional, Tuple

from agent import store
from agent.timecalc import DEFAULT_QUIET, inside, to_min

Range = Tuple[int, int]


def ranges(fid: int, member_id: Optional[int] = None) -> List[Range]:
    """Quiet windows in minutes of the day [start, end), across midnight allowed."""
    rules = [r for r in store.rules(fid) if r["kind"] == "quiet_hours"]
    family = [(to_min(r["time_start"]), to_min(r["time_end"]))
              for r in rules if r["member_id"] is None] or [DEFAULT_QUIET]
    own = [(to_min(r["time_start"]), to_min(r["time_end"]))
           for r in rules if member_id is not None and r["member_id"] == member_id]
    return family + own


def hit(minute: float, windows: List[Range]) -> Optional[Range]:
    """The window this minute falls in, or None."""
    for s, e in windows:
        if inside(int(minute), s, e):
            return (s, e)
    return None


def is_quiet(fid: int, minute: float) -> bool:
    """Inside the family's quiet hours (the bot's rule: the family only)."""
    return hit(minute, ranges(fid)) is not None
