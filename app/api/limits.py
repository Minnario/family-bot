"""
Limits of the app chat with Ostin, in one place (owner, 23.12, review
finding 3): without them one member, or someone with a stolen password,
could run the model in a loop and spend without limit.

Counted in the database (app_chat_messages), so a restart resets
nothing. Over a limit: 429 rate_limited with retry_after in seconds, and
the message is not saved. A resend of a failed message with the same
client_id is not a new message and is not counted again.

The paid-plan limit (10 messages a day after the trial) comes with the
payments stage.
"""

# Per member.
MEMBER_PER_HOUR = 20
MEMBER_PER_DAY = 100
MEMBER_RUNNING = 1          # turns running at the same time

# Per family.
FAMILY_PER_DAY = 200

# A message with photos or files counts as this many messages: it costs
# the model several times more (docs/app-chat-files.md, point 3).
FILE_MESSAGE_WEIGHT = 3

# Chat turns run in their own thread pool, so /today and /me never wait
# for the model (finding 2).
CHAT_THREADS = 8
