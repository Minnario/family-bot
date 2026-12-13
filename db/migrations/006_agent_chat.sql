-- ============================================================
-- 006 — агент в чате: привязка чатов, история, сводки, план недели
-- ============================================================
--
-- Что делает:
--
--   * family_chats — какой Telegram-чат принадлежит какой семье.
--     Так бот понимает, чьих участников показать человеку, который
--     пишет впервые («Кто ты?» — кнопки с именами), и куда слать
--     сводки этой семьи;
--
--   * agent_messages — последние реплики разговора с агентом. Модель
--     не помнит прошлых сообщений: «а перенеси на завтра» без истории
--     непонятно, о чём. Хранится только текст, без вызовов инструментов —
--     этого хватает и стоит дёшево;
--
--   * digest_log — какие сводки уже ушли сегодня. Время сводки теперь
--     своё у каждой семьи и меняется фразой, поэтому планировщик
--     проверяет его раз в минуту, а эта таблица не даёт отправить
--     одну сводку дважды (в том числе после перезапуска бота);
--
--   * pending_actions: новый вид подтверждения apply_plan — план
--     недели ставится в календарь только после кнопки «Да».
--
-- Существующие данные не меняет. Одной транзакцией.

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


CREATE TABLE digest_log (
    family_id   INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    kind        TEXT        NOT NULL,
    sent_date   DATE        NOT NULL,
    sent_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    PRIMARY KEY (family_id, kind, sent_date),
    CONSTRAINT digest_kind_known CHECK (kind IN ('morning', 'evening'))
);


ALTER TABLE pending_actions DROP CONSTRAINT action_kind_known;
ALTER TABLE pending_actions ADD CONSTRAINT action_kind_known CHECK (
    kind IN ('cancel_series', 'cancel_tasks', 'set_rule', 'apply_plan')
);
