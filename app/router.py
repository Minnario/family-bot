"""
Куда отправить сообщение: в старый разбор или в агента.

bot.py зовёт только route_message() и не знает, какой режим включён.
Переключение — строкой MODE в .env и перезапуском сервиса, откат так же.

Here the family is resolved once, from the chat, and passed down
explicitly. Nothing below guesses a family.
"""

import logging
from typing import Optional

import db
from agent.config import AGENT, current_mode
from handle import Reply, handle_message, try_command

log = logging.getLogger("router")


def resolve_family(chat_id: int, user_id: Optional[int]) -> Optional[int]:
    """
    Family of this chat, or None (refuse).

    1. A chat linked in family_chats belongs to that family.
    2. A private chat with the bot (in Telegram its id equals the user's
       id) belongs to the family of the member linked to that user: only
       this person reads it.
    3. Anything else has no family. There is no default family: before
       the fix an unknown chat saw and changed family 1's data.
    """
    fid = db.family_by_chat(chat_id)
    if fid is not None:
        return fid
    if user_id is not None and chat_id == user_id:
        fid = db.family_by_user(user_id)
        if fid is not None:
            return fid
    log.warning("chat %s (user %s) is not linked to a family — refused", chat_id, user_id)
    return None


def route_message(text: str, chat_id: int,
                  message_id: Optional[int] = None,
                  user_id: Optional[int] = None) -> Reply:
    """
    user_id — Telegram-пользователь, который написал. Старому разбору
    он не нужен; агенту по нему видно, кто из семьи говорит.
    """
    family_id = resolve_family(chat_id, user_id)
    if current_mode() != AGENT:
        return handle_message(text, chat_id, message_id, family_id)

    # Команды чтения («сводка», «правила») работают и в режиме агента:
    # они не зависят от модели, и сводки должны приходить, даже когда
    # агент недоделан или модель недоступна.
    command = try_command(text, family_id)
    if command:
        return command

    from agent.loop import handle_agent_message
    # One turn per family, as in the app chat (review 24.12, finding 3).
    with db.family_turn(family_id):
        return handle_agent_message(text, chat_id, message_id, user_id)


def route_media(caption: str, chat_id: int, message_id: Optional[int],
                user_id: Optional[int], attachments: list) -> Optional[Reply]:
    """
    Фото/PDF с подписью. Только агент: старый разбор картинок не понимает,
    поэтому в старом режиме — None, и бот, как раньше, молчит.
    """
    if current_mode() != AGENT:
        return None
    from agent.loop import handle_agent_message
    with db.family_turn(resolve_family(chat_id, user_id)):
        return handle_agent_message(caption, chat_id, message_id, user_id,
                                    attachments=attachments)
