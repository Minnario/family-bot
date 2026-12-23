-- ============================================================
-- 017 — personal app settings
-- ============================================================
--
-- App stage 2, part C: one row per member, written on the first PATCH
-- /settings; until then the API returns the defaults below.
--
-- Separate from the bot's digest times (families) and reminder_prefs:
-- changing the app settings never changes what the bot sends. The
-- notification fields are only stored for now; push comes later.
--
--   * language NULL: the app uses the phone's language until the person
--     picks one (owner, 23.12).
--   * reminder_leads: the bot's allowed values.
--
-- Additive only. One transaction.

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
    CONSTRAINT app_week_start_known CHECK (week_start IN ('monday', 'sunday')),
    CONSTRAINT app_time_format_known CHECK (time_format IN ('24h', '12h')),
    CONSTRAINT app_leads_allowed CHECK (
        reminder_leads <@ ARRAY[0, 5, 10, 15, 20, 30, 45, 60, 90, 120, 180]::SMALLINT[])
);
