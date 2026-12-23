-- ============================================================
-- 019 — the week may start on any day
-- ============================================================
--
-- After the first phone test (owner, 23.12): week_start was monday or
-- sunday only; the app offers all seven days. Only the CHECK changes,
-- existing values stay valid. One transaction.

ALTER TABLE app_settings DROP CONSTRAINT app_week_start_known;
ALTER TABLE app_settings ADD CONSTRAINT app_week_start_known CHECK (
    week_start IN ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday'));
