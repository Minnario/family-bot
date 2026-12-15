-- ============================================================
-- 010 — настройки напоминаний, напоминания по сменам, тихие часы
-- ============================================================
--
-- 15.12 Вова:
--   * по умолчанию: дело с одним временем — за час, за 10 минут и в
--     момент начала; дело с промежутком и смена — только за час;
--   * если человек сказал, какие напоминания ему нужны, все его дела
--     (и новые, и уже стоящие) напоминаются так;
--   * «спим с 23 до 7» — в это время ни одного сообщения; дневной сон
--     ребёнка тихими часами не считается.
--
-- reminder_prefs — сказанное человеком. Нет строки — значит, по
-- умолчанию (значения — в app/agent/reminders.py). member_id NULL —
-- для всей семьи; своя строка человека важнее семейной.
--
-- block_reminders — отметки об отправленных напоминаниях по сменам
-- (у задач такие отметки в reminders, но смена — не задача).
--
-- Одной транзакцией.

CREATE TABLE reminder_prefs (
    id          SERIAL      PRIMARY KEY,
    family_id   INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    member_id   INTEGER              REFERENCES members(id)  ON DELETE CASCADE,
    -- point — дело с одним временем; range — с промежутком и смены.
    applies_to  TEXT        NOT NULL,
    -- За сколько минут; 0 — в момент начала; пусто — не напоминать.
    leads       SMALLINT[]  NOT NULL,
    source_text TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT pref_applies_known CHECK (applies_to IN ('point', 'range')),
    CONSTRAINT pref_leads_allowed CHECK (
        leads <@ ARRAY[0, 5, 10, 15, 20, 30, 45, 60, 90, 120, 180]::SMALLINT[])
);

-- Одна настройка на человека (или семью) и вид дела.
CREATE UNIQUE INDEX uq_reminder_prefs
    ON reminder_prefs (family_id, COALESCE(member_id, 0), applies_to);


CREATE TABLE block_reminders (
    block_id    INTEGER       NOT NULL REFERENCES blocks(id) ON DELETE CASCADE,
    kind        reminder_kind NOT NULL,
    sent_date   DATE          NOT NULL,
    chat_id     BIGINT        NOT NULL,
    message_id  BIGINT        NOT NULL,
    sent_at     TIMESTAMPTZ   NOT NULL DEFAULT NOW(),

    PRIMARY KEY (block_id, kind, sent_date)
);


-- Тихие часы семьи Вовы — так, как он сказал 15.12: с 23:00 до 07:00.
-- Другое общее правило тихих часов (если было) выключается: правило
-- одно. Для других семей ничего не меняется.
UPDATE family_rules SET active = FALSE
 WHERE family_id IN (SELECT id FROM families WHERE name = 'Sotnikov Family')
   AND kind = 'quiet_hours' AND member_id IS NULL AND active
   AND NOT (time_start = '23:00' AND time_end = '07:00');

INSERT INTO family_rules (family_id, member_id, kind, time_start, time_end, source_text)
SELECT f.id, NULL, 'quiet_hours', '23:00', '07:00',
       'время сна с 23 до 7 — никаких напоминаний (Вова, 15.12)'
  FROM families f
 WHERE f.name = 'Sotnikov Family'
   AND NOT EXISTS (
        SELECT 1 FROM family_rules r
         WHERE r.family_id = f.id AND r.kind = 'quiet_hours' AND r.member_id IS NULL
           AND r.active AND r.time_start = '23:00' AND r.time_end = '07:00');
