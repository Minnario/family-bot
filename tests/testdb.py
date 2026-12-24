"""
Тестовая база для тестов агента.

Тесты её ОЧИЩАЮТ, поэтому работают только с базой, чьё имя кончается
на _test: рабочую базу семьи не тронут, даже если перепутать адрес.

    createdb familybot_test
    export TEST_DATABASE_URL=postgresql://.../familybot_test
"""

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent

SEED = """
    INSERT INTO families (name) VALUES ('Test Family'), ('Other Family');
    INSERT INTO members (family_id, name, aliases, role, sort_order, is_owner,
                         can_use_app, can_get_reminders, can_message_agent, can_edit_tasks)
    VALUES (1, 'Вова', '{Vova}', 'father', 1, TRUE, TRUE, TRUE, TRUE, TRUE),
           (1, 'Саша', '{Sasha}', 'mother', 2, FALSE, TRUE, TRUE, TRUE, TRUE),
           (1, 'Сева', '{Seva}', 'son', 3, FALSE, FALSE, FALSE, TRUE, FALSE),
           (1, 'Глеб', '{Gleb}', 'son', 4, FALSE, FALSE, FALSE, FALSE, FALSE),
           (2, 'Anna', '{}', 'mother', 1, TRUE, TRUE, TRUE, TRUE, TRUE);
    -- Связь со старыми именами — как у настоящей семьи (миграция 004):
    -- по ней старые сводки подписывают, чьё дело.
    UPDATE members SET legacy_key = CASE name WHEN 'Вова' THEN 'vova' WHEN 'Саша' THEN 'sasha'
        WHEN 'Сева' THEN 'seva' WHEN 'Глеб' THEN 'gleb' END::assignee
     WHERE family_id = 1;
"""

# Migration 022 on the seed (kept apart: tests of older migrations run SEED
# on the schema before 022): sons and daughters are children; tick = edit OR app.
SEED_022 = """
    UPDATE members SET kind = 'child' WHERE role IN ('son', 'daughter') AND NOT is_owner;
    UPDATE members SET can_mark_done = can_edit_tasks OR can_use_app;
"""


def fresh_db() -> str:
    """Пустая схема из db/schema.sql + две семьи. Возвращает адрес базы."""
    url = os.environ.get("TEST_DATABASE_URL", "")
    name = re.sub(r"\?.*$", "", url).rsplit("/", 1)[-1]
    if not name.endswith("_test"):
        sys.exit("TEST_DATABASE_URL должен указывать на базу с именем *_test — тест её очищает.")
    os.environ["DATABASE_URL"] = url
    sys.path.insert(0, str(ROOT / "app"))

    import psycopg
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        c.execute((ROOT / "db" / "schema.sql").read_text(encoding="utf-8"))
        c.execute(SEED)
        c.execute(SEED_022)
    return url
