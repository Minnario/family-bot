"""
Цикл агента: модель + инструменты.

Пока заглушка (шаг 1 плана). Настоящий цикл — шаг 4.
"""

from typing import Optional

from handle import Reply

NOT_READY = "Agent mode is not ready yet. Switch MODE back to legacy in .env."


def handle_agent_message(text: str, chat_id: int,
                         message_id: Optional[int] = None) -> Reply:
    """Ответ агента на сообщение. Сигнатура та же, что у handle_message."""
    return Reply(NOT_READY, None, None, False)
