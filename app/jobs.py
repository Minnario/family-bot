"""
Jobs the app needs without the Telegram bot (night 24.12, step 1).

Telegram will be switched off, and with it the bot's JobQueue
(scheduler.register_jobs). This small process does the work the app
depends on, on its own (deploy/familybot-jobs.service):

  * expands the weekly series of every family: at start and every day
    at EXPAND_AT;
  * the app's push notifications every minute (app/push.py), only with
    APP_PUSH=on in .env;
  * deletes the families closed more than 30 days ago (DELETE /family)
    and the Telegram history older than 60 days (not the app's chat),
    once a day with the expansion.

Next to the running bot it is harmless: the bot expands too, and the
unique index (template_id, series_day) lets only one insert of a day
win (tests/test_jobs.py runs both at once). The bot sends to Telegram,
this process to phones: no message is sent twice by the two.

A failure in one family never stops the others: every family is its own
call in its own transaction. A restart loses nothing: expansion runs
again at start (idempotent), push keeps its state in the database
(push_outbox), never in memory.

    cd app && python3 jobs.py            # the loop, as the service runs it
    cd app && python3 jobs.py expand     # one expansion, then exit
"""

import logging
import os
import signal
import sys
import time
# datetime's time as dtime: a plain `time` here would hide the time module
# the loop sleeps with (review 24.12: the service crashed after one tick).
from datetime import date, datetime, timedelta, timezone
from datetime import time as dtime
from pathlib import Path
from typing import Callable, Dict, List, Optional

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).parent))

ROOT = Path(__file__).parent.parent
load_dotenv(ROOT / ".env")

import db  # noqa: E402
from parser import TZ  # noqa: E402

log = logging.getLogger("jobs")

# The same hour as the bot's nightly expansion (scheduler.EXPAND_AT): the
# tasks of today exist before the first morning digest. Not imported:
# scheduler pulls in the Telegram library, this process needs none.
EXPAND_AT = dtime(3, 30)
# A family whose expansion failed is tried again after this long, not tomorrow.
RETRY_AFTER = timedelta(minutes=15)

TICK_S = 60


def family_ids() -> List[int]:
    """Families whose series are expanded and who may get push (closed ones not)."""
    with db.connect() as c:
        return [r["id"] for r in c.execute(
            "SELECT id FROM families WHERE closed_at IS NULL ORDER BY id").fetchall()]


def expand_all(today: date, only: Optional[List[int]] = None) -> Dict[int, int]:
    """
    Expand the series of every family from today, one family at a time.
    Returns family id -> tasks created; a family that failed is logged
    and missing from the result, the next ones still run.
    """
    made: Dict[int, int] = {}
    for fid in (only if only is not None else family_ids()):
        try:
            made[fid] = db.expand_templates(today, db.EXPAND_DAYS, family_id=fid)
        except Exception:
            log.exception("series of family %s not expanded", fid)
    total = sum(made.values())
    if total:
        log.info("series expanded: %d tasks", total)
    return made


OUTBOX_KEEP_DAYS = 30


def purge_outbox() -> int:
    """Push rows older than OUTBOX_KEEP_DAYS: their keys (a day and a time) never come again."""
    with db.connect() as c:
        return c.execute(f"DELETE FROM push_outbox WHERE due_at < NOW() - INTERVAL "
                         f"'{OUTBOX_KEEP_DAYS} days' AND status <> 'queued'").rowcount


# The Telegram history is kept this long (owner, 24.12; the agreement of
# 60 days in db/schema.sql, «Чистка истории»).
HISTORY_KEEP_DAYS = 60


def purge_history() -> Dict[str, int]:
    """
    Telegram messages older than HISTORY_KEEP_DAYS: the journal
    (message_log) and the agent's chat history (agent_messages).

    The app's chat is not touched (owner, 24.12): app_chat_messages is
    another table, and its turns in message_log have chat_id 0
    (api/chat.LOG_CHAT_ID).

    The newest message each person wrote stays, however old: Ostin
    introduces himself once per person (store.has_spoken), not again
    after two quiet months.
    """
    keep = f"INTERVAL '{HISTORY_KEEP_DAYS} days'"
    with db.connect() as c:
        log_n = c.execute(f"DELETE FROM message_log WHERE created_at < NOW() - {keep} "
                          f"AND chat_id <> 0").rowcount
        msg_n = c.execute(f"""
            DELETE FROM agent_messages
             WHERE created_at < NOW() - {keep}
               AND id NOT IN (SELECT max(id) FROM agent_messages
                               WHERE role = 'user' AND member_id IS NOT NULL
                               GROUP BY member_id)
        """).rowcount
    if log_n or msg_n:
        log.info("history purged: message_log %s, agent_messages %s", log_n, msg_n)
    return {"message_log": log_n, "agent_messages": msg_n}


def purge_closed() -> List[int]:
    """
    The daily clean-ups: old previews, push rows and Telegram history, and
    the families closed more than 30 days ago, deleted for real (DELETE /family).
    """
    from api import accounts
    # Each clean-up on its own: one failing never skips the others.
    for name, fn in (("previews", accounts.purge_previews), ("push outbox", purge_outbox),
                     ("history", purge_history)):
        try:
            fn()
        except Exception:
            log.exception("%s not purged", name)
    try:
        gone = accounts.purge_closed_families()
    except Exception:
        log.exception("closed families not purged")
        return []
    if gone:
        log.info("closed families deleted for good: %s", gone)
    return gone


def push_on() -> bool:
    return os.environ.get("APP_PUSH", "").strip().lower() in ("on", "1", "true", "yes")


class Runner:
    """
    One tick a minute. The only state in memory is the day of the last
    expansion: after a restart it is None, so the first tick expands.
    """

    def __init__(self, push: Optional[Callable[[datetime], None]] = None) -> None:
        self.expanded: Optional[date] = None
        self.retry_at: Optional[datetime] = None
        self.failed: Optional[List[int]] = None     # families to try again
        self.failed_day: Optional[date] = None
        self.purged: Optional[date] = None
        self.push = push

    def tick(self, now_utc: Optional[datetime] = None) -> None:
        now_utc = now_utc or datetime.now(timezone.utc)
        local = now_utc.astimezone(TZ)
        due = self.expanded is None or (local.date() != self.expanded
                                        and local.time() >= EXPAND_AT)
        if due and (self.retry_at is None or now_utc >= self.retry_at):
            # A database outage or one family's bad row: logged, tried again
            # in RETRY_AFTER, and push still runs below (review 24.12).
            # A retry the same day: only the families that failed.
            # The next day starts over with every family, whatever still fails.
            if self.failed_day != local.date():
                self.failed = None
            retry = self.failed if self.retry_at is not None else None
            try:
                want = retry if retry is not None else family_ids()
                made = expand_all(local.date(), only=want)
                failed: Optional[List[int]] = [f for f in want if f not in made]
            except Exception:
                log.exception("series expansion failed")
                failed = None                          # the list itself failed: all again
            if failed is None or failed:
                self.retry_at = now_utc + RETRY_AFTER
                self.failed = failed
                self.failed_day = local.date()
            else:
                self.retry_at = None
                self.failed = None
                self.expanded = local.date()
        # Once a day, whatever the expansion did: one broken family must not
        # keep closed families from being deleted (review 24.12).
        if self.purged != local.date() and (self.purged is None or local.time() >= EXPAND_AT):
            purge_closed()
            self.purged = local.date()
        if self.push is not None:
            try:
                self.push(now_utc)
            except Exception:
                log.exception("push tick failed")


def _push_tick() -> Optional[Callable[[datetime], None]]:
    if not push_on():
        log.info("push is off (APP_PUSH)")
        return None
    import push
    return push.tick


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s %(message)s")
    # httpx and requests log full URLs; nothing secret there, but quiet.
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    if len(sys.argv) > 1 and sys.argv[1] == "expand":
        print(expand_all(datetime.now(TZ).date()))
        return
    stop = {"now": False}

    def on_term(*_):
        stop["now"] = True

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    runner = Runner(_push_tick())
    log.info("jobs started: series at start and at %s, push %s",
             EXPAND_AT.strftime("%H:%M"), "on" if runner.push else "off")
    while not stop["now"]:
        runner.tick()
        # Sleep to the next tick in small steps, so SIGTERM ends at once.
        end = time.monotonic() + TICK_S
        while not stop["now"] and time.monotonic() < end:
            time.sleep(1)
    log.info("jobs stopped")


if __name__ == "__main__":
    main()
