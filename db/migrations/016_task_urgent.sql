-- ============================================================
-- 016 — urgent tasks
-- ============================================================
--
-- App stage 2, part B: the Tasks tab puts urgent tasks first. Set from
-- the app (POST /items/.../urgent) or by the agent when a person says a
-- task is urgent.
--
-- Additive only, every old task stays not urgent. One transaction.

ALTER TABLE tasks ADD COLUMN urgent BOOLEAN NOT NULL DEFAULT FALSE;
