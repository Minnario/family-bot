# Unattended work, 24.12 (owner is away)

The owner cannot answer until tomorrow. Do not stop to ask: take the most careful option, write the question and your choice into the report, go on.

## Hard limits
- Work on a new branch `night-2412` from `agent`. Commit and push that branch after every finished step. Never push `agent` or `main`, never merge, never deploy.
- **No paid API calls**: no agent_eval, no call to the Anthropic API in any form, no Resend or other service. Model answers in tests come from fakes.
- No ssh, no server, no production database, no `.env` changes. Tests use only the local `familybot_test`.
- No force push, no deleting of files or branches that are not yours. No new accounts, no secrets in files.
- If a step cannot be finished safely after three tries: roll it back, write down why, take the next step.
- Changes of the agent's prompt, tools or loop (`app/agent/`) need a paid check later. Avoid them; if a confirmed bug sits there, describe it in the report and do not change it, unless it leaks another family's data.

## Step 1. Review
Run the code-reviewer subagent (the owner asks for it) over the whole server code, one pass per area:
1. Family isolation and access: every endpoint, every agent tool, scheduler, files. Can one account or family reach, change or count another's data? Include can_see_all and view-only children.
2. Accounts and sign-up (part A), auth, limits of requests and of AI money, uploads.
3. Data correctness: dates, time zones and summer time, repeating series, shifts, undo, double sends, races between the bot and the API.
4. Failures: database down, model error or timeout, restart in the middle of work, migrations 021 and 022 run again on existing data.
5. Dead code, duplicates, missing indexes and slow queries, Python 3.9.

Check every finding yourself in the code before you accept it, and prove it with a failing test where possible. Throw away what you cannot confirm. Report: `docs/review-app-2.md`, in Russian, short, numbered, by severity.

## Step 2. Fixes
Fix the confirmed critical and high findings, one commit each, with a test that failed before. Medium: only if small and safe. Also fix finding 6 of `docs/review-app-1.md` (check first whether it is still open), but leave `open` working as `list`: the owner opens sign-up himself.

## Step 3. Tests
Find what matters most and has no test, especially isolation with two families on every endpoint and the rights of a view-only child. Add these tests. The local suite must stay runnable with one command and without network.

## Step 4. Invitations, server side
Part B of `docs/app-signup.md`, points 1 to 6, with a fake mailer. The Resend function is written but without a key it sends nothing: the API then answers 503 `mail_off` and creates no invitation. Not point 7 (the join page), no DNS, no Caddy.

Names for the app:
- Members in `GET /family` get `invitation: null | {status: "pending" | "expired", email, sent_at, expires_at}` and `joined: boolean`.
- `POST /family/members/{id}/invitation` `{email}` → the member. A repeat sends a new letter and cancels the old invitation. For an adult only: a child → 400 `bad_value`, field `kind`.
- `DELETE /family/members/{id}/invitation` → the member.
- `POST /invitations/preview` `{token}` → `{family_name, inviter_name, member_name, email, has_account}`; any bad token → 404 `bad_invitation`. Think over what `has_account` tells a stranger: only the holder of a valid token may learn it.
- `GET /account` with state `invited` also gives `invitation: {family_name, inviter_name, member_name}`.
- `POST /invitations/accept` `{token}` or, for state `invited` with a verified email, `{}` → the same body as `/me`.
- Errors: `email_taken`, `already_joined`, `bad_invitation`, `invite_limit`, `mail_off`.
- An email merely typed on the member's screen, without an invitation, must not open the family by itself on a wrong address. Look at how `link_by_email` works now, keep the present family's sign-ins working, and describe any change in the report.

After this step run the reviewer once more, only over the new code of invitations, and fix what is confirmed.

## Finish
Full local suite green, `docs/app-api-spec.md`, `db/schema.sql`, CLAUDE.md updated. Then `docs/night-2412-report.md` in Russian, at most one page: what is done (commits), what was found, what was not done and why, questions with the choice you made, which paid eval cases must run before a deploy and their estimated price, what the owner does next step by step. Commit and push the branch. Stop there.
