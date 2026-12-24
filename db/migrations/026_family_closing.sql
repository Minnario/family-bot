-- ============================================================
-- 026 — deleting an account or a family (night 24.12, step 4;
-- the App Store requires deletion inside the app)
-- ============================================================
--
--   * families.closed_at: DELETE /family closed it for everybody at
--     once (no app, no AI, no reminders, no invitations, no series).
--     POST /family/restore opens it again within 30 days; after that
--     app/jobs.py deletes the family and everything of it for real
--     (every table hangs on families with ON DELETE CASCADE).
--   * closed_by: the owner who closed it.

ALTER TABLE families
    ADD COLUMN closed_at TIMESTAMPTZ,
    ADD COLUMN closed_by INTEGER REFERENCES members(id) ON DELETE SET NULL;

CREATE INDEX idx_families_closed ON families (closed_at) WHERE closed_at IS NOT NULL;
