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
- `GET /family`: members with rights. `PATCH /family/members/{id}`: name, email, rights; owner only, else 403. The owner cannot remove their own rights. (Stage 3: admins too, see part E.)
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
  included); it never changes rights or ownership. (Stage 3: admins, `relation`; part E.)
- `GET /family`: emails are shown to the owner only (stage 3: and admins).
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
  day, one running turn; per family 200 a day; all new families (with a trial) together
  `APP_AI_NEW_FAMILIES_PER_DAY` a day (default 200; the owner's family is not counted). Over a limit: 429 `rate_limited` with
  `retry_after` (seconds, also the `Retry-After` header); the message is not saved.
- `/calendar`: `to` at most two years ahead (400 `bad_range`).
- FastAPI's own validation errors are 422 `{"error": "bad_request", "field"}`.

## Part E. Sign-up, families, members (stage 3, part A; docs/app-signup.md)
- `APP_SIGNUP` in .env: `off` (default; also any unknown value), `list` (only `APP_SIGNUP_LIST`,
  comma separated, case ignored), `open` (works as `list` and logs an error until the owner sets
  `signup.OPEN_ALLOWED`; review finding 6 is fixed). Addresses are never committed.
- `GET /account` for any verified account: `{email, state: "member" | "invited" | "no_family",
  can_create_family}`. `invited`: a live invitation to this address (part F), or a member whose
  address was there before invitations; then also `invitation: {family_name, inviter_name,
  member_name}`. An address only typed on a member's screen does not make anyone `invited`.
- `POST /family {name, my_name, relation?, timezone}`: family + owner + sign-in in one
  transaction; answers like `/me`. A repeat by the same account (or a member) answers with
  their family. `invited` → 409 `invited`; not allowed → 403 `signup_closed`; the address is typed on a
  member of some family (not invited) → 409 `email_taken` (`can_create_family` is false); a time zone the
  server does not know → 400 `bad_value` `timezone`. `trial_ends_at` = 7 days (not enforced).
- Member fields (`/me.member`, `GET /family`, member answers): `kind`, `relation`, `role` (copy of
  `relation`), `is_owner`, `is_admin` (true for the owner), `can_use_app`, `can_get_reminders`,
  `can_message_agent`, `can_edit_tasks`, `can_mark_done`, `can_see_all`. For admins
  `can_use_app`, `can_message_agent`, `can_edit_tasks`, `can_mark_done`, `can_see_all` are always
  true (400 `admin_rights` / `own_rights` on false); reminders stay a personal choice.
- `POST /family/members {name, kind, relation?, email?, age?, is_admin?, rights…}` (admins):
  defaults by kind — adult: all rights on; child: view-only (no app, no reminders, no chat, no
  change, no ticks; sees all). Answers with the member.
- `PATCH /family/members/{id}` (admins): + `kind`, `relation`, `age`, `is_admin`,
  `can_mark_done`, `can_see_all`. An admin cannot change the owner's rights, email, kind or admin
  status (403 `owner_protected`); the owner's kind never changes (400 `owner_kind`). Adult →
  child: not admin, a child's rights (app and email stay); a relation that does not fit is
  cleared. Child → adult: `can_see_all` true. Admin status taken away: the rights stay on.
  A child is never an admin (400). `can_see_all: false` only for a child (else 400); it turns
  the chat off; chat on together or later → 400 `bad_value` `can_message_agent`.
- Relations: adult partner, mother, father, grandparent, relative, other; child son, daughter,
  relative, other. A member's old value (brother, sister…) stays valid for them.
- Items in `/today`, `/calendar`, `/tasks`: `can_mark` for the person asking. Done: owner,
  admins and `can_edit_tasks` any item; `can_mark_done` own and family items (also an item for
  two where the person is one of them). Urgent: the right to change tasks. A child with
  `can_see_all: false` gets only own and family items (no other people's tasks or busy times,
  no "hidden" marks); any other item by id → 404. Their chat (read and write) → 403.
- Removing a member (admins; not the owner, not oneself):
  `GET /family/members/{id}/removal` → `{member_id, tasks, shared_tasks, series, blocks, goals}`
  for the app's question; `DELETE /family/members/{id}` → `{removed, cancelled, restore_days}`.
  Future and undated tasks of the member are cancelled, shared tasks stay for the other person,
  series and goals stop, busy times go, the sign-in and email are removed; past tasks keep the
  name. `GET /family` lists `removed: [{id, name, kind, removed_at, restore_until}]` for admins.
  `POST /family/members/{id}/restore` within 30 days brings back the member and what was
  cancelled, not the sign-in (name taken meanwhile → 409 `name_taken`; later → 404). Admin status
  and the Telegram link come back too (Telegram only if still free).
- Families without a Telegram chat: digests and reminders are not sent (nothing fails), their
  series are expanded. Digests and reminders go only to a family's Telegram group (no push yet),
  so `can_see_all` changes nothing there for now.

## Part F. Invitations (stage 3, part B points 1–6; docs/app-signup.md)
- Who enters by an address alone: since migration 024 only addresses that were there before
  (the present family). An email written by the API (`POST /family/members`, `PATCH … {email}`)
  needs an invitation: a typo must not open the family to whoever owns that address.
- `GET /family` members: `joined: boolean`; for admins also `invitation: null | {status:
  "pending" | "expired", email, sent_at, expires_at}` and `joined_email` (the address the member
  joined with; may differ from the invited one). Not admins: `invitation: null`.
- `POST /family/members/{id}/invitation {email}` (admins) → the member. Sets the email and
  `can_use_app`, cancels the old invitation, sends a letter with `https://join.ostinai.com/#<token>`
  (token after `#`: never in a server log; only its sha256 is stored). 7 days, once.
  A child → 400 `bad_value` `kind`; the owner by an admin → 403 `owner_protected`; already signed
  in → 409 `already_joined`; address in this or another family → 409 `email_taken` (nothing
  moves); more than 10 a day per family → 429 `invite_limit` with `retry_after`; no mail key
  (`RESEND_API_KEY`) → 503 `mail_off` and nothing is created; the provider refused → 503
  `mail_failed` and nothing stays. Letter in the inviter's app language (en, ru, uk; else English),
  no tracking.
- `DELETE /family/members/{id}/invitation` (admins) → the member. A changed email, access taken
  away, a move to child or a removal cancel the invitation too.
- `POST /invitations/preview {token}`, no sign-in: `{family_name, inviter_name, member_name, email,
  has_account}`. `has_account`: this address already signed in to Ostin (sign in, not create a
  password) — only the holder of a valid token learns it. Any bad token (wrong, used, cancelled,
  expired, member removed, not a string) → 404 `bad_invitation`. 20 an hour per caller address
  (behind Caddy: the last `X-Forwarded-For`) → 429 `rate_limited`.
- `POST /invitations/accept {token}` with a Firebase token → the `/me` body. Links the account to
  THIS member, never creates a person. Same address as invited: Firebase "not verified" is
  enough (the letter proved the mailbox) and the account keeps entering without it. Another
  address: only a Firebase-verified one. Account already in a family → 409 `already_joined`; a
  repeat by the same account → the same answer. `{}` instead of a token: for a verified address
  in state `invited` (signed up in the app without opening the letter); nothing to accept → 404
  `bad_invitation`.
