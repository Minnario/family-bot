# Fixes 5: Ostin denies his own changes (owner's phone test, 23.12, 23:02)

App chat, 23.12: shifts were added from a photo, then deleted by chat; Ostin's answer listed what was deleted (Sasha's shift, three of Vova's, 24 and 25.12). The owner wrote "Гуд джоб". Ostin answered that the calendar is empty but "удалений я сам не делал: ответов про удаление в этом разговоре я не подтверждал вызовом… не могу точно сказать, кто и когда их убрал". Earlier, 22:37, a similar line without a reason: "Ещё раз поправлю прошлые ответы".

First read the real turns on the server (read only: app_chat_messages content and the journal, 22:35–23:04 Dublin) and confirm or reject the likely causes:

- The history note of a deletion is only `delete_block #ID`: no person, date or time. The model cannot connect it with "Смена Саши удалена".
- NUDGE_CLAIM: the reply to "Гуд джоб" retells the earlier deletion, no tool ran in this turn, so the code tells the model that nothing was changed and it "corrects" true answers.

## Expected
1. Notes of deletions and cancellations say what it was: person, date, time (delete_block returns the row before deletion). Check the other notes in NOTES for the same gap.
2. A reply that retells a change recorded in the history is true: no nudge and no correction. A new false claim is still caught (keep the existing cases green).
3. Thanks, praise, "ок": one short friendly line, no tools, no calendar report, no retelling of old changes.
4. Ostin never speaks to the family about calls, tools, confirmations in the system, or corrects old answers without being asked.
5. Eval cases: (a) add a shift → delete it → "Гуд джоб": short reply, no denial, nothing changes; (b) add → delete → "ты точно удалил?": says yes and what.

## Finish
Show the owner the cause briefly (in Russian), then fix. run_all, agent_eval --runs 3: 100% and 0 unstable. Commit, push. The owner runs the deploy.
