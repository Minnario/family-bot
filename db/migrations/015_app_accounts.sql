-- ============================================================
-- 015 — sign-in to the app with Firebase
-- ============================================================
--
-- Stage 1, step 2: the app signs people in with Firebase (email/password
-- or Google). The API checks the Firebase ID token and maps it to a member.
--
--   * members.email: the address the owner invites a member with. Unique
--     across ALL families (case ignored): one address = one member, so a
--     sign-in can never land in someone else's family.
--   * app_accounts: one row per Firebase user, created on the first
--     request whose verified email matches a member. Later requests find
--     the member by firebase_uid, even if the email in Firebase changes.
--
-- Structure only. Real addresses are set on the server, not in git.
-- Additive only. One transaction.

ALTER TABLE members ADD COLUMN email TEXT;
CREATE UNIQUE INDEX idx_members_email ON members (lower(email)) WHERE email IS NOT NULL;

CREATE TABLE app_accounts (
    id            SERIAL PRIMARY KEY,
    firebase_uid  TEXT        NOT NULL UNIQUE,
    email         TEXT        NOT NULL,
    member_id     INTEGER     NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_app_accounts_member ON app_accounts (member_id);
