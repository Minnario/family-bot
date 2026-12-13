"""
Куда отправить сообщение: в старый разбор или в агента.

bot.py зовёт только route_message() и не знает, какой режим включён.
Переключение — строкой MODE в .env и перезапуском сервиса, откат так же.
"""

from typing import Optional

from agent.config import AGENT, current_mode
from handle import Reply, handle_message, try_command


def route_message(text: str, chat_id: int,
                  message_id: Optional[int] = None,
                  user_id: Optional[int] = None) -> Reply:
    """
    user_id — Telegram-пользователь, который написал. Старому разбору
    он не нужен; агенту по нему видно, кто из семьи говорит.
    """
    if current_mode() != AGENT:
        return handle_message(text, chat_id, message_id)

    # Команды чтения («сводка», «правила») работают и в режиме агента:
    # они не зависят от модели, и сводки должны приходить, даже когда
    # агент недоделан или модель недоступна.
    command = try_command(text)
    if command:
        return command

    from agent.loop import handle_agent_message
    return handle_agent_message(text, chat_id, message_id, user_id)
