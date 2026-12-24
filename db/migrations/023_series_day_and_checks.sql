-- ============================================================
-- 023 — the day a series task belongs to; chat rights in the base
-- ============================================================
--
-- docs/review-app-2.md:
--
--   * 2: moving a task of a series to another day kept (template_id,
--     date) unique on the NEW day, so expand_templates created the old
--     day again (a duplicate), and a move onto a day that already had a
--     task of the series failed with UniqueViolation. series_day is the
--     day of the series the task was made for; it never follows a move.
--     The uniqueness of a series is (template_id, series_day) now.
--   * 5: a member who may not see everyone's tasks cannot have the
--     family chat either (docs/app-signup.md, A6). Only people._rights
--     kept that; the bot checks can_message_agent alone. Now the base
--     refuses it, whatever writes the row.
--   * 21: store.has_spoken looks up agent_messages by member.

ALTER TABLE tasks ADD COLUMN series_day DATE;
UPDATE tasks SET series_day = date WHERE template_id IS NOT NULL;

-- Set once, on insert: a move changes date, never series_day.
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

-- Full index (not partial), as the old one: ON CONFLICT infers it simply.
CREATE UNIQUE INDEX idx_tasks_series_day ON tasks (template_id, series_day);
DROP INDEX idx_tasks_template_once;

-- No chat without seeing everyone (nobody has can_see_all off yet).
UPDATE members SET can_message_agent = FALSE WHERE NOT can_see_all;
ALTER TABLE members
    ADD CONSTRAINT chat_sees_all CHECK (can_see_all OR NOT can_message_agent);

CREATE INDEX idx_agent_messages_member ON agent_messages (member_id) WHERE role = 'user';
