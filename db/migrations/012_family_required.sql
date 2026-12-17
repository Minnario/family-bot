-- ============================================================
-- 012 — no "first family" fallback; pauses belong to a family
-- ============================================================
--
-- Family isolation (docs/family-isolation-plan.md, decisions 5 and 6,
-- approved by Vova 18.12):
--
--   * sync_owner() put a task or rule with no family_id and no member into
--     the FIRST family. With two families that is a silent leak: a legacy
--     "купить хлеб" from family 2's chat landed in family 1. All code now
--     passes family_id; the database refuses the row instead of guessing.
--     The fallback through the member (family of member_id) stays: it is
--     not a guess.
--
--   * pauses had no family_id: a system-wide pause (no person, no task)
--     would pause every family. Now every pause has a family. Existing
--     rows: the task's family, else the person's family (legacy_key),
--     else the first family — the only one that existed when they were
--     written.
--
-- Rollback note: the old main-branch code inserts tasks without family_id
-- for "дело дома". It would now get an error. Roll back with MODE=legacy
-- on this code, not by deploying old main.
--
-- One transaction.

CREATE OR REPLACE FUNCTION sync_owner() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.assignee IS DISTINCT FROM OLD.assignee
           AND NEW.member_id IS NOT DISTINCT FROM OLD.member_id THEN
            NEW.member_id := (SELECT id FROM members WHERE legacy_key = NEW.assignee);
        ELSIF NEW.member_id IS DISTINCT FROM OLD.member_id
           AND NEW.assignee IS NOT DISTINCT FROM OLD.assignee THEN
            NEW.assignee := (SELECT legacy_key FROM members WHERE id = NEW.member_id);
        END IF;
    ELSE
        IF NEW.member_id IS NULL AND NEW.assignee IS NOT NULL THEN
            NEW.member_id := (SELECT id FROM members WHERE legacy_key = NEW.assignee);
        ELSIF NEW.assignee IS NULL AND NEW.member_id IS NOT NULL THEN
            NEW.assignee := (SELECT legacy_key FROM members WHERE id = NEW.member_id);
        END IF;
    END IF;

    IF NEW.family_id IS NULL AND NEW.member_id IS NOT NULL THEN
        NEW.family_id := (SELECT family_id FROM members WHERE id = NEW.member_id);
    END IF;
    IF NEW.family_id IS NULL THEN
        RAISE EXCEPTION 'family_id is required for %', TG_TABLE_NAME
            USING ERRCODE = 'not_null_violation';
    END IF;

    RETURN NEW;
END
$$ LANGUAGE plpgsql;


ALTER TABLE pauses
    ADD COLUMN family_id INTEGER REFERENCES families(id) ON DELETE CASCADE;

UPDATE pauses p
   SET family_id = COALESCE(
           (SELECT t.family_id FROM tasks t WHERE t.id = p.task_id),
           (SELECT m.family_id FROM members m WHERE m.legacy_key = p.scope_person),
           (SELECT id FROM families ORDER BY id LIMIT 1));

ALTER TABLE pauses ALTER COLUMN family_id SET NOT NULL;
