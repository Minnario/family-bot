"""
Режим работы бота: старый разбор фраз или агент.

Отдельный модуль без зависимостей от базы и Telegram, чтобы режим
можно было проверить тестом без Postgres и без сети.
"""

import logging
import os

log = logging.getLogger("agent.config")

LEGACY = "legacy"
AGENT = "agent"
MODES = (LEGACY, AGENT)


def current_mode() -> str:
    """
    Режим из переменной MODE в .env.

    Нет переменной или в ней опечатка — старый бот. Ошибка в настройке
    не должна молча переключить семью на недоделанного агента:
    безопасная сторона здесь одна.
    """
    raw = (os.environ.get("MODE") or LEGACY).strip().lower()
    if raw not in MODES:
        log.warning("MODE=%r не распознан, работаю как %s", raw, LEGACY)
        return LEGACY
    return raw
