# Sign-up, families, admins, invitations (owner, 24.12)

Stage 3 of the app. Mockups: ../ostin-app/docs/design/signup/. Rules here win over the mockups.
Do part A first (plan and questions, code, tests, commit), then stop. Part B is a separate task after the owner has set up the email service and DNS.

## Decisions
- An account (Firebase user) is personal; the family's data is shared. One account = one family.
- Every member is an **adult** or a **child**. This decides default rights. The relation (partner, mother, father, grandparent, relative, other…) is optional and changes nothing in rights: couples and families without children use Ostin too. Existing relations stay as they are.
- **Owner**: one per family, the creator. Only the owner deletes the family, manages payment, hands ownership over.
- **Admins**: adults with the same rights as the owner in everything else: people, relations, rights, family settings, invitations. An admin cannot change the owner's rights, remove the owner or take away their admin status. A child can never be an admin.
- **Child with a sign-in is view-only at first**: sees the whole family calendar and tasks, marks nothing. Marking done, changing tasks, writing to Ostin are separate switches of a parent, all off. With marking on: own and family items only, never someone else's. A fourth switch, "See everyone's tasks", is ON by default; with it off the child sees only own and family items. A child's own sign-in opens last (legal check first); the rights are built now.

## Part A. Accounts, families, members
1. **Closed by default.** `APP_SIGNUP` in .env: `off` (default), `list` (only addresses in `APP_SIGNUP_LIST`), `open`. Every new family costs AI money, and review finding 6 (docs/review-app-1.md) must be fixed before `open`. Addresses are never committed.
2. Migration: adult/child, is_admin, can_mark_done, can_see_all, optional relation with the new values. Existing data: everyone keeps what they can do now; nobody becomes an admin automatically; sons and daughters are children, the others adults. By role, not by names or ids.
3. `GET /account` for any verified account: `{email, state: "member" | "invited" | "no_family", can_create_family}`. `/me` keeps working as now.
4. `POST /family` `{name, my_name, relation?, timezone}`: creates the family and the owner in one transaction; a repeat by the same account returns the same family. Time zone from the phone, checked against the known list. trial_ends_at = 7 days from now, not enforced yet.
5. `POST /family/members` `{name, kind, relation?, rights…}`; `PATCH /family/members/{id}` gets the new fields; admins may do what only the owner could. Removing a member: propose in the plan what happens to their tasks, shifts and series, do not build it before the owner answers.
6. `permissions.py`: can_mark_done as above, for the app; the server refuses, not only the app. No separate work for the bot's buttons: they share this file, that is enough. Items in /today, /calendar, /tasks tell the app whether this member may mark them.
   New right `can_see_all` (default true for everyone, a parent can turn it off for a child only). Off: the server returns only the child's own items and family items in /today, /calendar, /tasks and in reminders and digests to that child; other people's tasks, shifts and busy times are left out completely, without "something hidden" marks. What the child cannot see, the child cannot mark or change either, also by a direct request with the item's id (404). An item for several people is visible if the child is one of them.
   The family chat is shared and mentions everyone's plans, so it needs `can_message_agent` to read as well as to write, and it is not available while `can_see_all` is off: the server refuses both, and PATCH answers with a clear error if a parent turns the chat on.
7. The bot, the digests and the scheduler must work with families that have no Telegram chat: nothing is sent, nothing fails, their series are still expanded. The agent knows the relation if there is one and never assumes that a family has children.
8. Family isolation: tests with two families for every new endpoint. One account must not reach another family by any request.
9. A daily limit of AI turns for all families together (env, with a sensible default), on top of the present limits.

## Part B. Invitations (later)
1. Table of invitations: hash of a random token, member, email, who invited, expires after 7 days, used, cancelled. The token itself is never stored or logged. One live invitation per member: a new one cancels the old. Cancelled when the member's email or access changes.
2. `POST` / `DELETE /family/members/{id}/invitation` for admins. At most 10 a day per family. An email that is already in another family: a clear error, nothing is moved.
3. `POST /invitations/preview` `{token}`, no sign-in, limited per address: family, inviter, the member's name, the invited email, whether to sign in or create a password. Any bad token: one and the same answer.
4. `POST /invitations/accept` with a Firebase token and the invitation token. Connects the account to THIS member, never creates a person. Works once, safe when repeated by the same account.
   - The account's email equals the invited one: the letter proves the mailbox, no second confirmation letter is asked for. `current_member` must then accept this linked account although Firebase says "not verified".
   - The email differs (Google or Apple with another or hidden address): only with an email verified by Firebase; allowed, because the link is personal; admins see which address joined.
   - The account is already in another family: refused.
5. If the invited person skips the letter and signs up in the app with the same verified email, `GET /account` answers `invited` and the app shows the same Join screen.
6. Letters: `app/mailer.py`, one provider behind one function (Resend planned), key in .env, a fake one in tests. Texts in the inviter's app language, English if missing. No tracking of opens or clicks.
7. The join page: a small static page served by Caddy at join.ostinai.com (`/#<token>`: after `#`, so the token never reaches logs). Mockups InviteActivate and InviteExisting. Create a password or sign in, Apple and Google, then "Open Ostin". Strict Content-Security-Policy, no third-party scripts except Firebase sign-in.

## Finish of part A
run_all; agent_eval --runs 3: 100% and 0 unstable. Update CLAUDE.md, docs/app-api-spec.md, db/schema.sql. Commit, push. The owner runs the deploy.

## API names for part A (agreed with the app, 24.12)
- `/me.member` and the members in `GET /family`: `kind: "adult" | "child"`, `relation: string | null`, `is_owner`, `is_admin`, `can_use_app`, `can_get_reminders`, `can_message_agent`, `can_edit_tasks`, `can_mark_done`, `can_see_all`. The old `role` stays as a copy of `relation` until the app no longer reads it.
- Items in `/today`, `/calendar`, `/tasks`: `can_mark: boolean` for the person who asks.
- `POST /family` answers with the same body as `/me`. `POST /family/members` and `PATCH /family/members/{id}` answer with the member.
- `relation` for an adult: partner, mother, father, grandparent, relative, other. For a child: son, daughter, relative, other. Old values (brother, sister…) stay valid for those who have them, but are not offered.
- `kind` can be changed by an admin, not for the owner. Adult → child: admin status is removed and the rights become a child's defaults (can_use_app and the email stay as they are). Child → adult: `can_see_all` becomes true, the other rights stay. An adult with `can_see_all: false` is refused.
- `PATCH` with `can_see_all: false` also turns `can_message_agent` off if it is not sent; sent as true together → 400 `bad_value`, field `can_message_agent`.

## Answers to the plan of part A (24.12)
1. **Removing a member**: as you propose. Before that the server returns what will be affected (counts of future tasks, series, shifts), so the app can ask "Remove Gleb? 12 future tasks and 2 series will be cancelled". Admins may do it; nobody removes the owner or themselves. Undo within 30 days by an admin (`restore`): the member and what was cancelled with them come back, the sign-in does not. Build the endpoints now; the app gets its screen later.
2. **Right to mark at the migration**: as you propose (can edit tasks OR uses the app). New children start with it off.
3. **Adult with "mark" but without "change"**: own and family items only, like a child.
4. **Admin**: can_use_app, can_message_agent, can_edit_tasks, can_mark_done, can_see_all are always on, like the owner's. Reminders stay a personal choice. When admin status is taken away, these rights stay on and can then be changed one by one.
5. **`open`**: not in part A. Until review finding 6 is fixed, `open` works as `list` and writes an error to the log: a wrong setting must not stop the API for the family. That fix is a separate task.
6. **Common AI limit**: 200 turns a day for all new families together (env). The owner's family is not counted here, its own limits stay.
7. **Telegram**: no work for it (owner, 24.12: he stops using Telegram for this as soon as the app is ready). No checks of the group, no `in_telegram` error, no new rules, buttons or texts in the bot, nothing for linking to Telegram. The bot only has to keep running as it is now until it is switched off. Still needed, because the app depends on it: families without a Telegram chat must not break the scheduler, and their series are expanded.
8. **Paid check**: the cheaper way, together with what 7698947 (docs/eval-savings.md) still needs, one run for both. Budget up to $1.
