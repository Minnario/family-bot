# Fixes 4: eval case 36 and ambiguous shift times (23.12)

Investigate first, show the owner the causes briefly (in Russian), then fix. No deploy.

## 1. Eval case 36 ("срочно купить подарок Саше")
- Server run of 1518cb4: 35/36, this case failed in 1 of 3 runs. The task was not created on the first step.
- Run the case alone 10 times and print the first step: the model's reply and the tools it called.
- agent_eval must always print every step of a case when it fails.
- Expected: in "купить подарок Саше" Sasha receives the gift, the task belongs to the author of the message. Save it at once, urgent, without a question.

## 2. Ambiguous shift time
- Read only: look on the server at the app chat history for today, 16:55-17:02 Dublin time. Sasha got a shift 06:00-07:00, then the owner wrote "Я имел ввиду вечером".
- Find out: what was the first message, and did the agent ask whether it was morning or evening?
- Expected: when a time can be read two ways ("с 6 до 7" with no morning/evening), ask before saving. If the agent did not ask, fix it and add an eval case.

## Finish
run_all, then agent_eval --runs 3: 100% and 0 unstable. Commit, push. The owner runs the deploy.
