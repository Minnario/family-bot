# Fixes from docs/review-app-1.md: server (owner's decisions, 23.12)

Numbers are the numbers of the review. Read the finding there, check it in the code first: if it is wrong, say so instead of fixing.

## Now, before the deploy
- **1** Caddy: `request_body { max_size 64KB }`. Also basic headers from 12 (HSTS, nosniff). Check the config with `caddy validate`.
- **2** One chat turn per family at a time (wait, do not fail). Chat turns run in their own small thread pool, so `/today` and `/me` never wait for the model.
- **3** Limits per member: 20 chat messages an hour, 100 a day, one running turn; per family 200 a day. Over the limit: 429 `rate_limited` with `retry_after` in seconds, the message is not saved. Numbers in one config place. Count in the database, so a restart does not reset them.
- **4** Names: compare with casefold, against names and aliases of the other members, 409 `name_taken`. Allowed: letters, digits, space, hyphen, apostrophe, dot. The owner's own old name in aliases must stay usable by the same person. The same rule in `PATCH /me` and `PATCH /family/members/{id}`.
- **5** A failed turn keeps what it already did: on retry the model sees it as done. `RUNNING_STALE_S` above the worst turn.
- **7** NUDGE_CLAIM: not on questions, not when the turn returned `ask` or `options`.
- **8** Family task given to a person: keep `urgent`. The transfer itself is right, but the reply must say it ("семейное дело теперь на Вове").
- **9** Any error in `_run` sets `failed`.
- **10** Race on sign-in: as the review proposes.
- **11** `/calendar`: `to` at most two years ahead, else 400.
- **12** 422 answers in the `{"error"}` format. systemd: NoNewPrivileges, PrivateTmp, ProtectSystem as far as the service still works.
- **15** Log the cost of failed turns.
- `docs/app-api-spec.md`: week_start, the limits, name rules.

## Later, not now
- **6** (one member's chat text influencing another member's turn): before other families get the app.
- **13**, **14**: known and accepted.

## Tests
One test per fixed point, races included (two parallel turns, two parallel equal requests). Then run_all.py and agent_eval --runs 3: 100%, 0 unstable.

## Server steps that /deploy-agent does not do
Caddyfile and the systemd unit live outside the repo on the server. Extend `/deploy-agent`: if they changed, keep a dated copy of the old file, install, `caddy validate`, reload; on an error put the old one back. After the restart check /health and that a body of 100 KB gets 413.
Also **22**, read only: `sudo ss -tlnp` and firewalld, show what listens on outside addresses.
