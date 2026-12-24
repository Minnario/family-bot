-- no-transaction
-- ============================================================
-- 021 — new relations: partner, relative
-- ============================================================
--
-- docs/app-signup.md, part A: the relation is optional and changes no
-- rights; couples and families without children use Ostin too. An adult
-- may be a partner, mother, father, grandparent, relative or other; a
-- child a son, daughter, relative or other. Old values (brother,
-- sister) stay valid for those who have them.
--
-- The no-transaction marker is required: a value added by ALTER TYPE
-- cannot be used in the same transaction (022 uses none of them, but
-- keeps the rule). IF NOT EXISTS makes a repeat safe.
--
-- Check:
--   psql -d familybot -c "SELECT unnest(enum_range(NULL::member_role))"
-- Ten rows expected.
-- ============================================================

ALTER TYPE member_role ADD VALUE IF NOT EXISTS 'partner';
ALTER TYPE member_role ADD VALUE IF NOT EXISTS 'relative';
