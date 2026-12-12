-- ============================================================
-- 005 — подтверждения агента и второй участник дела
-- ============================================================
--
-- Что делает:
--
--   * pending_actions — действия, которые агент выполнит только после
--     кнопки «Да»: удаление серии, удаление нескольких дел, правило
--     семьи. Кнопку нажимают позже, иногда после перезапуска бота,
--     поэтому запрос хранится в базе, а не в памяти. Выполняет его код
--     по нажатию — модель «нажать» кнопку не может;
--
--   * tasks.partner_member_id — второй участник дела. «Математика
--     с Севой» занимает время и Севы, и родителя, который ведёт
--     занятие. Без этой колонки планировщик поставил бы родителю второе
--     дело на то же время.
--
-- Существующие данные не меняет. Одной транзакцией.

CREATE TABLE pending_actions (
    id           SERIAL PRIMARY KEY,
    family_id    INTEGER     NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    member_id    INTEGER              REFERENCES members(id)  ON DELETE SET NULL,  -- кто попросил
    kind         TEXT        NOT NULL,
    payload      JSONB       NOT NULL,

    -- Что увидит человек над кнопками: «Удалю насовсем: Глеб —
    -- тренировка гейлик (СР), 3 будущих занятия».
    summary      TEXT        NOT NULL,

    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- Сутки на ответ. Нажатие на старую кнопку через неделю не должно
    -- удалить то, о чём человек давно забыл.
    expires_at   TIMESTAMPTZ NOT NULL DEFAULT NOW() + INTERVAL '1 day',
    resolved_at  TIMESTAMPTZ,
    resolution   TEXT,

    CONSTRAINT action_kind_known CHECK (
        kind IN ('cancel_series', 'cancel_tasks', 'set_rule')
    ),
    CONSTRAINT action_resolution_known CHECK (
        resolution IS NULL OR resolution IN ('confirmed', 'declined', 'expired')
    )
);

CREATE INDEX idx_pending_actions_open ON pending_actions (family_id)
    WHERE resolved_at IS NULL;

ALTER TABLE tasks
    ADD COLUMN partner_member_id INTEGER REFERENCES members(id) ON DELETE SET NULL;

CREATE INDEX idx_tasks_partner ON tasks (partner_member_id, date)
    WHERE status = 'pending' AND partner_member_id IS NOT NULL;
