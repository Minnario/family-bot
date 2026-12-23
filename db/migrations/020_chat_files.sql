-- ============================================================
-- 020 — photos and files in the app chat (docs/app-chat-files.md)
-- ============================================================
--
--   * pending_actions: a new kind, add_tasks — tasks read from a photo or
--     file, saved only after the person's ✅ (propose_tasks).
--   * app_chat_messages.attachments: [{kind: photo|pdf, name}] of the
--     person's message. The files themselves are never stored.
--   * app_chat_messages.weight: how much a message counts in the limits;
--     a message with files counts as 3.
--
-- Additive; the CHECK only gets one more value. One transaction.

ALTER TABLE pending_actions DROP CONSTRAINT action_kind_known;
ALTER TABLE pending_actions ADD CONSTRAINT action_kind_known CHECK (
    kind IN ('cancel_series', 'cancel_tasks', 'set_rule', 'apply_plan', 'add_blocks', 'add_tasks'));

ALTER TABLE app_chat_messages ADD COLUMN attachments JSONB    NOT NULL DEFAULT '[]';
ALTER TABLE app_chat_messages ADD COLUMN weight      SMALLINT NOT NULL DEFAULT 1;
