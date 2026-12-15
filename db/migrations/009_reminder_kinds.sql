-- no-transaction
-- ============================================================
-- 009 — виды напоминаний для своих настроек
-- ============================================================
--
-- 15.12 Вова: по умолчанию напоминать за час, за 10 минут и в момент
-- начала, а человек может сказать «мне напоминай за 15 минут». Каждой
-- ступени нужен свой вид (защита от дублей — ключ task_id, kind, день),
-- поэтому добавляются виды для всех минут, которые можно выбрать:
-- 5, 15, 20, 45, 90, 120 и 180 (60, 30, 10 и start уже есть с 001).
--
-- no-transaction: ALTER TYPE … ADD VALUE нельзя использовать в той же
-- транзакции. IF NOT EXISTS делает файл безопасным для повтора.
-- ============================================================

ALTER TYPE reminder_kind ADD VALUE IF NOT EXISTS 'lead_5';
ALTER TYPE reminder_kind ADD VALUE IF NOT EXISTS 'lead_15';
ALTER TYPE reminder_kind ADD VALUE IF NOT EXISTS 'lead_20';
ALTER TYPE reminder_kind ADD VALUE IF NOT EXISTS 'lead_45';
ALTER TYPE reminder_kind ADD VALUE IF NOT EXISTS 'lead_90';
ALTER TYPE reminder_kind ADD VALUE IF NOT EXISTS 'lead_120';
ALTER TYPE reminder_kind ADD VALUE IF NOT EXISTS 'lead_180';
