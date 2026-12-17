-- ============================================================
-- 011 — убрать одинаковые открытые дела
-- ============================================================
--
-- 15.12 Вова: в сводке на неделю «отменить подписку на Курсере» стояло
-- четыре раза, «Staff Christmas Gift Collection» — три, «Christmas
-- Party» — два. Модель решила, что прошлые дела «не создались», и
-- создала их заново. Теперь create_task такое не создаёт (код), а уже
-- созданные копии отменяем здесь: остаётся дело с наименьшим id.
--
-- Одинаковые — та же семья, название (без учёта регистра и пробелов по
-- краям), список, день, время начала и конца, часть суток, срок, человек
-- и напарник. (Review 17.12, item 5: first version ignored part of day,
-- so "brush teeth" morning and evening looked like one task. On the
-- server it cancelled nothing, so the fix changes no data there.) Не удаляем, а ставим
-- cancelled, как и всё остальное в боте: факт остаётся в базе.
--
-- Схема не меняется — только данные. Одной транзакцией.

UPDATE tasks t
   SET status = 'cancelled', completed_at = NOW()
  FROM (
        SELECT id,
               ROW_NUMBER() OVER (
                   PARTITION BY family_id, lower(btrim(title)), list, date,
                                time_start, time_end, daypart, deadline,
                                member_id, partner_member_id
                   ORDER BY id) AS n
          FROM tasks
         WHERE status = 'pending'
       ) d
 WHERE t.id = d.id
   AND d.n > 1;
