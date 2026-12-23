-- ============================================================
-- 018 — the app's family chat with Ostin
-- ============================================================
--
-- App stage 2, part D: one shared chat per family in the app, separate
-- from the Telegram history (agent_messages).
--
--   * text: what the person sees. content: what goes to the model's
--     history (stamped with name and time, notes of what was saved).
--   * client_id: set by the app per message; the same id again never
--     runs the agent twice (unique per member).
--   * status of a person's message: running -> answered | failed. A failed
--     one stays, the app may resend it with the same client_id.
--   * hidden: kept for the model's history only, e.g. "(pressed Yes)".
--   * action_ids: proposals (pending_actions) under Ostin's reply.
--   * calendars: [{from, to, member_id}] the app opens in its calendar.
--
-- Additive only. One transaction.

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

    CONSTRAINT app_chat_role_known CHECK (role IN ('user', 'assistant')),
    CONSTRAINT app_chat_status_known CHECK (
        status IS NULL OR status IN ('running', 'answered', 'failed')),
    CONSTRAINT app_chat_client_once UNIQUE (member_id, client_id)
);

CREATE INDEX idx_app_chat_family ON app_chat_messages (family_id, id);
