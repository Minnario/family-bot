-- ============================================================
-- 014 — remember which message a morning/evening digest is
-- ============================================================
--
-- Owner, 20.12: ✅/⏰ redrew only the message where they were pressed.
-- A task closed from a reminder or by the agent kept its buttons in the
-- morning digest, and pressing them again said "Уже закрыто".
--
--   * chat_id, message_id: the digest message in Telegram, so its
--     keyboard can be edited after any change of a task.
--   * markup: the keyboard as sent, rows of {text, callback_data}.
--     The Bot API cannot read a message back, so a row is removed from
--     this copy and the copy is sent as the new keyboard.
--
-- Additive only: old rows keep NULL and are simply not edited.
-- One transaction.

ALTER TABLE digest_log ADD COLUMN chat_id    BIGINT;
ALTER TABLE digest_log ADD COLUMN message_id BIGINT;
ALTER TABLE digest_log ADD COLUMN markup     JSONB;
