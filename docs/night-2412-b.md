# Unattended work, part 2, 24.12 (owner is away until tomorrow)

All hard limits of `docs/night-2412.md` stay: no paid API calls, no ssh, no deploy, no real push or mail, no changes in `app/agent/`, local `familybot_test` only, do not ask, choose carefully and write it down.
Work on a new branch `night-2412-b` **from `night-2412`**. Never push `agent` or `main`. Commit and push the branch after every finished step. First commit the two task files `docs/night-2412.md` and this one.

The owner accepts your choices 1 to 6 in `docs/night-2412-report.md`.

## Step 1. Jobs without the bot
Telegram will be switched off, so nothing the app needs may live in the `familybot` process.
A small separate process `app/jobs.py` with a unit file `deploy/familybot-jobs.service` (not installed by you): expands the series for all families at start and every day, and sends push notifications (step 2). While the bot still runs, both may expand at the same time: this must be harmless, prove it with a test. A failure in one family never stops the others. A restart never loses or doubles anything.

## Step 2. Push notifications, server side
Off by default (`APP_PUSH` in .env). Migration, then:
- `POST /devices` `{token, platform, language}` and `DELETE /devices` `{token}`: a device belongs to the account that registered it last; removed when the account loses access.
- The same rules of time as the bot's reminders and the morning and evening digest (reuse the code, do not copy it): family time zone, quiet hours, the person's own settings, `can_get_reminders`, `can_see_all`, items marked done get nothing. A person hears only about own and family items.
- Sender: Expo Push API behind one function, a fake in tests; receipts are read and dead tokens removed; one notification at most once, also after a restart; too late (more than 15 minutes after its time) is not sent.
- Texts in the six app languages (en, ru, uk, fr, es, de), short, the item title and time. `data` carries the item id and the screen to open.
- A shift at 07:00: "an hour before" falls into quiet hours and is lost today (review 2, 11). For push: send it the evening before instead, once.

## Step 3. The join page
Point 7 of part B in `docs/app-signup.md`: static files in `web/join/`, a Caddy block for join.ostinai.com in `deploy/Caddyfile`. Mockups in `../ostin-app/docs/design/signup/` (InviteActivate, InviteExisting). Password rules as in the app (8 characters, lower and upper case, digit, symbol, confirmation). Google and Apple: hidden for now. The Firebase web config is public, but take its values from a small config file with an example; do not copy another repo's `.env`. Strict Content-Security-Policy. CORS on the API only for this origin and only the routes it needs. Six languages, from the browser. Test it locally in a browser if you can, with a fake API.

## Step 4. Deleting an account (the App Store requires it)
- `DELETE /account`: a member who is not the owner loses the sign-in, the email and the devices; the person stays in the family as someone without sign-in. The owner: 409 `owner_must_choose`.
- `POST /family/owner` `{member_id}`: the owner hands the family over to an admin who has joined.
- `DELETE /family` with `{confirm: "<family name>"}`, owner only: closed for everybody at once, really deleted after 30 days by `jobs.py`, `POST /family/restore` before that. AI, reminders and invitations stop at once.
- Tests with two families: the other one keeps every row.

## Step 5. What the review left
Findings 7, 14 and 15 of `docs/review-app-2.md`, and from the report: a letter must be sent after the transaction is saved, and the limit of 10 invitations a day must hold in a race. Not the history clean-up (10): the owner decides.

## Step 6. Review of all new code
The code-reviewer subagent over everything new on this branch, by area: isolation and rights, doubles and lost notifications, the join page as an attacker would see it, deletion. Check each finding in the code, fix the confirmed ones, then one more pass over the fixes.

## Finish
Full local suite green; CLAUDE.md, `docs/app-api-spec.md`, `db/schema.sql` updated. `docs/night-2412-b-report.md` in Russian, one page: done, found, not done, questions with your choice, eval cases needed for BOTH branches together with the estimated price, and the owner's steps on the server in order. Commit, push, stop.
