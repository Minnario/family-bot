-- ============================================================
-- 025 — push notifications to the app (night 24.12, step 2)
-- ============================================================
--
--   * devices: an Expo push token of a phone. Belongs to the account
--     that registered it last (the same phone, another person signs in).
--     Goes with the account (ON DELETE CASCADE): a removed member, a
--     changed email, a deleted account lose their phones at once.
--   * push_outbox: one notification to one person, written before it is
--     sent; the key is unique per person. jobs.py marks it `sending`
--     before the call to Expo and `sent` after: a restart never sends a
--     row twice (a `sending` row is never retried) and never loses a
--     `queued` one (sent on the next tick, unless more than 15 minutes
--     late). `skipped`: replaced by a later stage of the same item.
--   * push_tickets: Expo's answers, to read the receipts later and drop
--     tokens Expo calls dead.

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
