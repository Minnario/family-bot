# Family isolation — map and plan

Goal: no family can see or change another family's data through any path
(agent, legacy mode, summaries, buttons, scheduler, commands). Family 1 keeps
working with no `.env` change.

Line numbers are from commit `e6dea5b` (branch `agent`), before any fix.

## 1. Map of leaks

### db.py — SQL without a family filter

| file:line | function | what leaks | path |
| --- | --- | --- | --- |
| app/db.py:60 | `create_task` | no `family_id`: the `sync_owner()` trigger puts a task without a member into the FIRST family | legacy self-check only |
| app/db.py:112 | `create_tasks` | same: legacy "купить хлеб" (no person) written from family 2's chat lands in family 1 | legacy messages |
| app/db.py:160 | `list_open_tasks` | open tasks of ALL families go into the legacy parser prompt; parser can then close/move/cancel them by id | legacy messages |
| app/db.py:198 | `get_task` | any task by id | legacy cancel, button "Перенести" (`post:`) |
| app/db.py:206 | `tasks_for_date` | `family_id=None` = all families | legacy morning/evening digest, `_rerender` in legacy mode |
| app/db.py:242 | `tasks_beyond` | all families | week/month/all summaries |
| app/db.py:269 | `tasks_for_range` | all families | week/month/all summaries |
| app/db.py:327 | `tasks_timed_today` | all families | legacy timed reminders |
| app/db.py:392 | `tasks_daypart_now` | all families | daypart pings (legacy AND agent mode) |
| app/db.py:417, 443, 459, 487 | `tasks_overdue`, `tasks_backlog`, `tasks_daily`, `deadlines_soon` | `family_id=None` = all families | summaries called without a family |
| app/db.py:519 | `create_template` | no family: trigger puts a rule without a person into the first family | legacy "по средам" rules |
| app/db.py:550 | `list_templates` | rules of all families | "правила" command |
| app/db.py:565 | `find_active_template` | matches a rule of another family with the same title → legacy "updates" someone else's rule | legacy rules |
| app/db.py:593, 625, 647, 661, 680 | `update_template`, `drop_future_instances`, `resume_template`, `pause_template`, `delete_template` | change any rule by id | buttons `tpl_on/off/del`, legacy cancel "все" |
| app/db.py:749 | `rule_tasks` | `family_id=None` = all families | `_unified_days` (week/month in agent mode) |
| app/db.py:805, 814 | `marked_habits`, `toggle_habit_mark` | marks of all families; toggle any task id | button `hmark:`, "ежедневные" |
| app/db.py:900, 920, 975 | `complete_task`, `reschedule_task`, `cancel_task` | change any task by id | buttons `done/pto/cancel`, legacy messages |
| app/db.py:308 | `_NOT_PAUSED` | table `pauses` has no `family_id`: a system-wide pause would pause every family | nothing writes `pauses` today — latent only, see decisions |
| app/calendar_view.py:49 | `blocks_for_range` | `family_id=None` = shifts/school of all families | `_unified_days` (week/month in agent mode) |

### ui.py — summaries without a family

| file:line | function | what leaks | path |
| --- | --- | --- | --- |
| app/ui.py:330, 380 | `build_morning`, `build_evening` | family optional; without it all families | legacy scheduler, `try_command` ("что сегодня") in both modes |
| app/ui.py:415, 500 | `_build_period`, `_unified_days` | tasks, rule tasks, blocks, dailies of all families | "сводка на неделю/месяц" in family 2 chat shows family 1 |
| app/ui.py:523, 528 | `build_week`, `build_month` | no family parameter | commands, `_rerender` |
| app/ui.py:538 | `build_backlog` | all families | "список дел", `_rerender` |
| app/ui.py:562 | `build_all` | all families | "вся сводка", `_rerender` |
| app/ui.py:708 | `build_rules` | rules of all families, with pause/delete buttons | "правила", `_rerender` |
| app/ui.py:734 | `build_daily` | habits of all families | "ежедневные", `hmark`, `_rerender` |

### bot.py — buttons and startup

| file:line | function | what leaks | path |
| --- | --- | --- | --- |
| app/bot.py:328 | `_rerender` | family only in agent mode, and only for 🌙/☀; others redraw all families | any button under a summary |
| app/bot.py:477 | `on_callback` `done:` | closes any task id, no family check, no `can_edit_tasks` | button ✅ |
| app/bot.py:482 | `on_callback` `post:` | reads any task (title shown in the menu) | button "Перенести" |
| app/bot.py:491 | `on_callback` `pto:` | moves any task id | postpone menu |
| app/bot.py:501 | `on_callback` `cancel:` | cancels any task id | button ✖ |
| app/bot.py:506 | `on_callback` `hmark:` | marks any task, then shows habits of all families | habit buttons |
| app/bot.py:527, 535, 545 | `on_callback` `tpl_off/tpl_on/tpl_del` | pause/resume/delete any rule id | rules buttons |
| app/bot.py:398 | `on_callback` `cl:` | `try_command(choice)` without family → all-family summary | clarify buttons |
| app/bot.py:589 | `main` | `AGENT_FAMILY_ID` default `"1"`; chat linked only in agent mode, so legacy has no chat→family link | startup |

### handle.py / router.py — commands and legacy messages

| file:line | function | what leaks | path |
| --- | --- | --- | --- |
| app/handle.py:244, 259 | `try_command`, `_run_command` | no family: every summary command shows all families | both modes (router calls it before the agent) |
| app/handle.py:782 | `handle_message` | any chat, linked or not, reads and changes all families; parser task ids are global | legacy mode |
| app/handle.py:716 | `_create_rules` | rules without family, `find_active_template` across families | legacy mode |
| app/router.py:14 | `route_message` | no family resolution; `try_command` gets no family | both modes |

### scheduler.py

| file:line | function | what leaks | path |
| --- | --- | --- | --- |
| app/scheduler.py:105, 118 | `morning_digest`, `evening_digest` | all families to the `.env` chat | legacy mode |
| app/scheduler.py:255 | `timed_reminders` | all families to the `.env` chat | legacy mode |
| app/scheduler.py:294 | `daypart_reminders` | all families to the `.env` chat — **also in agent mode** | both modes |
| app/scheduler.py:135, 167 | `family_digests`, `family_reminders` | correct per family, but one family's error stops the loop for the rest | agent mode |
| app/scheduler.py:323 | `expand_week_templates` | not a leak: copies `family_id` from each rule | — |

### agent (app/agent/loop.py) — entry points

| file:line | function | what leaks | path |
| --- | --- | --- | --- |
| app/agent/loop.py:587 | `handle_agent_message` | family = writer's family, not the chat's: a family-2 member in family 1's group gets family-2 data shown in family 1's chat; history of the chat mixes families | agent messages |
| app/agent/loop.py:567 | `_identify` | `user_id=None` → `family_by_chat(chat) or 1` → acts as family 1 owner in any chat | messages without `from_user` |
| app/agent/loop.py:717 | `on_confirm` | uses presser's family, does not check the chat's family | ✅/✖ |

`app/agent/store.py` and `tools.py` filter every query by `family_id` — already safe.

## 2. Plan (groups, in this order)

1. **db layer** — every function above takes `family_id` and filters by it;
   writes pass `family_id` explicitly. `db.family_by_chat`, `db.legacy_family`.
2. **summaries (ui.py, calendar_view)** — every `build_*` takes a required `family_id`.
3. **router / handle** — family resolved once from `chat_id`; unknown chat → refuse + log.
   Legacy mode serves only a family that has legacy members.
4. **buttons (bot.py)** — family of the chat; task/rule must belong to it;
   agent mode: presser must be a member of that family with `can_edit_tasks` (or owner).
5. **agent entry (loop.py)** — chat family must equal writer's family; no `or 1`.
6. **scheduler** — per family, own chat, own quiet hours, try/except per family.
7. **startup** — the `.env` chat is linked in both modes; default family is explicit and logged.

## 3. Notes from the work

- Group 2, test "legacy task without a person goes to the chat's family"
  passed before the fix. The test is right, the path was safe only by
  luck: the `sync_owner()` trigger puts such a task into the FIRST family,
  and family 1 is first. Now `family_id` is written explicitly.

- Group 4: the legacy timed reminder test passed before the fix — the
  test was wrong, not the code. Helper `leaks()` split text on spaces and
  missed titles inside `<b>…</b>`. Fixed (regex); groups 1–3 re-run with
  the stricter helper and still pass.
- Group 4, agent mode: daypart pings (12:00, 17:00) were one job for the
  `.env` chat with all families' tasks. Now `family_dayparts()` runs every
  minute and sends each family's tasks to its own main chat, in its own
  time zone, skipping its quiet hours. For family 1 the chat and times are
  the same; the ping can come up to a minute later than before.

## 4. Decisions for Vova

1. **Default family for the `.env` chat.** At startup the `.env` group is
   linked to `AGENT_FAMILY_ID`, or to family 1 if it is not set (logged as a
   warning). Already linked chats are never moved. On the server the chat is
   already linked (agent mode linked it), so nothing changes. Keep the
   default, or require `AGENT_FAMILY_ID` and refuse to start without it?
2. **Private chats.** A private chat with the bot (chat id = user id) belongs
   to the family of the linked member. Unlinked private chats are refused.
   OK, or should private chats be refused completely?
3. **Legacy mode serves only a family with legacy members** (the old
   `assignee` names, i.e. family 1). Any other family in `MODE=legacy` gets
   «В старом режиме бот работает только для основной семьи.» Summaries still
   work for it. OK?
4. **Button rights.** Agent mode: every task/rule button (✅, ⏰ and its menu,
   ✖, habit mark ☐, ⏸/▶️/🗑 of rules) needs a member of the chat's family who
   is the owner or has `can_edit_tasks`. This includes marking a habit —
   strictest reading of «Менять и удалять дела — только взрослые». A child
   with a phone will not be able to tick their own habit. Legacy mode keeps
   the old behaviour (anyone in the family chat), because the old bot never
   linked Telegram users to members. OK, or relax habit marks?
5. **`sync_owner()` trigger still falls back to the first family** when a row
   comes with no `family_id` and no member (migration 004). All code now
   passes `family_id` explicitly, so the fallback is not reached. Changing it
   to an error needs migration 012 and would break the old `main` code if it
   is ever deployed again for a rollback. Not done; do you want it?
6. **Table `pauses` has no `family_id`.** A system-wide pause would pause
   every family. Nothing writes this table today (legacy "pause" answers
   «ещё не реализовано»). Not fixed; needs migration 012 when pauses are built.
7. **Agent daypart pings** now go per family every minute inside 12:00–12:10
   and 17:00–17:10 (family time zone), skipping the family's quiet hours.
   Before: one job at exactly 12:00/17:00 Dublin. Same chat for family 1.
8. **Review 🟠1 — rollout of button rights.** In agent mode a family 1
   member who never picked «Кто ты?» (no `telegram_user_id`) or has no
   `can_edit_tasks` can no longer press ✅/⏰/✖. Before switching the server,
   check `SELECT name, telegram_user_id, can_edit_tasks, is_owner FROM members
   WHERE family_id = 1;` — everyone who uses buttons must be linked and allowed.
9. **Review 🟠2 — other chats.** Only linked chats (the `.env` group) and
   private chats of linked members are served. A second group or a private
   chat in legacy mode now gets «Этот чат не привязан к семье.» If the family
   uses another chat, it must be added to `family_chats` first.

Review 🟡3 (default logged on every start) and 🟡4 (clarify memory keyed by
message only, harmless: family is checked after) — left as they are.

## 5. Answers (Vova, 18.12)

1 — keep. 2 — yes. 3 — yes. 4 — relax: own and family habits — any member
with `can_use_app`; someone else's — only `can_edit_tasks` (done, `487e4c2`).
5 and 6 — one migration 012 (done, `88c489d`). 7 — fine.
8 — server checked: Вова and Саша linked, `can_edit_tasks = t`; children
not linked.
9 — the .env group plus private chats of members who picked themselves; all other chats refused. Already the behaviour; locked by a test.
