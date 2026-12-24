"""
Letters from Ostin (docs/app-signup.md, part B, point 6).

One provider behind one function: send(). Resend is planned; its key in
.env (RESEND_API_KEY). Without a key nothing is sent: configured() is
False and the API answers 503 mail_off before it creates anything.

Texts in the inviter's app language, English if there is no text in it.
No tracking of opens or clicks: plain text and plain HTML without
pictures or redirected links. Turn tracking off in Resend's domain
settings as well.

The token is in the link only; it is never logged (log lines here name
the member id, not the address or the link).

Tests replace _post with a fake. Python 3.9: no "X | Y" annotations.
"""

import html
import logging
import os
from typing import Any, Dict, Optional

log = logging.getLogger("mailer")

RESEND_URL = "https://api.resend.com/emails"
TIMEOUT_S = 10
DEFAULT_FROM = "Ostin <hello@ostinai.com>"
# The join page (point 7, later): the token after '#', so it never
# reaches a server log.
DEFAULT_JOIN_URL = "https://join.ostinai.com/"


class MailError(Exception):
    """The provider did not take the letter."""


def configured() -> bool:
    return bool((os.environ.get("RESEND_API_KEY") or "").strip())


def join_link(token: str) -> str:
    base = (os.environ.get("APP_JOIN_URL") or DEFAULT_JOIN_URL).strip()
    return base.rstrip("#") + "#" + token


TEXTS: Dict[str, Dict[str, str]] = {
    "en": {
        "subject": "{inviter} invites you to {family} in Ostin",
        "body": "Hello, {member}!\n\n{inviter} invites you to the family \u201c{family}\u201d in Ostin, "
                "the family planner.\n\nOpen the invitation:\n{link}\n\nThe link works for 7 days "
                "and only once. If you did not expect this letter, just ignore it.",
        "button": "Open the invitation",
    },
    "ru": {
        "subject": "{inviter} приглашает вас в семью {family} в Ostin",
        "body": "Здравствуйте, {member}!\n\n{inviter} приглашает вас в семью «{family}» в Ostin, "
                "семейный планировщик.\n\nОткройте приглашение:\n{link}\n\nСсылка работает 7 дней "
                "и один раз. Если вы не ждали этого письма, просто не отвечайте на него.",
        "button": "Открыть приглашение",
    },
    "uk": {
        "subject": "{inviter} запрошує вас до родини {family} в Ostin",
        "body": "Вітаємо, {member}!\n\n{inviter} запрошує вас до родини «{family}» в Ostin, "
                "сімейний планувальник.\n\nВідкрийте запрошення:\n{link}\n\nПосилання діє 7 днів "
                "і один раз. Якщо ви не чекали цього листа, просто не відповідайте на нього.",
        "button": "Відкрити запрошення",
    },
}


def invitation_letter(language: Optional[str], inviter: str, family: str, member: str,
                      link: str) -> Dict[str, str]:
    """Subject, text and HTML of an invitation, in the language or English."""
    t = TEXTS.get(language or "en") or TEXTS["en"]
    v = {"inviter": inviter, "family": family, "member": member, "link": link}
    text = t["body"].format(**v)
    esc = {k: html.escape(x) for k, x in v.items()}
    paras = t["body"].format(**{**esc, "link": "\0"}).split("\n\n")
    parts = []
    for p in paras:
        if "\0" in p:
            p = p.replace("\0", f'<a href="{esc["link"]}">{html.escape(t["button"])}</a>')
        parts.append("<p>" + p.replace("\n", "<br>") + "</p>")
    return {"subject": t["subject"].format(**v), "text": text, "html": "\n".join(parts)}


def _post(payload: Dict[str, Any]) -> None:
    """One letter to Resend. Replaced in tests: needs the network."""
    import requests
    r = requests.post(RESEND_URL, json=payload, timeout=TIMEOUT_S,
                      headers={"Authorization": "Bearer " + os.environ["RESEND_API_KEY"].strip()})
    if r.status_code >= 300:
        raise MailError(f"resend answered {r.status_code}")


def send(to: str, letter: Dict[str, str]) -> None:
    """Send one letter. MailError if not configured or the provider refused."""
    if not configured():
        raise MailError("mail is off: no RESEND_API_KEY")
    payload = {"from": (os.environ.get("MAIL_FROM") or DEFAULT_FROM).strip(), "to": [to],
               "subject": letter["subject"], "text": letter["text"], "html": letter["html"]}
    try:
        _post(payload)
    except MailError:
        raise
    except Exception as exc:
        # Network errors: the message may carry the URL, never the letter.
        raise MailError(type(exc).__name__)
