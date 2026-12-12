-- ============================================================
-- 004 — семьи, участники, блоки времени, правила, цели
-- ============================================================
--
-- Что делает: основа для агента (docs/agent-spec.md, шаг 2 плана).
--
--   * families     — семья: название, часовой пояс, сводки, тема;
--   * members      — участники семьи вместо зашитого списка assignee;
--   * blocks       — сон, работа и смены, школа и сад;
--   * family_rules — тихие часы, окна для занятий, запреты по дням;
--   * goals        — цели недели («математика с Севой 3 раза»).
--
-- tasks и task_templates получают family_id и member_id, tasks ещё
-- goal_id. Существующая семья становится семьёй №1, пять значений
-- старого assignee — участниками.
--
-- Чего миграция НЕ делает, намеренно:
--
--   * не удаляет и не меняет колонку assignee и тип assignee. На них
--     работает старый бот (MODE=legacy), и откат к нему должен быть
--     возможен в любой момент;
--   * не требует правок в старом коде. Триггер sync_owner() сам
--     заполняет новые колонки, когда старый код вставляет задачу
--     только с assignee, — и наоборот, ставит assignee, когда агент
--     вставляет задачу только с member_id. Так обе версии видят одни
--     и те же задачи.
--
-- Возраст детей не заполняется: его укажет владелец в разговоре
-- с агентом. Данные о детях без нужды в файле репозитория не нужны.
--
-- Выполняется одной транзакцией: упадёт — база останется как была.

-- ------------------------------------------------------------
-- Типы
-- ------------------------------------------------------------

CREATE TYPE member_role AS ENUM (
    'father', 'mother', 'son', 'daughter',
    'brother', 'sister', 'grandparent', 'other'
);

-- Твёрдые блоки времени: поверх них агент дело не ставит,
-- а предупреждает о конфликте.
CREATE TYPE block_kind AS ENUM ('sleep', 'work', 'school', 'other');

-- quiet_hours     — «с 23 до 8 вся семья спит»: время без «утра/вечера»
--                   толкуется вне этого окна;
-- activity_window — «заниматься с детьми с 16:00 до 19:30»;
-- no_day          — «в воскресенье никаких занятий».
CREATE TYPE rule_kind AS ENUM ('quiet_hours', 'activity_window', 'no_day');


-- ------------------------------------------------------------
-- Семья
-- ------------------------------------------------------------

CREATE TABLE families (
    id               SERIAL PRIMARY KEY,
    name             TEXT        NOT NULL,
    timezone         TEXT        NOT NULL DEFAULT 'Europe/Dublin',

    -- Время сводок. NULL = сводка выключена («вечернюю не присылай»).
    morning_digest   TIME                 DEFAULT '08:00',
    evening_digest   TIME                 DEFAULT '21:00',

    theme            TEXT        NOT NULL DEFAULT 'sky',

    -- Конец пробного периода. NULL = без ограничений (семья владельца
    -- и тестовые семьи). Подписка — отдельной таблицей, когда дойдём.
    trial_ends_at    TIMESTAMPTZ,

    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT theme_known CHECK (
        theme IN ('sky', 'matcha', 'lilac', 'mono', 'latte')
    )
);


-- ------------------------------------------------------------
-- Участники
-- ------------------------------------------------------------
-- Участник ≠ пользователь приложения. Задачи ставятся и на детей без
-- телефона, поэтому участник есть всегда, а вход — только у тех,
-- кому владелец его разрешил.

CREATE TABLE members (
    id                 SERIAL PRIMARY KEY,
    family_id          INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    name               TEXT        NOT NULL,

    -- Другие написания имени: «Seva» для «Сева». Падежи («Севе»,
    -- «с Севой») агент понимает сам, сюда их не пишем.
    aliases            TEXT[]      NOT NULL DEFAULT '{}',

    role               member_role NOT NULL,
    age                SMALLINT,
    sort_order         SMALLINT    NOT NULL DEFAULT 0,

    -- Первый, кто зарегистрировался. Один на семью (индекс ниже).
    is_owner           BOOLEAN     NOT NULL DEFAULT FALSE,

    -- Разрешения ставит владелец. Самого владельца они не ограничивают:
    -- это проверяет код, а не эти флаги.
    can_use_app        BOOLEAN     NOT NULL DEFAULT FALSE,
    can_get_reminders  BOOLEAN     NOT NULL DEFAULT FALSE,
    can_message_agent  BOOLEAN     NOT NULL DEFAULT FALSE,
    can_edit_tasks     BOOLEAN     NOT NULL DEFAULT FALSE,

    -- Кто этот участник в Telegram. NULL = ещё не привязан.
    telegram_user_id   BIGINT      UNIQUE,

    -- Связь со старым списком assignee. Только у семьи №1, только пока
    -- жив MODE=legacy. У новых участников всегда NULL.
    legacy_key         assignee    UNIQUE,

    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT member_name_unique UNIQUE (family_id, name),
    CONSTRAINT age_sane CHECK (age IS NULL OR age BETWEEN 0 AND 120)
);

CREATE UNIQUE INDEX idx_members_one_owner ON members (family_id) WHERE is_owner;


-- ------------------------------------------------------------
-- Блоки времени
-- ------------------------------------------------------------
-- Либо по дням недели (сон, школа), либо на одну дату (смена).
-- Блок может переходить через полночь: time_end раньше time_start
-- значит «до следующего дня» — так записывается сон 23:00–07:00.

CREATE TABLE blocks (
    id          SERIAL PRIMARY KEY,
    family_id   INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    member_id   INTEGER     NOT NULL REFERENCES members(id)  ON DELETE CASCADE,
    kind        block_kind  NOT NULL,
    title       TEXT,

    weekdays    SMALLINT[],          -- 0 = понедельник … 6 = воскресенье
    date        DATE,                -- разовый блок, например смена

    time_start  TIME        NOT NULL,
    time_end    TIME        NOT NULL,

    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT block_one_schedule CHECK ((weekdays IS NULL) <> (date IS NULL)),
    CONSTRAINT block_weekdays_valid CHECK (
        weekdays IS NULL OR (
            array_length(weekdays, 1) BETWEEN 1 AND 7
            AND weekdays <@ ARRAY[0, 1, 2, 3, 4, 5, 6]::SMALLINT[]
        )
    ),
    CONSTRAINT block_not_empty CHECK (time_start <> time_end)
);

CREATE INDEX idx_blocks_member_date ON blocks (member_id, date);


-- ------------------------------------------------------------
-- Правила семьи
-- ------------------------------------------------------------
-- Правил по умолчанию нет: семья добавляет их в разговоре с агентом.
-- Применяет их код внутри инструментов, а не модель по памяти.

CREATE TABLE family_rules (
    id          SERIAL PRIMARY KEY,
    family_id   INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    member_id   INTEGER              REFERENCES members(id)  ON DELETE CASCADE,  -- NULL = вся семья
    kind        rule_kind   NOT NULL,

    time_start  TIME,
    time_end    TIME,
    weekdays    SMALLINT[],

    -- Фраза, из которой правило появилось. Показывается в «покажи
    -- правила», чтобы человек узнал свои слова.
    source_text TEXT,

    active      BOOLEAN     NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT rule_fields_match_kind CHECK (
        (kind IN ('quiet_hours', 'activity_window')
            AND time_start IS NOT NULL AND time_end IS NOT NULL) OR
        (kind = 'no_day' AND weekdays IS NOT NULL)
    ),
    CONSTRAINT rule_weekdays_valid CHECK (
        weekdays IS NULL OR (
            array_length(weekdays, 1) BETWEEN 1 AND 7
            AND weekdays <@ ARRAY[0, 1, 2, 3, 4, 5, 6]::SMALLINT[]
        )
    )
);

CREATE INDEX idx_family_rules_family ON family_rules (family_id) WHERE active;


-- ------------------------------------------------------------
-- Цели недели
-- ------------------------------------------------------------
-- Дело на N раз в неделю без точного времени. Время находит
-- планировщик — обычный код, не модель.

CREATE TABLE goals (
    id              SERIAL PRIMARY KEY,
    family_id       INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    title           TEXT        NOT NULL,

    -- С кем или для кого: ребёнок («математика с Севой») или сам
    -- взрослый («моя учёба»).
    member_id       INTEGER              REFERENCES members(id) ON DELETE CASCADE,
    -- Кто ведёт. NULL = любой свободный взрослый.
    lead_member_id  INTEGER              REFERENCES members(id) ON DELETE SET NULL,

    per_week        SMALLINT    NOT NULL,
    duration_min    SMALLINT    NOT NULL,
    max_per_day     SMALLINT    NOT NULL DEFAULT 1,

    -- Своё окно. NULL = окно из правил семьи (activity_window).
    window_start    TIME,
    window_end      TIME,

    -- TRUE = ориентир, а не обязательство («учёба до 2 часов, если
    -- есть время»): не поместилось — не жалуемся.
    flexible        BOOLEAN     NOT NULL DEFAULT FALSE,

    active          BOOLEAN     NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT goal_per_week_sane  CHECK (per_week BETWEEN 1 AND 14),
    CONSTRAINT goal_duration_sane  CHECK (duration_min BETWEEN 5 AND 480),
    CONSTRAINT goal_per_day_sane   CHECK (max_per_day BETWEEN 1 AND 4),
    CONSTRAINT goal_window_pair    CHECK ((window_start IS NULL) = (window_end IS NULL)),
    CONSTRAINT goal_window_ordered CHECK (window_end IS NULL OR window_end > window_start)
);

CREATE INDEX idx_goals_family ON goals (family_id) WHERE active;


-- ------------------------------------------------------------
-- Семья №1 и её участники
-- ------------------------------------------------------------
-- Состав — ровно значения старого типа assignee, поэтому каждая
-- существующая задача найдёт своего участника.

INSERT INTO families (name) VALUES ('Sotnikov Family');   -- первая строка новой таблицы, id = 1

INSERT INTO members (family_id, name, aliases, role, sort_order, is_owner,
                     can_use_app, can_get_reminders, can_message_agent,
                     can_edit_tasks, legacy_key)
VALUES
    (1, 'Вова',    '{Vova,Volodymyr}', 'father',   1, TRUE,  TRUE,  TRUE,  TRUE,  TRUE,  'vova'),
    (1, 'Саша',    '{Sasha}',          'mother',   2, FALSE, TRUE,  TRUE,  TRUE,  TRUE,  'sasha'),
    (1, 'Сева',    '{Seva}',           'son',      3, FALSE, FALSE, FALSE, FALSE, FALSE, 'seva'),
    (1, 'Глеб',    '{Gleb}',           'son',      4, FALSE, FALSE, FALSE, FALSE, FALSE, 'gleb'),
    (1, 'Камилла', '{Kamilla}',        'daughter', 5, FALSE, FALSE, FALSE, FALSE, FALSE, 'kamilla');


-- ------------------------------------------------------------
-- Новые колонки задач и правил недели
-- ------------------------------------------------------------

ALTER TABLE task_templates
    ADD COLUMN family_id INTEGER REFERENCES families(id) ON DELETE CASCADE,
    ADD COLUMN member_id INTEGER REFERENCES members(id)  ON DELETE SET NULL;

ALTER TABLE tasks
    ADD COLUMN family_id INTEGER REFERENCES families(id) ON DELETE CASCADE,
    ADD COLUMN member_id INTEGER REFERENCES members(id)  ON DELETE SET NULL,
    ADD COLUMN goal_id   INTEGER REFERENCES goals(id)    ON DELETE SET NULL;

UPDATE task_templates t
   SET family_id = 1,
       member_id = (SELECT m.id FROM members m WHERE m.legacy_key = t.assignee);

UPDATE tasks t
   SET family_id = 1,
       member_id = (SELECT m.id FROM members m WHERE m.legacy_key = t.assignee);

ALTER TABLE task_templates ALTER COLUMN family_id SET NOT NULL;
ALTER TABLE tasks          ALTER COLUMN family_id SET NOT NULL;

CREATE INDEX idx_tasks_family_due ON tasks (family_id, date)
    WHERE status = 'pending';
CREATE INDEX idx_tasks_member ON tasks (member_id, date)
    WHERE status = 'pending';


-- ------------------------------------------------------------
-- Синхронизация assignee <-> member_id
-- ------------------------------------------------------------
-- Старый код знает только assignee, агент — только member_id.
-- Триггер дописывает недостающее, чтобы обе версии видели одно и то же.
--
-- Семья без явного family_id — семья участника, а у дела дома без
-- участника — первая семья. Это нужно только старому коду: у него
-- семья одна. Агент family_id передаёт всегда.

CREATE FUNCTION sync_owner() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.assignee IS DISTINCT FROM OLD.assignee
           AND NEW.member_id IS NOT DISTINCT FROM OLD.member_id THEN
            NEW.member_id := (SELECT id FROM members WHERE legacy_key = NEW.assignee);
        ELSIF NEW.member_id IS DISTINCT FROM OLD.member_id
           AND NEW.assignee IS NOT DISTINCT FROM OLD.assignee THEN
            NEW.assignee := (SELECT legacy_key FROM members WHERE id = NEW.member_id);
        END IF;
    ELSE
        IF NEW.member_id IS NULL AND NEW.assignee IS NOT NULL THEN
            NEW.member_id := (SELECT id FROM members WHERE legacy_key = NEW.assignee);
        ELSIF NEW.assignee IS NULL AND NEW.member_id IS NOT NULL THEN
            NEW.assignee := (SELECT legacy_key FROM members WHERE id = NEW.member_id);
        END IF;
    END IF;

    IF NEW.family_id IS NULL THEN
        IF NEW.member_id IS NOT NULL THEN
            NEW.family_id := (SELECT family_id FROM members WHERE id = NEW.member_id);
        ELSE
            NEW.family_id := (SELECT id FROM families ORDER BY id LIMIT 1);
        END IF;
    END IF;

    RETURN NEW;
END
$$ LANGUAGE plpgsql;

CREATE TRIGGER task_templates_sync_owner
    BEFORE INSERT OR UPDATE ON task_templates
    FOR EACH ROW EXECUTE FUNCTION sync_owner();

CREATE TRIGGER tasks_sync_owner
    BEFORE INSERT OR UPDATE ON tasks
    FOR EACH ROW EXECUTE FUNCTION sync_owner();
