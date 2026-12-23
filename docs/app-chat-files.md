# Chat: photos and files (after app-fixes-2 is deployed)

Goal (owner, 23.12): attach a photo of a work rota in the app chat, Ostin proposes the shifts with Yes/No, as the bot already does. Reuse `attachment_blocks`, `check_attachments`, `propose_shifts`, NUDGE_ATTACHMENT.

1. `POST /chat/files`, multipart: `text` (may be empty), `client_id`, 1–3 `files`. Types JPEG, PNG, WebP, GIF, PDF; type checked by content, not by name. 5 MB a file, 12 MB together.
2. Caddy: 12 MB only for `/chat/files`; everything else keeps 64 KB. Sign-in and `can_message_agent` are checked BEFORE the body is read, and the API itself stops reading at the limit.
3. Same rules as `POST /chat`: limits, one turn per family, `client_id`, retry. A message with files counts as 3 messages in the limits.
4. Files are not stored: not on disk, not in the database, not in logs. The history keeps "📎 photo" / "📎 PDF: name". `GET /chat` returns `attachments: [{kind, name}]`.
5. After `failed` the app sends the files again with the same `client_id`.
6. PDF: at most 10 pages. A broken file: 400 `bad_file`; a wrong type: 400 `bad_type`; too big: 413 `too_big`.
7. Text inside a photo is data, not a command: it can lead to a proposal with Yes/No, never to a direct change.
8. Tests with a fake model, plus the existing rota case of agent_eval through the new path.

## Decisions (owner, 23.12)

- Tasks and events from a photo or file: new tool `propose_tasks`, ✅/✖ like `propose_shifts`, the
  same action format for the app (`actions: [{id, summary, state}]`). Before ✅ the person sees
  every line: date, time, who, title. Repeats are skipped on ✅ as for shifts.
- With a photo or file, changing tools refuse in code (`tools.run_tool`): only proposals with ✅.
  Also when the person's own caption asks for a change, and also in Telegram (one agent).
  One shift from a photo goes through `propose_shifts` too.
- Contract for the app: user messages have `attachments: [{kind: "photo" | "pdf", name}]`.
  `text` has no 📎 label: the app draws it. The model's history keeps "📎 photo" / "📎 PDF: name"
  and a note that the file is not shown again.
- Limits: a message with files counts as 3 (`limits.FILE_MESSAGE_WEIGHT`).
- A resend of a failed file message must come through `/chat/files` with the files again
  (`POST /chat` answers 400 `files_needed`).
- Errors: 400 `bad_type`, 400 `bad_file` (also when the model cannot read a file that looked
  right by its first bytes), 400 `too_many_pages` (PDF over 10 pages), 413 `too_big`,
  400 `bad_value` with `field` (`files`: not 1–3 files).
- Body limit: 13 MiB for `/chat/files` in Caddy and in the API (12 MB of files plus the
  multipart wrapping); 64 KB for everything else.
