-- ============================================================
-- Family Assistant — схема базы данных
-- PostgreSQL 14+
-- ============================================================
--
-- Ключевые решения, зафиксированные при проектировании:
--
--  1. Шаблоны недели отделены от экземпляров задач. Перенос тенниса
--     на этой неделе не должен менять правило «теннис по вторникам».
--  2. Всё время в UTC. Показывается в Europe/Dublin. Ирландия
--     переводит часы дважды в год — без UTC расписание уедет на час.
--  3. Ежедневные задачи не переносятся: не сделал — статус skipped,
--     без вопросов и без попадания в отдельные дела.
--  4. Бот не знает, кто пишет. Общий чат, общая база, без прав.
--     (Так было до миграции 004. Теперь есть семьи, участники и их
--     разрешения; старый бот по-прежнему работает в одной семье.)


-- ------------------------------------------------------------
-- ТИПЫ
-- ------------------------------------------------------------
-- ENUM вместо текста: база сама отвергнет опечатку вроде 'sasha1'.
-- Цена решения: добавить члена семьи = миграция ALTER TYPE.
-- Для фиксированного состава семьи это приемлемо.

CREATE TYPE assignee AS ENUM ('seva', 'gleb', 'kamilla', 'vova', 'sasha');

-- Три списка из нашего обсуждения: план по дням / отдельные дела / ежедневные
CREATE TYPE task_list AS ENUM ('scheduled', 'backlog', 'daily');

CREATE TYPE time_mode AS ENUM ('exact', 'range', 'daypart', 'allday', 'undated');

CREATE TYPE daypart AS ENUM ('morning', 'afternoon', 'evening');

-- skipped — только для ежедневных: день прошёл, галочки нет, переноса нет
CREATE TYPE task_status AS ENUM ('pending', 'done', 'skipped', 'cancelled');

-- Лестница напоминаний: за час, за полчаса, за десять минут и в момент
-- начала. Каждая ступень — отдельное значение, а не общий 'timed',
-- потому что защита от дублей стоит на ключе (task_id, kind, sent_date):
-- под одним видом вторая ступень того же дня не прошла бы.
--
-- 'timed' остаётся за пингом части дня — у него ступеней нет.
CREATE TYPE reminder_kind AS ENUM ('digest_morning', 'digest_evening',
                                   'timed', 'deadline',
                                   'lead_60', 'lead_30', 'lead_10', 'start',
                                   -- 009: для своих настроек напоминаний
                                   'lead_5', 'lead_15', 'lead_20', 'lead_45',
                                   'lead_90', 'lead_120', 'lead_180');


-- ------------------------------------------------------------
-- ШАБЛОНЫ НЕДЕЛИ
-- ------------------------------------------------------------
-- Намерение: «теннис по вторникам в 15:00».
-- Раз в неделю разворачивается в конкретные строки tasks.

CREATE TABLE task_templates (
    id             SERIAL PRIMARY KEY,
    title          TEXT        NOT NULL,
    assignee       assignee,                    -- NULL = дело дома

    -- Набор дней, а не один день: «домашка ПН-ЧТ» это одно правило,
    -- одна строка. При схеме «строка на каждый день» пауза и удаление
    -- требовали бы четырёх действий, и надо было бы как-то понимать,
    -- что эти четыре строки — одно целое.
    -- 0 = понедельник, 6 = воскресенье.
    weekdays       SMALLINT[]  NOT NULL,

    time_mode      time_mode   NOT NULL,
    time_start     TIME,
    time_end       TIME,
    daypart        daypart,
    reminder_lead  INTEGER     NOT NULL DEFAULT 10,   -- минут до начала
    active         BOOLEAN     NOT NULL DEFAULT TRUE, -- FALSE = на паузе, но не удалён
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT weekdays_valid CHECK (
        array_length(weekdays, 1) BETWEEN 1 AND 7
        AND weekdays <@ ARRAY[0, 1, 2, 3, 4, 5, 6]::SMALLINT[]
    )
);


-- ------------------------------------------------------------
-- ЗАДАЧИ
-- ------------------------------------------------------------

CREATE TABLE tasks (
    id           SERIAL PRIMARY KEY,
    title        TEXT        NOT NULL,
    assignee     assignee,                      -- NULL = дело дома
    list         task_list   NOT NULL,

    -- ON DELETE SET NULL: удалили шаблон — уже созданные задачи остаются,
    -- просто теряют связь с правилом. Иначе снос шаблона стёр бы историю.
    template_id  INTEGER     REFERENCES task_templates(id) ON DELETE SET NULL,
    -- The day of the series this task was made for (migration 023). Set on
    -- insert by tasks_series_day(), never changed by a move.
    series_day   DATE,

    date         DATE,                          -- NULL = отдельные дела
    deadline     DATE,                          -- «до субботы», подсветка при приближении

    time_mode    time_mode   NOT NULL,
    time_start   TIME,
    time_end     TIME,
    daypart      daypart,

    reminder_lead   INTEGER  NOT NULL DEFAULT 10,
    -- FALSE для ежедневных: не сделал — сгорело, никакого переноса
    carry_over      BOOLEAN  NOT NULL DEFAULT TRUE,

    status          task_status NOT NULL DEFAULT 'pending',
    postponed_count INTEGER     NOT NULL DEFAULT 0,

    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ,

    -- ---- Правила целостности ----
    -- Поле list дублирует то, что выводится из date и типа задачи.
    -- Держим его явно ради простых запросов, но заставляем базу
    -- следить за согласованностью. Иначе рассинхрон неизбежен.
    CONSTRAINT list_matches_date CHECK (
        (list = 'scheduled' AND date IS NOT NULL) OR
        (list = 'backlog'   AND date IS NULL)     OR
        (list = 'daily')
    ),

    -- Каждому режиму времени — свой обязательный набор полей.
    -- Без этого появится exact без времени, и напоминание не отправится.
    CONSTRAINT time_fields_match_mode CHECK (
        (time_mode = 'exact'   AND time_start IS NOT NULL AND daypart IS NULL) OR
        (time_mode = 'range'   AND time_start IS NOT NULL AND time_end IS NOT NULL) OR
        (time_mode = 'daypart' AND daypart IS NOT NULL AND time_start IS NULL) OR
        (time_mode = 'allday'  AND time_start IS NULL AND daypart IS NULL) OR
        (time_mode = 'undated' AND time_start IS NULL AND daypart IS NULL)
    ),

    CONSTRAINT range_ordered CHECK (time_end IS NULL OR time_end > time_start)
);

-- Основной запрос планировщика: «что сегодня и не закрыто».
-- WHERE в индексе — частичный индекс: строки done/cancelled в него
-- не попадают, поэтому он остаётся маленьким даже через год.
CREATE INDEX idx_tasks_due ON tasks (date, time_start)
    WHERE status = 'pending';

CREATE INDEX idx_tasks_backlog ON tasks (deadline)
    WHERE list = 'backlog' AND status = 'pending';

CREATE INDEX idx_tasks_assignee ON tasks (assignee, date)
    WHERE status = 'pending';

-- Защита от дублей при развёртке правил. expand_templates() вызывается
-- по расписанию и при старте бота, то есть одну и ту же дату увидит
-- много раз — без индекса каждый запуск добавлял бы копии.
--
-- Индекс не частичный намеренно: у обычных задач template_id равен
-- NULL, а NULL в уникальном индексе не конфликтует сам с собой.
-- Зато ON CONFLICT (template_id, series_day) на полном индексе выводится
-- однозначно, а с частичным Postgres требует повторять предикат.
-- By series_day, not date (migration 023): a moved task keeps its series
-- day, so the expansion does not create the old day again.
CREATE UNIQUE INDEX idx_tasks_series_day ON tasks (template_id, series_day);

CREATE FUNCTION tasks_series_day() RETURNS trigger AS $$
BEGIN
    IF NEW.template_id IS NOT NULL AND NEW.series_day IS NULL THEN
        NEW.series_day := NEW.date;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER tasks_series_day
    BEFORE INSERT ON tasks
    FOR EACH ROW EXECUTE FUNCTION tasks_series_day();


-- ------------------------------------------------------------
-- ОТПРАВЛЕННЫЕ НАПОМИНАНИЯ
-- ------------------------------------------------------------
-- message_id обязателен: без него нечего редактировать при закрытии
-- задачи, и вместо зачёркивания придётся слать новое сообщение.

CREATE TABLE reminders (
    id          SERIAL PRIMARY KEY,
    task_id     INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    chat_id     BIGINT  NOT NULL,           -- у групп Telegram отрицательный
    message_id  BIGINT  NOT NULL,
    kind        reminder_kind NOT NULL,

    -- Момент отправки в UTC.
    sent_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- День по дублинскому времени, к которому относится напоминание.
    -- Отдельная колонка, а не sent_at::date, по двум причинам:
    --   1. Приведение TIMESTAMPTZ к DATE зависит от часового пояса сессии,
    --      поэтому Postgres не пускает его в индекс (только IMMUTABLE).
    --   2. По сути это не производная величина, а бизнес-понятие:
    --      «за какой день это напоминание». Приложение знает дублинскую
    --      дату и записывает её явно.
    sent_date   DATE NOT NULL DEFAULT CURRENT_DATE,

    answered_at TIMESTAMPTZ
);

-- Защита от дублей: одно напоминание одного вида на задачу в день.
-- Если планировщик запустится дважды, база не даст отправить повтор.
CREATE UNIQUE INDEX idx_reminders_once
    ON reminders (task_id, kind, sent_date);


-- ------------------------------------------------------------
-- ЗАКРЕПЛЁННЫЙ ПЛАН НЕДЕЛИ
-- ------------------------------------------------------------
-- Одна строка. Нужна, чтобы после перезапуска бот знал,
-- какое сообщение редактировать вместо отправки нового.

CREATE TABLE pinned_plan (
    chat_id     BIGINT PRIMARY KEY,
    message_id  BIGINT NOT NULL,
    week_start  DATE   NOT NULL,            -- понедельник текущей недели
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);


-- ------------------------------------------------------------
-- ПАУЗЫ
-- ------------------------------------------------------------
-- Три уровня, как договорились: вся система / человек / задача.
-- Каникулы, отпуск, болезнь. На паузе напоминания не идут,
-- шаблоны не разворачиваются, задачи не копятся в бэклоге.

CREATE TABLE pauses (
    id          SERIAL PRIMARY KEY,
    scope_person assignee,                  -- NULL + NULL task_id = вся система
    task_id      INTEGER REFERENCES tasks(id) ON DELETE CASCADE,
    starts_on    DATE NOT NULL DEFAULT CURRENT_DATE,
    ends_on      DATE,                      -- NULL = бессрочно, до отмены
    reason       TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- Пауза либо на человека, либо на задачу, либо глобальная.
    -- Не «на человека И на задачу» одновременно — это неоднозначно.
    CONSTRAINT one_scope CHECK (
        NOT (scope_person IS NOT NULL AND task_id IS NOT NULL)
    ),
    CONSTRAINT dates_ordered CHECK (ends_on IS NULL OR ends_on >= starts_on)
);


-- ------------------------------------------------------------
-- ОТМЕТКИ ПРИВЫЧЕК
-- ------------------------------------------------------------
-- Мотиватор, а не учёт выполнения. Нажал галочку — видишь галочку,
-- и всё: статус привычки остаётся pending, напоминания идут как
-- обычно, на просрочку это не влияет. Единственный потребитель —
-- список «ежедневные».
--
-- Сначала отметка жила в клавиатуре сообщения, но каждая новая команда
-- создавала новое сообщение с чистыми галочками.
--
-- Ключ из двух полей вместо id: отметка и есть пара «задача и день»,
-- второй раз за тот же день её не поставить. Повторное нажатие
-- удаляет строку, а не добавляет вторую.

CREATE TABLE habit_marks (
    task_id    INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    mark_date  DATE    NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    PRIMARY KEY (task_id, mark_date)
);

-- Выборка всегда по дню. Индекс по дате нужен ещё и для чистки:
-- первичный ключ для неё не годится, он начинается с task_id.
CREATE INDEX idx_habit_marks_date ON habit_marks (mark_date);


-- ------------------------------------------------------------
-- ЖУРНАЛ СООБЩЕНИЙ
-- ------------------------------------------------------------
-- Сырой текст и то, как его разобрал парсер.
-- Нужен для двух вещей: разбор ошибок парсера («почему он так понял?»)
-- и пополнение eval-датасета реальными фразами.

CREATE TABLE message_log (
    id           SERIAL PRIMARY KEY,
    chat_id      BIGINT NOT NULL,
    message_id   BIGINT,
    raw_text     TEXT   NOT NULL,
    parsed       JSONB,                     -- что вернул парсер
    parse_ok     BOOLEAN NOT NULL DEFAULT TRUE,
    model        TEXT,
    input_tokens  INTEGER,
    output_tokens INTEGER,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_message_log_recent ON message_log (created_at DESC);


-- ------------------------------------------------------------
-- ЧИСТКА ИСТОРИИ
-- ------------------------------------------------------------
-- Договорились: 60 дней. Запускать раз в сутки.
-- Ежедневные задачи чистим агрессивнее — их много и они однотипны.
-- Since 24.12 app/jobs.py (purge_history) deletes message_log and
-- agent_messages older than 60 days, not the app's chat. The queries
-- below for tasks and habit_marks are still not run.

-- DELETE FROM tasks
--  WHERE status IN ('done', 'skipped', 'cancelled')
--    AND completed_at < NOW() - INTERVAL '60 days';
--
-- DELETE FROM message_log
--  WHERE created_at < NOW() - INTERVAL '60 days';
--
-- DELETE FROM habit_marks
--  WHERE mark_date < CURRENT_DATE - INTERVAL '60 days';

-- ============================================================
-- СЕМЬИ, УЧАСТНИКИ, БЛОКИ, ПРАВИЛА, ЦЕЛИ (миграция 004)
-- ============================================================
-- Подробные пояснения — в db/migrations/004_families_members.sql.
--
-- При установке с нуля семей нет. Первую семью и её участников
-- заводит агент при знакомстве; старый бот (MODE=legacy) без семьи
-- задачу не создаст — family_id обязателен.

-- ------------------------------------------------------------
-- Типы
-- ------------------------------------------------------------

-- The relation only (migration 021 added partner, relative): it changes
-- no rights. Offered: adult partner/mother/father/grandparent/relative/
-- other, child son/daughter/relative/other; brother, sister stay valid.
CREATE TYPE member_role AS ENUM (
    'father', 'mother', 'son', 'daughter',
    'brother', 'sister', 'grandparent', 'other',
    'partner', 'relative'
);

-- Adult or child (migration 022): decides the default rights.
CREATE TYPE member_kind AS ENUM ('adult', 'child');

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

    -- Migration 026: closed by the owner. Since migration 027 DELETE /family
    -- deletes at once; only families closed before it have this.
    closed_at        TIMESTAMPTZ,
    closed_by        INTEGER,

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

    -- Relation, optional (migration 022).
    role               member_role,
    kind               member_kind NOT NULL DEFAULT 'adult',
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

    -- Migration 022 (docs/app-signup.md): admins have the owner's rights
    -- except deleting the family, payment and ownership; tick tasks; see
    -- everyone's tasks (only a child's can be off).
    is_admin           BOOLEAN     NOT NULL DEFAULT FALSE,
    can_mark_done      BOOLEAN     NOT NULL DEFAULT FALSE,
    can_see_all        BOOLEAN     NOT NULL DEFAULT TRUE,

    -- Removed by an admin before migration 027: hidden. Since then a
    -- removal deletes the row (accounts.delete_member).
    removed_at         TIMESTAMPTZ,
    removed_by         INTEGER     REFERENCES members(id) ON DELETE SET NULL,

    -- Кто этот участник в Telegram. NULL = ещё не привязан.
    telegram_user_id   BIGINT      UNIQUE,

    -- Связь со старым списком assignee. Только у семьи №1, только пока
    -- жив MODE=legacy. У новых участников всегда NULL.
    legacy_key         assignee    UNIQUE,

    -- Address the member signs in to the app with (Firebase). Unique across
    -- all families, case ignored (index below). NULL = not invited yet.
    email              TEXT,
    -- The email alone lets its owner in on the first sign-in (migration
    -- 024). The API writes FALSE with every email it sets: since then
    -- only an invitation links an account.
    email_signs_in     BOOLEAN     NOT NULL DEFAULT TRUE,

    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT age_sane CHECK (age IS NULL OR age BETWEEN 0 AND 120),
    CONSTRAINT child_not_admin CHECK (kind = 'adult' OR NOT is_admin),
    CONSTRAINT owner_is_adult  CHECK (kind = 'adult' OR NOT is_owner),
    CONSTRAINT adult_sees_all  CHECK (kind = 'child' OR can_see_all),
    -- The family chat mentions everyone's plans (migration 023).
    CONSTRAINT chat_sees_all   CHECK (can_see_all OR NOT can_message_agent)
);

CREATE UNIQUE INDEX member_name_unique ON members (family_id, name) WHERE removed_at IS NULL;

CREATE UNIQUE INDEX idx_members_one_owner ON members (family_id) WHERE is_owner;
CREATE UNIQUE INDEX idx_members_email ON members (lower(email)) WHERE email IS NOT NULL;


-- ------------------------------------------------------------
-- App accounts (migration 015)
-- ------------------------------------------------------------
-- One row per Firebase user, created on the first API request whose
-- verified email matches a member. Later requests go by firebase_uid.

CREATE TABLE app_accounts (
    id            SERIAL PRIMARY KEY,
    firebase_uid  TEXT        NOT NULL UNIQUE,
    email         TEXT        NOT NULL,
    member_id     INTEGER     NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- Linked by an invitation sent to this very address (migration 024):
    -- may enter although Firebase says "not verified".
    by_invitation BOOLEAN     NOT NULL DEFAULT FALSE
);

CREATE INDEX idx_app_accounts_member ON app_accounts (member_id);


-- Invitations to the app (migration 024, docs/app-signup.md part B).
-- Only the hash of the token is stored.
CREATE TABLE invitations (
    id           SERIAL      PRIMARY KEY,
    family_id    INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    member_id    INTEGER     NOT NULL REFERENCES members(id)  ON DELETE CASCADE,
    email        TEXT        NOT NULL,
    token_hash   TEXT        NOT NULL UNIQUE,         -- sha256 hex of the token
    invited_by   INTEGER              REFERENCES members(id) ON DELETE SET NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at   TIMESTAMPTZ NOT NULL,
    used_at      TIMESTAMPTZ,
    used_by_uid  TEXT,
    cancelled_at TIMESTAMPTZ
);

CREATE UNIQUE INDEX idx_invitations_live ON invitations (member_id)
    WHERE used_at IS NULL AND cancelled_at IS NULL;
CREATE INDEX idx_invitations_email ON invitations (lower(email))
    WHERE used_at IS NULL AND cancelled_at IS NULL;
CREATE INDEX idx_invitations_family ON invitations (family_id, created_at);

-- Who asked to see an invitation without signing in: a limit per address.
CREATE TABLE invitation_previews (
    ip  TEXT        NOT NULL,
    at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_invitation_previews ON invitation_previews (ip, at);


-- What removing a member cancelled (migration 022; undo is described
-- there). Not written since migration 027: a removal deletes for good.
CREATE TABLE member_removals (
    id           SERIAL      PRIMARY KEY,
    family_id    INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    member_id    INTEGER     NOT NULL REFERENCES members(id)  ON DELETE CASCADE,
    removed_by   INTEGER              REFERENCES members(id)  ON DELETE SET NULL,
    removed_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    restored_at  TIMESTAMPTZ,
    undo         JSONB       NOT NULL
);

CREATE INDEX idx_member_removals_member ON member_removals (member_id) WHERE restored_at IS NULL;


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
-- Новые колонки задач и правил недели
-- ------------------------------------------------------------

ALTER TABLE task_templates
    ADD COLUMN family_id INTEGER NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    ADD COLUMN member_id INTEGER REFERENCES members(id)  ON DELETE SET NULL;

ALTER TABLE tasks
    ADD COLUMN family_id INTEGER NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    ADD COLUMN member_id INTEGER REFERENCES members(id)  ON DELETE SET NULL,
    ADD COLUMN goal_id   INTEGER REFERENCES goals(id)    ON DELETE SET NULL;

CREATE INDEX idx_tasks_family_due ON tasks (family_id, date)
    WHERE status = 'pending';

-- Every pause belongs to a family (migration 012): a system-wide pause
-- used to pause every family.
ALTER TABLE pauses
    ADD COLUMN family_id INTEGER NOT NULL REFERENCES families(id) ON DELETE CASCADE;
CREATE INDEX idx_tasks_member ON tasks (member_id, date)
    WHERE status = 'pending';


-- ------------------------------------------------------------
-- Синхронизация assignee <-> member_id
-- ------------------------------------------------------------
-- Старый код знает только assignee, агент — только member_id.
-- Триггер дописывает недостающее, чтобы обе версии видели одно и то же.
--
-- Семья без явного family_id — семья участника. Without a member the
-- row is refused (migration 012): the old "first family" fallback put
-- another family's tasks into family 1.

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

    IF NEW.family_id IS NULL AND NEW.member_id IS NOT NULL THEN
        NEW.family_id := (SELECT family_id FROM members WHERE id = NEW.member_id);
    END IF;
    IF NEW.family_id IS NULL THEN
        RAISE EXCEPTION 'family_id is required for %', TG_TABLE_NAME
            USING ERRCODE = 'not_null_violation';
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


-- ============================================================
-- ПОДТВЕРЖДЕНИЯ АГЕНТА И ВТОРОЙ УЧАСТНИК ДЕЛА (миграция 005)
-- ============================================================
-- Подробные пояснения — в db/migrations/005_agent_actions.sql.

CREATE TABLE pending_actions (
    id           SERIAL PRIMARY KEY,
    family_id    INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    member_id    INTEGER              REFERENCES members(id)  ON DELETE SET NULL,  -- кто попросил
    kind         TEXT        NOT NULL,
    payload      JSONB       NOT NULL,

    -- Что увидит человек над кнопками: «Удалю насовсем: Глеб —
    -- тренировка гейлик (СР), 3 будущих занятия».
    summary      TEXT        NOT NULL,

    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- Сутки на ответ. Нажатие на старую кнопку через неделю не должно
    -- удалить то, о чём человек давно забыл.
    expires_at   TIMESTAMPTZ NOT NULL DEFAULT NOW() + INTERVAL '1 day',
    resolved_at  TIMESTAMPTZ,
    resolution   TEXT,

    CONSTRAINT action_kind_known CHECK (
        -- add_tasks since migration 020.
        kind IN ('cancel_series', 'cancel_tasks', 'set_rule', 'apply_plan', 'add_blocks', 'add_tasks')
    ),
    CONSTRAINT action_resolution_known CHECK (
        resolution IS NULL OR resolution IN ('confirmed', 'declined', 'expired')
    )
);

CREATE INDEX idx_pending_actions_open ON pending_actions (family_id)
    WHERE resolved_at IS NULL;

ALTER TABLE tasks
    ADD COLUMN partner_member_id INTEGER REFERENCES members(id) ON DELETE SET NULL;

CREATE INDEX idx_tasks_partner ON tasks (partner_member_id, date)
    WHERE status = 'pending' AND partner_member_id IS NOT NULL;


-- ============================================================
-- АГЕНТ В ЧАТЕ: ЧАТЫ СЕМЕЙ, ИСТОРИЯ, СВОДКИ (миграция 006)
-- ============================================================
-- Подробные пояснения — в db/migrations/006_agent_chat.sql.

CREATE TABLE family_chats (
    chat_id     BIGINT      PRIMARY KEY,
    family_id   INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    -- Сюда ли слать сводки и напоминания. У семьи одна общая группа;
    -- личные чаты с ботом тоже привязаны, но рассылка в них не идёт.
    is_main     BOOLEAN     NOT NULL DEFAULT FALSE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Одна основная группа на семью.
CREATE UNIQUE INDEX uq_family_main_chat ON family_chats (family_id) WHERE is_main;


CREATE TABLE agent_messages (
    id          BIGSERIAL   PRIMARY KEY,
    family_id   INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    chat_id     BIGINT      NOT NULL,
    member_id   INTEGER              REFERENCES members(id) ON DELETE SET NULL,
    role        TEXT        NOT NULL,
    content     TEXT        NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT agent_role_known CHECK (role IN ('user', 'assistant'))
);

CREATE INDEX idx_agent_messages_chat ON agent_messages (chat_id, id DESC);
CREATE INDEX idx_agent_messages_member ON agent_messages (member_id) WHERE role = 'user';


CREATE TABLE digest_log (
    family_id   INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    kind        TEXT        NOT NULL,
    sent_date   DATE        NOT NULL,
    sent_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- Migration 014: the digest message, to edit its keyboard later.
    chat_id     BIGINT,
    message_id  BIGINT,
    markup      JSONB,

    PRIMARY KEY (family_id, kind, sent_date),
    CONSTRAINT digest_kind_known CHECK (kind IN ('morning', 'evening'))
);


-- ============================================================
-- ПАМЯТЬ СЕМЬИ (миграция 007)
-- ============================================================
-- Подробные пояснения — в db/migrations/007_family_notes.sql.

CREATE TABLE family_notes (
    id          SERIAL      PRIMARY KEY,
    family_id   INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    -- О ком заметка; NULL — о всей семье.
    member_id   INTEGER              REFERENCES members(id) ON DELETE CASCADE,
    text        TEXT        NOT NULL,
    created_by  INTEGER              REFERENCES members(id) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- Заметка — короткий факт, не документ: каждая уходит модели
    -- в каждом сообщении и стоит денег.
    CONSTRAINT note_text_short CHECK (length(text) BETWEEN 1 AND 500)
);

CREATE INDEX idx_family_notes_family ON family_notes (family_id);


-- ============================================================
-- НАСТРОЙКИ НАПОМИНАНИЙ И НАПОМИНАНИЯ ПО СМЕНАМ (миграции 009–010)
-- ============================================================
-- Подробные пояснения — в db/migrations/010_reminder_prefs.sql.

CREATE TABLE reminder_prefs (
    id          SERIAL      PRIMARY KEY,
    family_id   INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    member_id   INTEGER              REFERENCES members(id)  ON DELETE CASCADE,
    -- point — дело с одним временем; range — с промежутком и смены.
    applies_to  TEXT        NOT NULL,
    -- За сколько минут; 0 — в момент начала; пусто — не напоминать.
    leads       SMALLINT[]  NOT NULL,
    source_text TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT pref_applies_known CHECK (applies_to IN ('point', 'range')),
    CONSTRAINT pref_leads_allowed CHECK (
        leads <@ ARRAY[0, 5, 10, 15, 20, 30, 45, 60, 90, 120, 180]::SMALLINT[])
);

-- Одна настройка на человека (или семью) и вид дела.
CREATE UNIQUE INDEX uq_reminder_prefs
    ON reminder_prefs (family_id, COALESCE(member_id, 0), applies_to);


CREATE TABLE block_reminders (
    block_id    INTEGER       NOT NULL REFERENCES blocks(id) ON DELETE CASCADE,
    kind        reminder_kind NOT NULL,
    sent_date   DATE          NOT NULL,
    chat_id     BIGINT        NOT NULL,
    message_id  BIGINT        NOT NULL,
    sent_at     TIMESTAMPTZ   NOT NULL DEFAULT NOW(),

    PRIMARY KEY (block_id, kind, sent_date)
);

-- Reminders of one task or series; start and end of a series (migration 013).
-- reminder_leads: minutes before the start; NULL = person/family/default,
-- '{}' = no reminders. Series instances copy it.
ALTER TABLE tasks          ADD COLUMN reminder_leads SMALLINT[];
ALTER TABLE task_templates ADD COLUMN reminder_leads SMALLINT[];
ALTER TABLE task_templates ADD COLUMN start_date DATE;
ALTER TABLE task_templates ADD COLUMN end_date DATE;
ALTER TABLE task_templates ADD CONSTRAINT series_period_valid
    CHECK (start_date IS NULL OR end_date IS NULL OR end_date >= start_date);


-- ------------------------------------------------------------
-- Urgent tasks (migration 016)
-- ------------------------------------------------------------
-- The Tasks tab of the app puts urgent tasks first.

ALTER TABLE tasks ADD COLUMN urgent BOOLEAN NOT NULL DEFAULT FALSE;


-- ------------------------------------------------------------
-- Personal app settings (migration 017)
-- ------------------------------------------------------------
-- One row per member, written on the first PATCH /settings. Separate
-- from the bot's digest and reminder settings. language NULL = the
-- phone's language.

CREATE TABLE app_settings (
    member_id            INTEGER     PRIMARY KEY REFERENCES members(id) ON DELETE CASCADE,
    language             TEXT,
    theme                TEXT        NOT NULL DEFAULT 'ostin',
    week_start           TEXT        NOT NULL DEFAULT 'monday',
    time_format          TEXT        NOT NULL DEFAULT '24h',
    notifications_on     BOOLEAN     NOT NULL DEFAULT TRUE,
    reminder_leads       SMALLINT[]  NOT NULL DEFAULT '{60,10,0}',
    morning_summary_on   BOOLEAN     NOT NULL DEFAULT TRUE,
    morning_summary_time TIME        NOT NULL DEFAULT '08:00',
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT app_language_known CHECK (
        language IS NULL OR language IN ('en', 'ru', 'uk', 'fr', 'es', 'de')),
    CONSTRAINT app_theme_known CHECK (
        theme IN ('ostin', 'sky', 'matcha', 'lilac', 'mono', 'latte')),
    -- Any day since migration 019.
    CONSTRAINT app_week_start_known CHECK (
        week_start IN ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday')),
    CONSTRAINT app_time_format_known CHECK (time_format IN ('24h', '12h')),
    CONSTRAINT app_leads_allowed CHECK (
        reminder_leads <@ ARRAY[0, 5, 10, 15, 20, 30, 45, 60, 90, 120, 180]::SMALLINT[])
);


-- ------------------------------------------------------------
-- App family chat with Ostin (migration 018)
-- ------------------------------------------------------------
-- Separate from the Telegram history (agent_messages). See the
-- migration for the columns.

CREATE TABLE app_chat_messages (
    id          BIGSERIAL   PRIMARY KEY,
    family_id   INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    member_id   INTEGER              REFERENCES members(id)  ON DELETE SET NULL,
    role        TEXT        NOT NULL,
    text        TEXT        NOT NULL,
    content     TEXT        NOT NULL,
    client_id   TEXT,
    status      TEXT,
    reply_to    BIGINT               REFERENCES app_chat_messages(id) ON DELETE SET NULL,
    hidden      BOOLEAN     NOT NULL DEFAULT FALSE,
    action_ids  INTEGER[]   NOT NULL DEFAULT '{}',
    calendars   JSONB       NOT NULL DEFAULT '[]',
    options     JSONB       NOT NULL DEFAULT '[]',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- Since migration 020: [{kind: photo|pdf, name}] (files are never stored)
    -- and how much the message counts in the limits (with files: 3).
    attachments JSONB       NOT NULL DEFAULT '[]',
    weight      SMALLINT    NOT NULL DEFAULT 1,

    CONSTRAINT app_chat_role_known CHECK (role IN ('user', 'assistant')),
    CONSTRAINT app_chat_status_known CHECK (
        status IS NULL OR status IN ('running', 'answered', 'failed')),
    CONSTRAINT app_chat_client_once UNIQUE (member_id, client_id)
);

CREATE INDEX idx_app_chat_family ON app_chat_messages (family_id, id);


-- ------------------------------------------------------------
-- Push notifications to the app (migration 025)
-- ------------------------------------------------------------
-- devices: Expo push tokens, owned by the account that registered them
-- last. push_outbox: one notification to one person, unique key, written
-- before sending (app/push.py). push_tickets: Expo tickets for receipts.

CREATE TABLE devices (
    id          SERIAL      PRIMARY KEY,
    token       TEXT        NOT NULL UNIQUE,
    account_id  INTEGER     NOT NULL REFERENCES app_accounts(id) ON DELETE CASCADE,
    platform    TEXT        NOT NULL,
    language    TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT device_platform_known CHECK (platform IN ('ios', 'android')),
    CONSTRAINT device_language_known CHECK (
        language IS NULL OR language IN ('en', 'ru', 'uk', 'fr', 'es', 'de'))
);

CREATE INDEX idx_devices_account ON devices (account_id);

CREATE TABLE push_outbox (
    id          BIGSERIAL   PRIMARY KEY,
    family_id   INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    member_id   INTEGER     NOT NULL REFERENCES members(id)  ON DELETE CASCADE,
    key         TEXT        NOT NULL,
    due_at      TIMESTAMPTZ NOT NULL,
    payload     JSONB       NOT NULL,
    status      TEXT        NOT NULL DEFAULT 'queued',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sent_at     TIMESTAMPTZ,

    CONSTRAINT push_status_known CHECK (
        status IN ('queued', 'sending', 'sent', 'skipped', 'late', 'failed', 'nobody')),
    CONSTRAINT push_once UNIQUE (member_id, key)
);

CREATE INDEX idx_push_outbox_queued ON push_outbox (due_at) WHERE status = 'queued';

CREATE TABLE push_tickets (
    ticket_id   TEXT        PRIMARY KEY,
    token       TEXT        NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);


-- ------------------------------------------------------------
-- Closing a family (migration 026)
-- ------------------------------------------------------------
-- closed_by refers to members, which is created after families.

ALTER TABLE families
    ADD CONSTRAINT families_closed_by_fkey FOREIGN KEY (closed_by)
    REFERENCES members(id) ON DELETE SET NULL;

CREATE INDEX idx_families_closed ON families (closed_at) WHERE closed_at IS NOT NULL;


-- ------------------------------------------------------------
-- Deleting at once (migration 027)
-- ------------------------------------------------------------
-- account_families: one row per family an account created (sha256 of the
-- Firebase uid); survives the family, so a new one gets the same trial.
-- spent_limits: what deleted messages and invitations had used of the
-- daily limits; no text, no person. family_id is no foreign key on purpose.

CREATE TABLE account_families (
    id            SERIAL      PRIMARY KEY,
    uid_hash      TEXT        NOT NULL,
    trial_ends_at TIMESTAMPTZ NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_account_families ON account_families (uid_hash, id);

CREATE TABLE spent_limits (
    id         BIGSERIAL   PRIMARY KEY,
    family_id  INTEGER     NOT NULL,
    kind       TEXT        NOT NULL,
    trial      BOOLEAN     NOT NULL DEFAULT FALSE,
    weight     INTEGER     NOT NULL DEFAULT 1,
    at         TIMESTAMPTZ NOT NULL,

    CONSTRAINT spent_kind_known CHECK (kind IN ('ai', 'invite'))
);

CREATE INDEX idx_spent_limits ON spent_limits (kind, at);
