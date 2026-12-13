-- ============================================================
-- 007 — память семьи: факты, которые агент помнит всегда
-- ============================================================
--
-- Боевой случай 13.12: «Сохрани как правило: мой график начинается
-- с пятницы по четверг». В family_rules только три вида правил
-- (тихие часы, окно занятий, дни без занятий), и агенту было некуда
-- это записать.
--
-- Здесь — всё, что не дело, не занятость и не механическое правило:
-- «рабочая неделя Вовы — с пятницы по четверг», «Камилла спит днём
-- после обеда», «по субботам бассейн не планировать». Заметки
-- показываются агенту в каждом сообщении. Удаляются фразой «забудь…».
--
-- Существующие данные не меняет. Одной транзакцией.

CREATE TABLE family_notes (
    id          SERIAL      PRIMARY KEY,
    family_id   INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    -- О ком заметка; NULL — о всей семье.
    member_id   INTEGER              REFERENCES members(id) ON DELETE CASCADE,
    text        TEXT        NOT NULL,
    created_by  INTEGER              REFERENCES members(id) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- Заметка — короткий факт, не документ: каждая уходит модели
    -- в каждом сообщении и стоит денег.
    CONSTRAINT note_text_short CHECK (length(text) BETWEEN 1 AND 500)
);

CREATE INDEX idx_family_notes_family ON family_notes (family_id);
