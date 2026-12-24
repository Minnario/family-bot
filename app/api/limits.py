"""
Limits of the app chat with Ostin, in one place (owner, 23.12, review
finding 3): without them one member, or someone with a stolen password,
could run the model in a loop and spend without limit.

Counted in the database (app_chat_messages), so a restart resets
nothing. Over a limit: 429 rate_limited with retry_after in seconds, and
the message is not saved. A resend of a failed message with the same
client_id is the same message, but it runs the model again: it counts
its weight once more (review 24.12, finding 7), within the window of
the first send.

The paid-plan limit (10 messages a day after the trial) comes with the
payments stage.

All new families together (docs/app-signup.md, A9): every family that
signs up costs AI money, so their turns share one daily limit, on top of
the limits above. A new family is one with a trial (trial_ends_at set);
the owner's family has none and is not counted (owner, 24.12).
"""

import os

# Per member.
MEMBER_PER_HOUR = 20
MEMBER_PER_DAY = 100
MEMBER_RUNNING = 1          # turns running at the same time

# Per family.
FAMILY_PER_DAY = 200

# All new families together, per day (env APP_AI_NEW_FAMILIES_PER_DAY).
NEW_FAMILIES_PER_DAY_DEFAULT = 200

# One new family (on trial) per day (env APP_AI_TRIAL_FAMILY_PER_DAY):
# without it one family could take the whole shared limit above and leave
# every other new family without AI for the day (review 24.12, finding 14).
# 40 is a guess until the prices are set: a busy family writes 10–20.
TRIAL_FAMILY_PER_DAY_DEFAULT = 40


def new_families_per_day() -> int:
    """Read at each message: a changed .env needs only a restart, a bad value the default."""
    try:
        return max(0, int(os.environ.get("APP_AI_NEW_FAMILIES_PER_DAY", NEW_FAMILIES_PER_DAY_DEFAULT)))
    except ValueError:
        return NEW_FAMILIES_PER_DAY_DEFAULT

def trial_family_per_day() -> int:
    try:
        return max(0, int(os.environ.get("APP_AI_TRIAL_FAMILY_PER_DAY",
                                          TRIAL_FAMILY_PER_DAY_DEFAULT)))
    except ValueError:
        return TRIAL_FAMILY_PER_DAY_DEFAULT

# A message with photos or files counts as this many messages: it costs
# the model several times more (docs/app-chat-files.md, point 3).
FILE_MESSAGE_WEIGHT = 3

# Chat turns run in their own thread pool, so /today and /me never wait
# for the model (finding 2).
CHAT_THREADS = 8
