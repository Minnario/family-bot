-- ============================================================
-- 027 — deleting a person or a family at once (docs/delete-now.md)
-- ============================================================
--
-- Owner, 26.12: confirmed means deleted, no 30 days to restore. This
-- migration deletes nobody: people removed and families closed before it
-- stay as they are until the owner says so.
--
--   * account_families: one row per family an account created, kept after
--     the family is gone. A new family of the same account gets the first
--     trial_ends_at, and at most 3 a day are created. Only a sha256 of the
--     Firebase uid, no email.
--   * spent_limits: what deleted chat messages and invitations had already
--     used of the daily limits, so a deletion does not give it back. No
--     text, no person; rows older than a day are cleared by app/jobs.py.
--     family_id is not a foreign key on purpose: the family may be gone.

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

-- The families there are now, by their owners' accounts.
INSERT INTO account_families (uid_hash, trial_ends_at, created_at)
SELECT encode(sha256(convert_to(a.firebase_uid, 'UTF8')), 'hex'), f.trial_ends_at, f.created_at
  FROM families f
  JOIN members m ON m.family_id = f.id AND m.is_owner
  JOIN app_accounts a ON a.member_id = m.id
 WHERE f.trial_ends_at IS NOT NULL
 ORDER BY f.id;
