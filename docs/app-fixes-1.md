# Fixes after the first phone test (owner, 23.12): server

Real case in the app chat, 23.12 14:25:
- "Добавь смену работы для Саши сегодня с 6 до 7" -> "Смена Саши добавлена: сегодня, 06:00–07:00. Это уже прошло. Если имелось в виду 18:00–19:00, скажи, и я исправлю."
- "Ну конечно 18:00-19:00" -> "Смена Саши теперь сегодня с 18:00 до 19:00, а прежняя, с 06:00 до 07:00, удалена."
- "А зачем ты добавлял 6-7 если не был уверен" (a question, not a request) -> "Теперь смена Саши добавлена: сегодня, 18:00–19:00. Смены 06:00–07:00 в календаре нет, потому что я её не создавал." So a second identical block was added on a question.
- Result: two identical blocks Sasha 18:00–19:00 today.

First find the real cause: look at the tool calls of these turns in message_log (production, read only) and say what happened. Then:

1. `set_block`: the same block (member, kind, date or weekdays, start, end) already exists -> no second row, return the existing one with a clear note. In code, not in the prompt.
2. `set_block` for today with a time that has fully passed, when the same hours +12 are still ahead -> do not save, return `ask` with two options (18:00–19:00 / 06:00–07:00), the same mechanism as for tasks. If the person clearly said morning or 24h time, save as said.
3. The reply says something was added, moved or deleted, but no changing tool succeeded in this turn -> one nudge in `_nudge` (like NUDGE_BUTTON): call the tool now or correct the answer. Must not fire when the reply only describes what already exists.
4. `week_start`: all seven days (migration 019 changes the CHECK).
5. `PATCH /family/members/{id}`: also `role`, owner only, values of `member_role`. The owner can change their own role too. Role is only a family relation, it never changes rights or ownership.
6. Calendar in the past (video, 23.12): every day back to 2025 is filled with dailies, although the app did not exist yet.
   - A daily appears only from the date it was created (`created_at` in the family timezone). The same for weekday blocks (school, sleep).
   - `GET /calendar` and `/today` return `min_date`: the first day of the month three months back (on 23.12.2026: 2026-09-01). Days before it come back with empty `items`.
   - `POST/DELETE .../done` with a `date` before today: 400 `past_day`. Also for tasks whose own date is before today. The bot and the agent keep working as before.
   - `/today` and one day of `/calendar` still match.
7. Tests for each point; agent_eval cases for 1–3 built from the real dialogue above.
