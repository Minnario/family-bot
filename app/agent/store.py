"""
SQL агента. Единственное место, где агент ходит в базу.

Каждый запрос получает family_id и фильтрует по нему. Это и есть
защита «агент видит только свою семью»: она стоит в базе, а не в
промпте, и модель обойти её не может, как бы её ни просили.

Соединение — то же, что у старого бота (db.connect): строки приходят
словарями, транзакция закрывается на выходе из with.
"""

import json
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from db import connect

Row = Dict[str, Any]


# ------------------------------------------------------------------
# Семья
# ------------------------------------------------------------------

def family(fid: int) -> Optional[Row]:
    with connect() as c:
        return c.execute("SELECT * FROM families WHERE id = %s", (fid,)).fetchone()


def members(fid: int) -> List[Row]:
    with connect() as c:
        return c.execute("""
            SELECT * FROM members WHERE family_id = %s AND removed_at IS NULL
             ORDER BY sort_order, id
        """, (fid,)).fetchall()


def member_by_telegram(tg_user_id: int) -> Optional[Row]:
    with connect() as c:
        return c.execute("SELECT * FROM members WHERE telegram_user_id = %s "
                         "AND removed_at IS NULL", (tg_user_id,)).fetchone()


def update_member(fid: int, mid: int, fields: Dict[str, Any]) -> Optional[Row]:
    allowed = {"age", "aliases"}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets:
        return None
    cols = ", ".join(f"{k} = %({k})s" for k in sets)
    with connect() as c:
        return c.execute(f"""
            UPDATE members SET {cols}
             WHERE id = %(mid)s AND family_id = %(fid)s
            RETURNING *
        """, {**sets, "mid": mid, "fid": fid}).fetchone()


def rules(fid: int) -> List[Row]:
    with connect() as c:
        return c.execute("""
            SELECT * FROM family_rules
             WHERE family_id = %s AND active ORDER BY id
        """, (fid,)).fetchall()


def insert_rule(fid: int, r: Dict[str, Any]) -> Row:
    with connect() as c:
        return c.execute("""
            INSERT INTO family_rules
                (family_id, member_id, kind, time_start, time_end, weekdays, source_text)
            VALUES (%(fid)s, %(member_id)s, %(kind)s, %(time_start)s,
                    %(time_end)s, %(weekdays)s::SMALLINT[], %(source_text)s)
            RETURNING *
        """, {"fid": fid, **r}).fetchone()


def goals(fid: int) -> List[Row]:
    with connect() as c:
        return c.execute("""
            SELECT * FROM goals WHERE family_id = %s AND active ORDER BY id
        """, (fid,)).fetchall()


def insert_goal(fid: int, g: Dict[str, Any]) -> Row:
    with connect() as c:
        return c.execute("""
            INSERT INTO goals
                (family_id, title, member_id, lead_member_id, per_week,
                 duration_min, max_per_day, window_start, window_end, flexible)
            VALUES (%(fid)s, %(title)s, %(member_id)s, %(lead_member_id)s,
                    %(per_week)s, %(duration_min)s, %(max_per_day)s,
                    %(window_start)s, %(window_end)s, %(flexible)s)
            RETURNING *
        """, {"fid": fid, **g}).fetchone()


# ------------------------------------------------------------------
# Блоки
# ------------------------------------------------------------------

def blocks(fid: int, member_ids: Optional[List[int]] = None) -> List[Row]:
    """Все блоки семьи или только нужных людей. Их немного — фильтр по
    датам делает timecalc, с учётом перехода через полночь."""
    with connect() as c:
        if member_ids is None:
            return c.execute("SELECT * FROM blocks WHERE family_id = %s ORDER BY id",
                             (fid,)).fetchall()
        return c.execute("""
            SELECT * FROM blocks WHERE family_id = %s AND member_id = ANY(%s) ORDER BY id
        """, (fid, member_ids)).fetchall()


def insert_block(fid: int, b: Dict[str, Any]) -> Row:
    with connect() as c:
        return c.execute("""
            INSERT INTO blocks
                (family_id, member_id, kind, title, weekdays, date, time_start, time_end)
            VALUES (%(fid)s, %(member_id)s, %(kind)s, %(title)s,
                    %(weekdays)s::SMALLINT[], %(date)s, %(time_start)s, %(time_end)s)
            RETURNING *
        """, {"fid": fid, **b}).fetchone()


def delete_block(fid: int, bid: int) -> Optional[Row]:
    with connect() as c:
        return c.execute("""
            DELETE FROM blocks WHERE id = %s AND family_id = %s RETURNING *
        """, (bid, fid)).fetchone()


# ------------------------------------------------------------------
# Дела
# ------------------------------------------------------------------

_TASK_COLS = """
    t.id, t.title, t.list, t.date, t.deadline, t.time_mode, t.time_start,
    t.time_end, t.daypart, t.status, t.template_id, t.goal_id,
    t.member_id, t.partner_member_id, m.name AS member, p.name AS partner,
    t.reminder_leads, t.urgent, t.completed_at, t.created_at
"""
_TASK_FROM = """
    FROM tasks t
    LEFT JOIN members m ON m.id = t.member_id
    LEFT JOIN members p ON p.id = t.partner_member_id
"""


def tasks_between(fid: int, d1: date, d2: date,
                  member_id: Optional[int] = None,
                  statuses: Tuple[str, ...] = ("pending",)) -> List[Row]:
    """Dated tasks of the family. statuses: the app's /today also shows done ones."""
    with connect() as c:
        return c.execute(f"""
            SELECT {_TASK_COLS} {_TASK_FROM}
             WHERE t.family_id = %(fid)s AND t.status::text = ANY(%(st)s)
               AND t.date BETWEEN %(d1)s AND %(d2)s
               AND (%(mid)s::int IS NULL
                    OR t.member_id = %(mid)s OR t.partner_member_id = %(mid)s)
             ORDER BY t.date, t.time_start NULLS LAST, t.id
        """, {"fid": fid, "d1": d1, "d2": d2, "mid": member_id,
              "st": list(statuses)}).fetchall()


def undated_tasks(fid: int, member_id: Optional[int] = None,
                  statuses: Tuple[str, ...] = ("pending",)) -> List[Row]:
    """Дела без даты (вкладка Tasks) и ежедневные. statuses: the app also lists done ones."""
    with connect() as c:
        return c.execute(f"""
            SELECT {_TASK_COLS} {_TASK_FROM}
             WHERE t.family_id = %(fid)s AND t.status::text = ANY(%(st)s) AND t.date IS NULL
               AND (%(mid)s::int IS NULL OR t.member_id = %(mid)s)
             ORDER BY t.list, t.deadline NULLS LAST, t.id
        """, {"fid": fid, "mid": member_id, "st": list(statuses)}).fetchall()


def set_urgent(fid: int, tid: int, urgent: bool) -> Optional[int]:
    """Urgent flag from the app, whatever the status (a done task can be unmarked too)."""
    with connect() as c:
        row = c.execute("""
            UPDATE tasks SET urgent = %s WHERE id = %s AND family_id = %s RETURNING id
        """, (urgent, tid, fid)).fetchone()
        return row["id"] if row else None


def title_mentions(fid: int, word: str) -> bool:
    """Some task or weekly-rule title of the family has `word` in it (any case)."""
    pat = "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    with connect() as c:
        return c.execute(
            "SELECT (EXISTS (SELECT 1 FROM tasks WHERE family_id = %s AND title ILIKE %s)"
            " OR EXISTS (SELECT 1 FROM task_templates WHERE family_id = %s AND title ILIKE %s))"
            " AS hit", (fid, pat, fid, pat)).fetchone()["hit"]


def find_tasks(fid: int, query: str, today: date, limit: int = 10) -> List[Row]:
    """
    Открытые дела по словам из названия.

    Сгоревшие занятия правил недели (carry_over = FALSE, дата в прошлом)
    не возвращаются: 23 ноября из-за них переспрос «какую тренировку
    отменить?» предлагал даты из прошлого.
    """
    with connect() as c:
        # One row per series: its next open day (owner, 18.12: 14 days of an
        # 08:00 series filled the 10-row limit and hid the 16:30 and 19:30
        # every-day tasks, so the bot said they were not there).
        return c.execute(f"""
            SELECT * FROM (
                SELECT {_TASK_COLS},
                       row_number() OVER (
                           PARTITION BY COALESCE(t.template_id, -t.id)
                           ORDER BY t.date NULLS FIRST, t.time_start NULLS LAST, t.id) AS rn
                  {_TASK_FROM}
                 WHERE t.family_id = %(fid)s AND t.status = 'pending'
                   AND t.title ILIKE %(q)s
                   AND (t.carry_over OR t.list = 'daily' OR t.date IS NULL
                        OR t.date >= %(today)s)
            ) x WHERE rn = 1
             ORDER BY date NULLS LAST, time_start NULLS LAST, id
             LIMIT %(limit)s
        """, {"fid": fid, "q": f"%{query}%", "today": today, "limit": limit}).fetchall()


def get_task(fid: int, tid: int) -> Optional[Row]:
    with connect() as c:
        return c.execute(f"""
            SELECT {_TASK_COLS} {_TASK_FROM} WHERE t.id = %s AND t.family_id = %s
        """, (tid, fid)).fetchone()


def insert_task(fid: int, t: Dict[str, Any]) -> int:
    row = {"member_id": None, "partner_member_id": None, "date": None,
           "deadline": None, "time_start": None, "time_end": None,
           "daypart": None, "goal_id": None, "reminder_leads": None, "urgent": False, **t}
    row["carry_over"] = row["list"] != "daily"
    with connect() as c:
        return c.execute("""
            INSERT INTO tasks
                (family_id, member_id, partner_member_id, title, list, date,
                 deadline, time_mode, time_start, time_end, daypart, goal_id, carry_over,
                 reminder_leads, urgent)
            VALUES (%(fid)s, %(member_id)s, %(partner_member_id)s, %(title)s,
                    %(list)s, %(date)s, %(deadline)s, %(time_mode)s,
                    %(time_start)s, %(time_end)s, %(daypart)s, %(goal_id)s,
                    %(carry_over)s, %(reminder_leads)s::SMALLINT[], %(urgent)s)
            RETURNING id
        """, {"fid": fid, **row}).fetchone()["id"]


def same_task(fid: int, row: Dict[str, Any]) -> Optional[int]:
    """
    Открытое дело с тем же названием, днём, временем и человеком.
    Боевой случай 15.12: модель решила, что прошлые дела «не создались»,
    и создала их ещё 2–3 раза — в сводке по четыре одинаковые строки.
    """
    with connect() as c:
        row = c.execute("""
            SELECT id FROM tasks
             WHERE family_id = %(fid)s AND status = 'pending'
               AND lower(btrim(title)) = lower(btrim(%(title)s))
               AND list = %(list)s
               AND date IS NOT DISTINCT FROM %(day)s
               AND time_start IS NOT DISTINCT FROM %(ts)s
               AND time_end IS NOT DISTINCT FROM %(te)s
               AND daypart IS NOT DISTINCT FROM %(dp)s
               AND deadline IS NOT DISTINCT FROM %(dl)s
               AND member_id IS NOT DISTINCT FROM %(mid)s
               AND partner_member_id IS NOT DISTINCT FROM %(pid)s
             ORDER BY id LIMIT 1
        """, {"fid": fid, "title": row["title"], "list": row["list"], "day": row["date"],
              "ts": row.get("time_start"), "te": row.get("time_end"),
              "dp": row.get("daypart"), "dl": row.get("deadline"),
              "mid": row.get("member_id"), "pid": row.get("partner_member_id")}).fetchone()
    return row["id"] if row else None


_UPDATABLE = {"title", "member_id", "partner_member_id", "list", "date",
              "deadline", "time_mode", "time_start", "time_end", "daypart",
              "reminder_leads", "urgent"}


def update_task(fid: int, tid: int, fields: Dict[str, Any],
                postponed: bool = False) -> Optional[int]:
    sets = {k: v for k, v in fields.items() if k in _UPDATABLE}
    parts = [f"{k} = %({k})s" + ("::SMALLINT[]" if k == "reminder_leads" else "") for k in sets]
    if postponed:
        parts.append("postponed_count = postponed_count + 1")
    if not parts:
        return tid
    with connect() as c:
        row = c.execute(f"""
            UPDATE tasks SET {", ".join(parts)}
             WHERE id = %(tid)s AND family_id = %(fid)s AND status = 'pending'
            RETURNING id
        """, {**sets, "tid": tid, "fid": fid}).fetchone()
        return row["id"] if row else None


def set_status(fid: int, tids: List[int], status: str) -> List[int]:
    with connect() as c:
        rows = c.execute("""
            UPDATE tasks SET status = %s, completed_at = NOW()
             WHERE id = ANY(%s) AND family_id = %s AND status = 'pending'
            RETURNING id
        """, (status, tids, fid)).fetchall()
        return [r["id"] for r in rows]


# ------------------------------------------------------------------
# Серии (правила недели)
# ------------------------------------------------------------------

def get_template(fid: int, tpl_id: int) -> Optional[Row]:
    with connect() as c:
        return c.execute("""
            SELECT tt.*, m.name AS member FROM task_templates tt
              LEFT JOIN members m ON m.id = tt.member_id
             WHERE tt.id = %s AND tt.family_id = %s
        """, (tpl_id, fid)).fetchone()


def insert_template(fid: int, t: Dict[str, Any]) -> int:
    with connect() as c:
        return c.execute("""
            INSERT INTO task_templates
                (family_id, member_id, title, weekdays, time_mode,
                 time_start, time_end, daypart, reminder_leads, start_date, end_date)
            VALUES (%(fid)s, %(member_id)s, %(title)s, %(weekdays)s::SMALLINT[],
                    %(time_mode)s, %(time_start)s, %(time_end)s, %(daypart)s,
                    %(reminder_leads)s::SMALLINT[], %(start_date)s, %(end_date)s)
            RETURNING id
        """, {"fid": fid, "time_end": None, "daypart": None, "reminder_leads": None,
              "start_date": None, "end_date": None, **t}).fetchone()["id"]


_TPL_UPDATABLE = {"reminder_leads", "start_date", "end_date"}


def update_template(fid: int, tpl_id: int, fields: Dict[str, Any], today: date) -> int:
    """
    Change a series and bring its open days from today on in line: they get
    the new reminders; days outside the new period are cancelled. One
    transaction. Returns how many days were cancelled.
    """
    bad = set(fields) - _TPL_UPDATABLE
    if bad:
        raise ValueError(f"not updatable: {bad}")
    sets = ", ".join(f"{k} = %({k})s" + ("::SMALLINT[]" if k == "reminder_leads" else "")
                     for k in fields)
    args = {"fid": fid, "id": tpl_id, "today": today, **fields}
    with connect() as c:
        tpl = c.execute(f"""
            UPDATE task_templates SET {sets}
             WHERE id = %(id)s AND family_id = %(fid)s
            RETURNING start_date, end_date, reminder_leads
        """, args).fetchone()
        if tpl is None:
            return 0
        if "reminder_leads" in fields:
            c.execute("""
                UPDATE tasks SET reminder_leads = %(r)s::SMALLINT[]
                 WHERE template_id = %(id)s AND family_id = %(fid)s
                   AND status = 'pending' AND date >= %(today)s
            """, {"r": tpl["reminder_leads"], "id": tpl_id, "fid": fid, "today": today})
        n = c.execute("""
            UPDATE tasks SET status = 'cancelled', completed_at = NOW()
             WHERE template_id = %(id)s AND family_id = %(fid)s
               AND status = 'pending' AND date >= %(today)s
               AND ((%(s)s::date IS NOT NULL AND date < %(s)s::date)
                    OR (%(e)s::date IS NOT NULL AND date > %(e)s::date))
        """, {"id": tpl_id, "fid": fid, "today": today,
              "s": tpl["start_date"], "e": tpl["end_date"]}).rowcount
    return n


def future_instances(fid: int, tpl_id: int, since: date) -> int:
    with connect() as c:
        return c.execute("""
            SELECT count(*) AS n FROM tasks
             WHERE family_id = %s AND template_id = %s
               AND date >= %s AND status = 'pending'
        """, (fid, tpl_id, since)).fetchone()["n"]


def drop_series(fid: int, tpl_id: int, since: date) -> int:
    """
    Удаляет правило и его будущие незакрытые экземпляры.

    Сначала экземпляры, потом правило: обратный порядок не сработает —
    ON DELETE SET NULL отвяжет задачи, и найти их по template_id будет
    уже нельзя. Прошедшие и закрытые остаются: это история, а не план.
    """
    with connect() as c:
        n = c.execute("""
            DELETE FROM tasks
             WHERE family_id = %s AND template_id = %s
               AND date >= %s AND status = 'pending'
        """, (fid, tpl_id, since)).rowcount
        c.execute("DELETE FROM task_templates WHERE id = %s AND family_id = %s",
                  (tpl_id, fid))
        return n


# ------------------------------------------------------------------
# Подтверждения
# ------------------------------------------------------------------

def insert_pending(fid: int, mid: Optional[int], kind: str,
                   payload: Dict[str, Any], summary: str) -> int:
    with connect() as c:
        return c.execute("""
            INSERT INTO pending_actions (family_id, member_id, kind, payload, summary)
            VALUES (%s, %s, %s, %s::jsonb, %s) RETURNING id
        """, (fid, mid, kind, json.dumps(payload, default=str), summary)).fetchone()["id"]


def pending_summary(fid: int, action_id: int) -> str:
    """What a proposal says («Add work for Vova: Thu 24.12 07:00–13:00 …»), for the history."""
    with connect() as c:
        row = c.execute("SELECT summary FROM pending_actions WHERE id = %s AND family_id = %s",
                        (action_id, fid)).fetchone()
        return row["summary"] if row else ""


def take_pending(fid: int, action_id: int, resolution: str) -> Optional[Row]:
    """
    Закрывает ожидающее действие и возвращает его — один раз.

    Двойное нажатие на «Да» не выполнит удаление дважды: второй вызов
    не найдёт открытой строки. Просроченное закрывается как expired
    и не выполняется.
    """
    with connect() as c:
        row = c.execute("""
            UPDATE pending_actions
               SET resolved_at = NOW(),
                   resolution = CASE WHEN expires_at < NOW() THEN 'expired' ELSE %s END
             WHERE id = %s AND family_id = %s AND resolved_at IS NULL
            RETURNING *
        """, (resolution, action_id, fid)).fetchone()
        return row


def reopen_pending(fid: int, action_id: int) -> None:
    """Undo take_pending() after a failed action, so it can be confirmed again."""
    with connect() as c:
        c.execute("""UPDATE pending_actions SET resolved_at = NULL, resolution = NULL
                      WHERE id = %s AND family_id = %s AND resolution = 'confirmed'""",
                  (action_id, fid))


def insert_tasks(fid: int, rows: List[Dict[str, Any]]) -> List[int]:
    """Несколько дел одной транзакцией: план недели ставится целиком или никак."""
    ids = []
    with connect() as c:
        for t in rows:
            row = {"member_id": None, "partner_member_id": None, "date": None,
                   "deadline": None, "time_start": None, "time_end": None,
                   "daypart": None, "goal_id": None, **t}
            row["carry_over"] = row["list"] != "daily"
            ids.append(c.execute("""
                INSERT INTO tasks
                    (family_id, member_id, partner_member_id, title, list, date,
                     deadline, time_mode, time_start, time_end, daypart, goal_id, carry_over)
                VALUES (%(fid)s, %(member_id)s, %(partner_member_id)s, %(title)s,
                        %(list)s, %(date)s, %(deadline)s, %(time_mode)s,
                        %(time_start)s, %(time_end)s, %(daypart)s, %(goal_id)s,
                        %(carry_over)s)
                RETURNING id
            """, {"fid": fid, **row}).fetchone()["id"])
    return ids


def goal_sessions(fid: int, d1: date, d2: date) -> List[Row]:
    """Занятия целей за период: открытые и уже сделанные — обе считаются."""
    with connect() as c:
        return c.execute("""
            SELECT id, goal_id, date, status, member_id, partner_member_id
              FROM tasks
             WHERE family_id = %s AND goal_id IS NOT NULL
               AND date BETWEEN %s AND %s AND status IN ('pending', 'done')
        """, (fid, d1, d2)).fetchall()


def update_goal(fid: int, gid: int, active: bool) -> Optional[Row]:
    with connect() as c:
        return c.execute("""
            UPDATE goals SET active = %s WHERE id = %s AND family_id = %s RETURNING *
        """, (active, gid, fid)).fetchone()


def set_digest(fid: int, kind: str, at: Optional[Any]) -> Row:
    col = {"morning": "morning_digest", "evening": "evening_digest"}[kind]
    with connect() as c:
        return c.execute(f"UPDATE families SET {col} = %s WHERE id = %s RETURNING *",
                         (at, fid)).fetchone()


# ------------------------------------------------------------------
# Чаты, участники в Telegram, история разговора
# ------------------------------------------------------------------

def family_by_chat(chat_id: int) -> Optional[int]:
    with connect() as c:
        row = c.execute("SELECT family_id FROM family_chats WHERE chat_id = %s",
                        (chat_id,)).fetchone()
        return row["family_id"] if row else None


def link_chat(chat_id: int, fid: int, is_main: bool = False) -> None:
    """Привязать чат к семье. Уже привязанный к другой семье не трогается."""
    with connect() as c:
        c.execute("""
            INSERT INTO family_chats (chat_id, family_id, is_main)
            SELECT %(chat)s, %(fid)s,
                   %(main)s AND NOT EXISTS (
                       SELECT 1 FROM family_chats WHERE family_id = %(fid)s AND is_main)
            ON CONFLICT (chat_id) DO NOTHING
        """, {"chat": chat_id, "fid": fid, "main": is_main})


def main_chats() -> List[Row]:
    """Основные группы семей — туда идут сводки."""
    with connect() as c:
        return c.execute("""
            SELECT fc.chat_id, f.* FROM family_chats fc
              JOIN families f ON f.id = fc.family_id
             WHERE fc.is_main ORDER BY f.id
        """).fetchall()


def unlinked_members(fid: int) -> List[Row]:
    """Кого ещё можно выбрать в «Кто ты?»: с правом писать и без привязки."""
    with connect() as c:
        return c.execute("""
            SELECT * FROM members
             WHERE family_id = %s AND telegram_user_id IS NULL AND can_message_agent
               AND removed_at IS NULL
             ORDER BY sort_order, id
        """, (fid,)).fetchall()


def claim_member(fid: int, mid: int, tg_user_id: int) -> Optional[Row]:
    """
    Привязать Telegram-пользователя к участнику — только свободного.

    Условие в самом UPDATE: если двое одновременно нажмут одно имя,
    выиграет первый, второй получит None. Человек, уже привязанный
    к кому-то, второй раз не привяжется (уникальный индекс).
    """
    with connect() as c:
        if c.execute("SELECT 1 FROM members WHERE telegram_user_id = %s",
                     (tg_user_id,)).fetchone():
            return None
        return c.execute("""
            UPDATE members SET telegram_user_id = %s
             WHERE id = %s AND family_id = %s
               AND telegram_user_id IS NULL AND can_message_agent AND removed_at IS NULL
            RETURNING *
        """, (tg_user_id, mid, fid)).fetchone()


def history(chat_id: int, limit: int) -> List[Row]:
    """Последние реплики чата, от старых к новым."""
    with connect() as c:
        rows = c.execute("""
            SELECT role, content, created_at FROM agent_messages
             WHERE chat_id = %s ORDER BY id DESC LIMIT %s
        """, (chat_id, limit)).fetchall()
    return rows[::-1]


def is_member(fid: int, member_id: int) -> bool:
    """Is this person in the family right now (not deleted)?"""
    with connect() as c:
        return c.execute("SELECT 1 FROM members WHERE id = %s AND family_id = %s "
                         "AND removed_at IS NULL", (member_id, fid)).fetchone() is not None


def has_spoken(member_id: int) -> bool:
    """Has this person ever written to the agent (in any chat, Telegram or the app)?

    Ostin introduces himself once per person, not once per window (owner, 23.12).
    """
    with connect() as c:
        return c.execute("""
            SELECT EXISTS (SELECT 1 FROM agent_messages
                            WHERE member_id = %(m)s AND role = 'user')
                OR EXISTS (SELECT 1 FROM app_chat_messages
                            WHERE member_id = %(m)s AND role = 'user'
                              AND status = 'answered') AS yes
        """, {"m": member_id}).fetchone()["yes"]


def save_turn(fid: int, chat_id: int, mid: Optional[int],
              user_text: str, reply_text: str) -> None:
    with connect() as c:
        c.execute("""
            INSERT INTO agent_messages (family_id, chat_id, member_id, role, content)
            VALUES (%s, %s, %s, 'user', %s), (%s, %s, NULL, 'assistant', %s)
        """, (fid, chat_id, mid, user_text, fid, chat_id, reply_text))


# ------------------------------------------------------------------
# Сводки
# ------------------------------------------------------------------

def claim_digest(fid: int, kind: str, day: date) -> bool:
    """
    Отметить сводку отправленной. True — первыми, можно отправлять.

    Отметка до отправки, а не после: если Telegram упадёт посреди
    отправки, лучше пропустить одну сводку, чем слать её каждую минуту.
    """
    with connect() as c:
        return c.execute("""
            INSERT INTO digest_log (family_id, kind, sent_date) VALUES (%s, %s, %s)
            ON CONFLICT DO NOTHING
        """, (fid, kind, day)).rowcount == 1


def save_digest_message(fid: int, kind: str, day: date, chat_id: int,
                        message_id: int, rows: List[List[Dict[str, str]]]) -> None:
    """
    Remember the sent digest and its keyboard (migration 014).

    Upsert: the agent's digests already have a row from claim_digest;
    legacy digests (fixed jobs, no claim) get one here.
    """
    with connect() as c:
        c.execute("""
            INSERT INTO digest_log (family_id, kind, sent_date, chat_id, message_id, markup)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (family_id, kind, sent_date) DO UPDATE
               SET chat_id = EXCLUDED.chat_id, message_id = EXCLUDED.message_id,
                   markup = EXCLUDED.markup
        """, (fid, kind, day, chat_id, message_id, json.dumps(rows, ensure_ascii=False)))


def digest_messages(fid: int, day: date) -> List[Row]:
    """This family's digests of the day that can still be edited."""
    with connect() as c:
        return c.execute("""
            SELECT kind, chat_id, message_id, markup FROM digest_log
             WHERE family_id = %s AND sent_date = %s
               AND message_id IS NOT NULL AND markup IS NOT NULL
        """, (fid, day)).fetchall()


def set_digest_markup(fid: int, chat_id: int, message_id: int,
                      rows: List[List[Dict[str, str]]],
                      expected: Optional[List[List[Dict[str, str]]]] = None) -> None:
    """
    Store the keyboard now shown under a digest message.

    expected — save only if the stored copy is still this one. Two presses
    at once (✅ in the digest, ✅ on a reminder) must not let the older
    copy overwrite the newer one.
    """
    with connect() as c:
        c.execute("""
            UPDATE digest_log SET markup = %s
             WHERE family_id = %s AND chat_id = %s AND message_id = %s
               AND (%s::jsonb IS NULL OR markup = %s::jsonb)
        """, (json.dumps(rows, ensure_ascii=False), fid, chat_id, message_id,
              None if expected is None else json.dumps(expected, ensure_ascii=False),
              None if expected is None else json.dumps(expected, ensure_ascii=False)))


def task_states(fid: int, ids: List[int]) -> Dict[int, Row]:
    """id → status and date, only this family's tasks."""
    if not ids:
        return {}
    with connect() as c:
        rows = c.execute("""
            SELECT id, status, date FROM tasks WHERE family_id = %s AND id = ANY(%s)
        """, (fid, list(ids))).fetchall()
    return {r["id"]: r for r in rows}


# ------------------------------------------------------------------
# Память семьи
# ------------------------------------------------------------------

def notes(fid: int) -> List[Row]:
    with connect() as c:
        return c.execute("""
            SELECT * FROM family_notes WHERE family_id = %s ORDER BY id
        """, (fid,)).fetchall()


def insert_note(fid: int, member_id: Optional[int], text: str,
                created_by: Optional[int]) -> Row:
    with connect() as c:
        return c.execute("""
            INSERT INTO family_notes (family_id, member_id, text, created_by)
            VALUES (%s, %s, %s, %s) RETURNING *
        """, (fid, member_id, text, created_by)).fetchone()


def delete_note(fid: int, note_id: int) -> Optional[Row]:
    with connect() as c:
        return c.execute("""
            DELETE FROM family_notes WHERE id = %s AND family_id = %s RETURNING *
        """, (note_id, fid)).fetchone()


def find_block(fid: int, mid: int, kind: str, day: Any, weekdays: Optional[List[int]],
               start: Any, end: Any) -> Optional[Row]:
    """The same block (member, kind, date or weekdays, start, end), if it exists."""
    with connect() as c:
        return c.execute("""
            SELECT * FROM blocks
             WHERE family_id = %s AND member_id = %s AND kind = %s
               AND date IS NOT DISTINCT FROM %s
               AND weekdays IS NOT DISTINCT FROM %s::SMALLINT[]
               AND time_start = %s AND time_end = %s
             ORDER BY id LIMIT 1
        """, (fid, mid, kind, day, weekdays, start, end)).fetchone()


def block_exists(fid: int, mid: int, kind: str, day: Any, start: Any, end: Any) -> bool:
    """Такая же смена уже есть — чтобы повторное подтверждение не задвоило."""
    with connect() as c:
        return c.execute("""
            SELECT 1 FROM blocks
             WHERE family_id = %s AND member_id = %s AND kind = %s AND date = %s
               AND time_start = %s AND time_end = %s
        """, (fid, mid, kind, day, start, end)).fetchone() is not None


def last_turn_actions(fid: int, chat_id: int) -> List[Row]:
    """
    Неотвеченные подтверждения из последнего ответа агента в этом чате.

    «да» текстом относится только к ним. Реплики пишутся в историю после
    работы модели, поэтому подтверждения последнего ответа созданы
    между предпоследним и последним ответами агента.
    """
    with connect() as c:
        rows = c.execute("""
            SELECT role, created_at FROM agent_messages
             WHERE chat_id = %s ORDER BY id DESC LIMIT 3
        """, (chat_id,)).fetchall()
        if not rows or rows[0]["role"] != "assistant":
            return []
        answered = rows[0]["created_at"]
        before = rows[2]["created_at"] if len(rows) == 3 else None
        return c.execute("""
            SELECT * FROM pending_actions
             WHERE family_id = %s AND resolved_at IS NULL AND expires_at > NOW()
               AND created_at <= %s AND (%s::timestamptz IS NULL OR created_at > %s)
             ORDER BY id
        """, (fid, answered, before, before)).fetchall()


# ------------------------------------------------------------------
# Напоминания: настройки и отметки по сменам
# ------------------------------------------------------------------

def reminder_prefs(fid: int) -> List[Row]:
    with connect() as c:
        return c.execute("SELECT * FROM reminder_prefs WHERE family_id = %s ORDER BY id",
                         (fid,)).fetchall()


def set_reminder_pref(fid: int, mid: Optional[int], applies_to: str, leads: List[int],
                      source: Optional[str]) -> Row:
    """Одна настройка на человека и вид дела: новая заменяет прежнюю."""
    with connect() as c:
        return c.execute("""
            INSERT INTO reminder_prefs (family_id, member_id, applies_to, leads, source_text)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (family_id, COALESCE(member_id, 0), applies_to)
            DO UPDATE SET leads = EXCLUDED.leads, source_text = EXCLUDED.source_text,
                          updated_at = NOW()
            RETURNING *
        """, (fid, mid, applies_to, leads, source)).fetchone()


def block_reminder_sent(block_id: int, kind: str, day: date) -> bool:
    with connect() as c:
        return c.execute("""
            SELECT 1 FROM block_reminders WHERE block_id = %s AND kind = %s AND sent_date = %s
        """, (block_id, kind, day)).fetchone() is not None


def record_block_reminder(block_id: int, kind: str, day: date, chat_id: int,
                          message_id: int) -> None:
    with connect() as c:
        c.execute("""
            INSERT INTO block_reminders (block_id, kind, sent_date, chat_id, message_id)
            VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING
        """, (block_id, kind, day, chat_id, message_id))
