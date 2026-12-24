-- ============================================================
-- 022 — adults and children, admins, new rights, removed members
-- ============================================================
--
-- docs/app-signup.md, part A, points 2 and 5.
--
--   * kind: adult or child. Decides the default rights. Sons and
--     daughters are children, everyone else adults (by role, not by names
--     or ids). The owner is always an adult.
--   * role becomes optional: it is only the relation now (partner,
--     mother…) and changes nothing in rights.
--   * is_admin: the owner's rights in everything except deleting the
--     family, payment and ownership. Nobody becomes an admin here. A
--     child is never an admin.
--   * can_mark_done: tick tasks and habits. Everyone keeps what they can
--     do now: until today a member could tick with can_edit_tasks (any
--     task) or with the app (own and family habits), so it is
--     can_edit_tasks OR can_use_app (owner, 24.12).
--   * can_see_all: see everyone's tasks. TRUE for everyone; only a
--     child's can be turned off (an adult always sees all).
--   * removed_at / removed_by and member_removals: a member removed by an
--     admin is hidden, not deleted, so the history keeps the name and an
--     admin can restore them within 30 days (owner, 24.12). The name is
--     unique only among members who are not removed.
--
-- One transaction.
-- ============================================================

CREATE TYPE member_kind AS ENUM ('adult', 'child');

ALTER TABLE members
    ADD COLUMN kind          member_kind,
    ADD COLUMN is_admin      BOOLEAN     NOT NULL DEFAULT FALSE,
    ADD COLUMN can_mark_done BOOLEAN     NOT NULL DEFAULT FALSE,
    ADD COLUMN can_see_all   BOOLEAN     NOT NULL DEFAULT TRUE,
    ADD COLUMN removed_at    TIMESTAMPTZ,
    ADD COLUMN removed_by    INTEGER     REFERENCES members(id) ON DELETE SET NULL;

UPDATE members
   SET kind = CASE WHEN NOT is_owner AND role IN ('son', 'daughter')
                   THEN 'child' ELSE 'adult' END::member_kind,
       can_mark_done = can_edit_tasks OR can_use_app;

ALTER TABLE members
    ALTER COLUMN kind SET NOT NULL,
    ALTER COLUMN kind SET DEFAULT 'adult',
    ALTER COLUMN role DROP NOT NULL,
    ADD CONSTRAINT child_not_admin CHECK (kind = 'adult' OR NOT is_admin),
    ADD CONSTRAINT owner_is_adult  CHECK (kind = 'adult' OR NOT is_owner),
    ADD CONSTRAINT adult_sees_all  CHECK (kind = 'child' OR can_see_all),
    DROP CONSTRAINT member_name_unique;

CREATE UNIQUE INDEX member_name_unique ON members (family_id, name) WHERE removed_at IS NULL;

-- What a removal cancelled, so a restore can bring it back. undo:
-- {"tasks": [ids cancelled], "templates": [ids paused], "goals": [ids
-- stopped], "blocks": [rows deleted], "moved": [{id, member_id,
-- partner_member_id} of shared tasks before the change]}.
CREATE TABLE member_removals (
    id           SERIAL      PRIMARY KEY,
    family_id    INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    member_id    INTEGER     NOT NULL REFERENCES members(id)  ON DELETE CASCADE,
    removed_by   INTEGER              REFERENCES members(id)  ON DELETE SET NULL,
    removed_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    restored_at  TIMESTAMPTZ,
    undo         JSONB       NOT NULL
);

CREATE INDEX idx_member_removals_member ON member_removals (member_id) WHERE restored_at IS NULL;
