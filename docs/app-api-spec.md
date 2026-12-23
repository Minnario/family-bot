# App API: Calendar, Tasks, Settings, Chat (stage 2)

Auth, family isolation, permissions and error format: same as `/me`, `/today`, `/items/.../done`.
The app is NOT connected to Telegram: no endpoint sends to Telegram, edits digests or reads the bot token.
Reuse the queries and guards of the bot and the agent; do not write parallel logic.
One commit per part. Each part has its own tests.

## Part A. Calendar
- `GET /calendar?from=YYYY-MM-DD&to=YYYY-MM-DD`, both dates included, 62 days at most (else 400).
- Response: `now`, `timezone`, `days: [{date, items}]`. Items have exactly the `/today` format and order. Days without items are returned with an empty list.
- `/today` and one day of `/calendar` must give the same items (add a test).
- Dailies appear on every day. `done` for a daily = marked on that day.
- `POST/DELETE /items/{kind}/{id}/done` gets an optional `date`, used only for dailies; default is today.

## Part B. Tasks
- `GET /tasks`: `todo` = open tasks without a date, no dailies, no series; `done_today` = the same kind of tasks closed today (family timezone).
- New field `tasks.urgent` (migration, default false). Item format gets `urgent`. In `todo` urgent goes first.
- `POST/DELETE /items/{kind}/{id}/urgent`, same rights as done.
- The agent can set and clear `urgent` when a person says a task is urgent. Add eval cases.

## Part C. Settings
- Personal app settings, new table, one row per member: `language` (en, ru, uk, fr, es, de), `theme` (ostin, sky, matcha, lilac, mono, latte), `week_start` (any day, monday … sunday, since migration 019; default monday), `time_format` (24h, 12h; default 24h), `notifications_on`, `reminder_leads` (default 60, 10, 0), `morning_summary_on`, `morning_summary_time` (default 08:00).
- They are separate from the digest and reminder settings of the bot and must not change them. Notification settings are only stored for now; push comes later.
- `GET /settings`, `PATCH /settings` (only the sent fields, validated).
- `PATCH /me`: change own name.
- `GET /family`: members with rights. `PATCH /family/members/{id}`: name, email, rights; owner only, else 403. The owner cannot remove their own rights.
- Delete account is NOT part of this stage: no endpoint.

## Part D. Chat with Ostin
- One shared family chat of the app, with its own history table. It is separate from the Telegram history.
- `GET /chat?before=&limit=`: messages, newest page first: id, author (member or ostin), text, created_at, pending action (if any) with its state.
- `POST /chat {text, client_id}`: saves the message, runs the same agent loop, returns the reply. `client_id` makes a repeat safe: no second run, no second task.
- `POST /chat/actions/{id}/confirm` and `/cancel`: the existing `pending_actions` mechanism. A repeated tap is not an error.
- Right `can_message_agent` is required, else 403.
- Agent failure or timeout: the person's message stays, the answer is a clear error the app can retry.
- Limits (10 messages a day after the trial) come at the payments stage, not now.
- Tests use a fake model. The real model runs only in agent_eval.

## Decisions (owner, 23.12)

General
- Past days are returned too (done tasks are visible there). Series instances beyond the
  14-day expansion window come with `id: null`, `series: true` and cannot be ticked.
- Items get `deadline` (date or null) besides `urgent`.
- The agent code loads the Telegram library (shared modules), but the API never creates a
  Telegram bot, reads its token or sends anything. A test checks that no bot is created.

A. Calendar
- `/today` is the calendar of one day: one builder, so they cannot drift apart.
- `from > to`, a bad date or more than 62 days: 400 `bad_range`.
- `date` on `/items/.../done` is for dailies only; a future day is 400 `bad_date`, a past day
  400 `past_day` (changed by docs/app-fixes-1.md, point 6).

B. Tasks
- Urgent items go first in `todo`; then the usual order (deadline, id).

C. Settings
- Defaults: `language` null (the app uses the phone's language until the person picks one),
  `theme` ostin, `notifications_on` true, `morning_summary_on` true.
- `reminder_leads`: values from the bot's allowed set (0, 5, 10, 15, 20, 30, 45, 60, 90,
  120, 180), no repeats.
- `PATCH /me` and `PATCH /family/members/{id}`: a name has letters, digits, space, hyphen,
  apostrophe, dot (400 otherwise). It must differ, case ignored, from the names and aliases of
  the other members (409 `name_taken`); the member's own aliases stay theirs. The old name goes
  to `aliases`, so the agent still knows who is meant. `role` too (owner only, own role
  included); it never changes rights or ownership.
- `GET /family`: emails are shown to the owner only.
- Email of a member changed: their app sign-in link is removed, so the old address no
  longer enters. The owner cannot change their own email here (400), nor remove their own
  rights (400). Email taken in any family: 409 `email_taken`.

D. Chat
- `can_message_agent` is required for all chat endpoints. Confirm/cancel also need the
  right to edit tasks (as the bot buttons); any member with it may press.
- A typed "yes"/"no" answers only the last proposal made to the same person: the chat is
  shared, Sasha's "yes" must not confirm a proposal made to Vova.
- Replies are plain text. A calendar the agent shows comes as
  `calendars: [{from, to, member_id}]`; the app opens its own calendar.
- Ostin introduces himself once per person, Telegram and app together.
- Same `client_id` again: answered -> the saved reply; still running -> 409 `in_progress`;
  failed before -> run again.
- Model unavailable or timeout: the person's message stays, 503 `agent_unavailable` /
  `agent_timeout`; the app may resend with the same `client_id`. What the failed turn already
  saved is shown to the model as done, so the resend does not repeat it.
- One chat turn per family at a time: a second one waits. Chat turns have their own threads.
- Limits (`app/api/limits.py`, counted in the database): per member 20 messages an hour, 100 a
  day, one running turn; per family 200 a day. Over a limit: 429 `rate_limited` with
  `retry_after` (seconds, also the `Retry-After` header); the message is not saved.
- `/calendar`: `to` at most two years ahead (400 `bad_range`).
- FastAPI's own validation errors are 422 `{"error": "bad_request", "field"}`.
