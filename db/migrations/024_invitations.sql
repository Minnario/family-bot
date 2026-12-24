-- ============================================================
-- 024 — invitations to the app (docs/app-signup.md, part B)
-- ============================================================
--
--   * invitations: one letter with a link to one member. Only the hash
--     of the token is stored; the token itself lives in the letter. One
--     live invitation per member: a new one cancels the old. Cancelled
--     also when the member's email or access changes or the member is
--     removed. Expires after 7 days.
--   * invitation_previews: who asked to see an invitation (no sign-in),
--     to limit guessing per address.
--   * members.email_signs_in: until now an address typed on a member's
--     screen let whoever owns it into the family on the first sign-in.
--     Now only an invitation does that: the API sets this to FALSE when
--     it writes an email. Addresses there before keep working (the
--     family's present sign-ins), and so does one written by hand in SQL.
--   * app_accounts.by_invitation: the account was linked by an
--     invitation sent to its own address. The letter proved the mailbox,
--     so this account may enter although Firebase says "not verified".

CREATE TABLE invitations (
    id           SERIAL      PRIMARY KEY,
    family_id    INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    member_id    INTEGER     NOT NULL REFERENCES members(id)  ON DELETE CASCADE,
    email        TEXT        NOT NULL,
    token_hash   TEXT        NOT NULL UNIQUE,         -- sha256 hex of the token
    invited_by   INTEGER              REFERENCES members(id) ON DELETE SET NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at   TIMESTAMPTZ NOT NULL,
    used_at      TIMESTAMPTZ,
    used_by_uid  TEXT,
    cancelled_at TIMESTAMPTZ
);

-- One live invitation per member.
CREATE UNIQUE INDEX idx_invitations_live ON invitations (member_id)
    WHERE used_at IS NULL AND cancelled_at IS NULL;
-- «Invited»: a live invitation for the address of whoever signs in.
CREATE INDEX idx_invitations_email ON invitations (lower(email))
    WHERE used_at IS NULL AND cancelled_at IS NULL;
-- At most 10 a day per family.
CREATE INDEX idx_invitations_family ON invitations (family_id, created_at);

CREATE TABLE invitation_previews (
    ip  TEXT        NOT NULL,
    at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_invitation_previews ON invitation_previews (ip, at);

ALTER TABLE members ADD COLUMN email_signs_in BOOLEAN NOT NULL DEFAULT TRUE;

ALTER TABLE app_accounts ADD COLUMN by_invitation BOOLEAN NOT NULL DEFAULT FALSE;
