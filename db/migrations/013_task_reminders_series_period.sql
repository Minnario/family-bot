-- ============================================================
-- 013 — reminders of one task or series; start and end of a series
-- ============================================================
--
-- Owner, 18.12: "Gleb, blow up a balloon at 08:00, 16:30, 19:30 every day,
-- remind only at the start, for 3 months from today." The bot could only
-- change reminders for ALL of Gleb's tasks and could not end a series.
--
--   * reminder_leads on tasks and task_templates: minutes before the start.
--     NULL = use the person's / family's / default settings (as before).
--     '{}' = no reminders for this task. Series instances copy it.
--   * start_date / end_date on task_templates: the series makes no
--     instances before start_date or after end_date. NULL = open.
--
-- Additive only: old rows keep NULL and behave exactly as before.
-- One transaction.

ALTER TABLE tasks          ADD COLUMN reminder_leads SMALLINT[];
ALTER TABLE task_templates ADD COLUMN reminder_leads SMALLINT[];
ALTER TABLE task_templates ADD COLUMN start_date DATE;
ALTER TABLE task_templates ADD COLUMN end_date DATE;

ALTER TABLE task_templates ADD CONSTRAINT series_period_valid
    CHECK (start_date IS NULL OR end_date IS NULL OR end_date >= start_date);
