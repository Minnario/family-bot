# Cheaper checks on the real model (owner, 24.12)

The API balance ran out twice in two days. Every full `agent_eval --runs 3` ran at least twice per change (locally, then the same code on the server), and one odd answer out of ~120 conversations sent the whole thing round again. This file replaces the old rule "full eval, 100%, 0 unstable" in CLAUDE.md and in the deploy-agent skill.

No paid runs are needed to build this: test it with a fake model.

## 1. Show the real cost
`agent_eval` and `app/agent/cost.py` count only `input` and `output`. `input_tokens` does not include cached tokens, so cache writes and reads are missing and the shown sum is too LOW (the comment there says the opposite: correct it). Sonnet 5.5 per million tokens: input $2, cache write $2.50, cache read $0.10, output $10. Count all four, in the log of each turn too. Print the cost after each case and in total.

## 2. One full run per version, not two
A successful run writes a pass file (not in git): hash of everything the agent's answers depend on (app/agent/*, the prompt, tool texts, the parts of app/ they import, the cases), model, effort, result, date, cost. `/deploy-agent` checks the same hash on the Mac before it starts:
- a pass for this hash exists → no eval on the server;
- the agent part did not change since the last deploy → no eval at all;
- otherwise → run what section 3 asks, locally, once.
Free tests (`run_all`) stay as they are, always.

## 3. Only what the change touches
- Cases get tags (shifts, tasks, series, photo, chat, digest, language, urgent…). `--tags shifts,chat` and `--only 33,34`.
- A small change in code (one tool, one regular expression): its tags, 3 runs.
- A change of the system prompt, tool descriptions, the loop or the model: all cases, 1 run, plus 3 runs for the cases that write to the database and belong to the touched tags.
- All cases with 3 runs: before a big release or a model change, and after every 5 deploys that changed the agent (the pass file counts them). Say so and give the estimate before starting.
- Quality comes first (owner, 24.12): paid runs are fine, waste is not. When in doubt which tags a change touches, take more tags, not fewer.

## 4. A failure does not restart everything
- `--fail-fast`, on by default: a case that fails in ALL its runs stops the run, the rest is not paid for.
- A case that fails in some runs: run that case alone 5 more times. 5 of 5 → accepted, noted in the report. Any failure → it is a real problem, stop.
- After a fix: only the failed cases and their tags, not everything.
- Wrong data in the database is never accepted this way: such a failure always stops.
- If the same case fails because of its wording check while the data is right, look at the check first.

## 5. A budget
- `--budget 0.50` (default, dollars, real cost with cache): stop when it is reached and say what was not checked. A bigger budget only when the owner agrees.
- Before a paid run print the estimate. More than $1 in one task: ask the owner first.
- "credit balance is too low" stops at once, no retries.

## 6. Own key for the tests: later
The owner decided (24.12): a separate key with its own limit comes when the app is in the App Store. For now only prepare it: `agent_eval` uses `ANTHROPIC_TEST_API_KEY` from .env if it is there, otherwise `ANTHROPIC_API_KEY` as today, and prints which of the two names it uses, never the key. Do not ask the owner for the key now. The budget in section 5 is what protects the balance until then.

## 7. The rewrite of replies (commit 40924f8) must not bend the truth
The rewrite list also contains honest phrases: «не удалял», «поправлю», apologies. If a person asks "ты удалил смену?" and the right answer is "нет, не удалял", a request to rewrite it can push the model into a false "yes". Split the list:
- words about the system (инструмент, вызов, tool, call…): rewrite as now;
- denials («не удалял», «не добавлял»…): rewrite only if the system records of the recent history show that exactly this was done; otherwise the reply is true and stays;
- «поправлю» in its usual meaning («Понял, поправлю субботу») never triggers; an apology only when no request and no complaint of the person precedes it.
Free tests with the fake model for each case, including a true "не удалял". The two old tests changed in 40924f8 get their former phrases back.

## Finish
Update CLAUDE.md and the deploy-agent skill. run_all, commit, push. No eval. The deploy of 40924f8 is done (cases 33–39 passed 3 of 3; the last full 40/40 was on e1d1de7). After this task say which tags section 7 needs and what they will cost; the owner starts that run.
