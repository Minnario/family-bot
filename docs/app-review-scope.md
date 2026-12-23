# Review scope: app API and mobile app (first full review, before deploy)

Two repos: this one (`git log 952ed06^..HEAD`) and `../ostin-app` (all of it, read only).
Follow `.claude/agents/code-reviewer.md`. This file adds what that prompt does not know yet.
The API is open to the internet at api.ostinai.com. Assume a stranger with a valid Firebase account and a curious family member without rights.
Also allowed: `git -C ../ostin-app log/show/diff/status`, `npm --prefix ../ostin-app audit --omit=dev`, `npm --prefix ../ostin-app run typecheck`, `... run lint`.

## Server (`app/api/`, `app/permissions.py`, `deploy/`, migrations 015 and later)
1. Sign-in: signature, audience, issuer, expiry, `email_verified`. An account linked to the wrong member; change of email; a member removed or losing `can_use_app` while signed in.
2. Every endpoint, one by one, as a table: sign-in required, own family only, right checked on the server, input validated. Try ids of another family in every path and body field.
3. Can a member raise their own rights, change the owner, or see emails they must not see?
4. Chat: rights inside agent tools for app users; prompt injection through task titles and messages of other members; confirming another family's action; repeated `client_id`; two messages at the same moment.
5. Abuse and cost: no limit on requests or on paid AI messages, very long texts, many parallel chats. What could a bad day cost?
6. Errors that show internals (stack trace, SQL). Personal data or tokens in logs.
7. Server set-up in `deploy/`: headers, body size, timeouts, what listens outside.
8. Races: double tick, tick and undo, bot and app changing the same task.

## App (`../ostin-app`)
1. Secrets in the code, git history or bundle. Firebase web config is public by design, not a finding.
2. Where the session is stored, what stays on the phone after Log out (settings, cached tasks, chat).
3. Stale data after another account signs in on the same phone.
4. Errors swallowed without a message; a tick shown as saved that was not saved.
5. Time zones, midnight, the summer time switch, week start on any day.
6. Known vulnerable packages.
7. Accessibility basics: labels, touch size, contrast in all 6 themes.

## Report
One report for both repos, in the format of the reviewer prompt, but in Russian and short. Give every finding a number, so the owner can say "fix 1, 2, 5". Do not change any code.
