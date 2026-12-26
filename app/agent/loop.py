"""
Цикл агента: модель + инструменты.

Как проходит одно сообщение:
  1. Кто пишет: Telegram-пользователь → участник семьи. Незнакомому
     показываем «Кто ты?» с именами, модель не зовём.
  2. Модели уходят: правила (system_prompt.md), описание инструментов,
     сведения о семье на сегодня и последние реплики чата.
  3. Модель вызывает инструменты (до MAX_TOOL_ROUNDS раз), код их
     выполняет и возвращает результат. Всё проверяется в инструментах.
  4. Ответ модели → человеку. Если инструмент попросил подтверждения,
     под ответом появляются кнопки ✅ / ✖ — их обрабатывает код.

Модель и её настройки — в .env: AGENT_MODEL, AGENT_EFFORT.
Проверка из командной строки (нужны база и ключ):
    python3 app/agent/loop.py "Севе теннис в четверг в 4"
"""

import base64
import json
import logging
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent))

import anthropic
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

import db
from agent import store, tools
from handle import Reply

log = logging.getLogger("agent.loop")

# Модель класса Sonnet: агенту нужно рассуждать по шагам, Haiku 4.5
# здесь слабее. ID сверен с документацией Anthropic 13.12.2026.
MODEL = os.environ.get("AGENT_MODEL", "claude-sonnet-5-5")

# Глубина размышлений модели 5.x: low / medium / high. medium — баланс
# цены и точности; поднимать, если агент начнёт ошибаться в планах.
EFFORT = os.environ.get("AGENT_EFFORT", "medium")

# Сколько раз модель может вызвать инструменты на одно сообщение.
# «Найти → отменить → проверить календарь» — три; восемь с запасом,
# и зациклившаяся модель не съест бюджет.
MAX_TOOL_ROUNDS = 8
# Anthropic client limits: seconds per request and retries before giving up.
API_TIMEOUT_S = 90
API_RETRIES = 2

# Реплик истории в запросе. Больше — дороже каждое сообщение,
# меньше — агент теряет нить («а перенеси её на завтра»).
HISTORY_MESSAGES = 10

# Включает размышления модели 5.x, которые тоже считаются в лимит.
# На фото графика модель размышляет долго: 4000 не хватало (eval 15.12).
# Платится только за написанное, поэтому запас ничего не стоит.
MAX_TOKENS = 8000

TELEGRAM_LIMIT = 4000

PROMPT = (Path(__file__).parent / "system_prompt.md").read_text(encoding="utf-8")

# Prices per million tokens, $: input, cache write, cache read, output.
# All four count (docs/eval-savings.md, 1): input_tokens does not include
# the cached part, so input and output alone showed too LITTLE.
PRICES = {
    "claude-sonnet-5-5": (2.0, 2.5, 0.10, 10.0),
    "claude-haiku-5-5": (0.10, 0.125, 0.01, 0.50),
    "claude-opus-5-5": (4.0, 5.0, 0.40, 20.0),
    "claude-haiku-4-5-20251001": (1.0, 1.25, 0.10, 5.0),
}


def usd(model: str, usage: Dict[str, int]) -> float:
    """Real cost of `usage` ({input, cache_write, cache_read, output}), $."""
    pin, pwrite, pread, pout = PRICES.get(model, (0, 0, 0, 0))
    return ((usage.get("input") or 0) * pin + (usage.get("cache_write") or 0) * pwrite
            + (usage.get("cache_read") or 0) * pread + (usage.get("output") or 0) * pout) / 1e6


# ------------------------------------------------------------------
# Тексты, которые пишет код, а не модель
# ------------------------------------------------------------------

def is_ru(text: str) -> bool:
    """Кириллица — отвечаем по-русски. Иначе по-английски (язык приложения)."""
    return bool(re.search(r"[а-яёіїєґ]", text or "", re.IGNORECASE))


TEXTS = {
    "timeout": ("Не получилось ответить: ассистент не ответил вовремя. Повтори, пожалуйста.",
                "That didn't work: the assistant took too long to answer. Please try again."),
    "unavailable": ("Ассистент временно недоступен. Кнопки, сводки и напоминания работают.",
                    "Assistant is temporarily unavailable. Buttons, summaries and reminders still work."),
    "no_family": ("Этот чат не привязан к семье.",
                  "This chat is not linked to a family."),
    "who": ("Кто ты? Выбери себя из списка:",
            "Who are you? Pick yourself from the list:"),
    "nobody_left": ("Свободных участников нет — попроси владельца семьи добавить тебя.",
                    "No free members left — ask the family owner to add you."),
    "not_allowed": ("Владелец семьи не разрешил тебе писать ассистенту.",
                    "The family owner has not allowed you to message the assistant."),
    "unfinished": ("Не успел закончить. Вот что сделано:",
                   "I couldn't finish. Here is what was done:"),
    "nothing_done": ("Ничего не изменено. Попробуй сформулировать иначе.",
                     "Nothing was changed. Please try rephrasing."),
    "yes": ("✅ Да", "✅ Yes"),
    "no": ("✖ Нет", "✖ No"),
}


def t(key: str, ru: bool) -> str:
    return TEXTS[key][0 if ru else 1]


OPTION_RU = {"today": "сегодня", "tomorrow": "завтра"}

# Вложения, которые понимает модель: фото и скриншоты графика, PDF.
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
PDF_TYPE = "application/pdf"

# Предел API для картинки — 5 МБ. Фото из Telegram (сжатые) всегда
# меньше; больше бывает только файл-оригинал или большой PDF.
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024

WEEKDAYS_RU = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
WEEKDAYS_EN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _task_line(t: Dict[str, Any]) -> str:
    when = " ".join(x for x in (t.get("date") or "no date", t.get("time") or "") if x)
    return f"#{t.get('id')} «{t.get('title', '')}» {when}, {t.get('member', 'Family')}"


def _block_note(out: Dict[str, Any]) -> str:
    b = out.get("block") or {}
    when = b.get("date") or "weekdays " + ",".join(str(w) for w in b.get("weekdays") or [])
    return f"block #{b.get('id')} {b.get('member')} {b.get('kind')} {when} {b.get('time')}"


# One short line per changing tool: what is now in the database. Every
# tool outside LOOK_ONLY must be here (tests/test_agent_loop checks it).
# Case 23.12 (app chat): set_block had no note, so the next turn the model
# did not know the 18:00–19:00 shift was saved and added it a second time.
NOTES = {
    "set_block": lambda o: ("already existed " if o.get("existing") else "set_block ")
    + _block_note(o),
    # Deletions and closings say what it was: person, day, time (fixes 5:
    # "delete_block #22" alone made the model deny its own deletion).
    "delete_block": lambda o: "deleted " + _block_note(o),
    "complete_task": lambda o: "completed " + _task_line(o.get("completed") or {}),
    "cancel_tasks": lambda o: "cancelled " + ", ".join(
        _task_line(t) for t in o.get("cancelled") or []),
    "update_series": lambda o: f"update_series #{o.get('series_id')} «{o.get('title', '')}"
    f"» from {o.get('starts') or '-'} until {o.get('ends') or '-'}, "
    f"reminders {o.get('reminders')}",
    "set_goal": lambda o: f"set_goal #{o.get('goal_id')} «{o.get('title', '')}»",
    "stop_goal": lambda o: f"stop_goal «{o.get('stopped', '')}»",
    "remember": lambda o: f"remember #{o.get('id')} about {o.get('about')}: {o.get('fact', '')}",
    "forget": lambda o: f"forget «{o.get('forgot', '')}»",
    "set_reminders": lambda o: f"set_reminders {o.get('who')} {o.get('applies_to')} "
    f"{o.get('minutes_before')}",
    "set_summary_time": lambda o: f"set_summary_time {o.get('summary')} {o.get('time')}",
    "update_member": lambda o: f"update_member {o.get('member')} age {o.get('age')} "
    f"aliases {o.get('aliases')}",
}
# Tools whose result is a proposal (needs ✅) or a task/series: noted below.
NOTED_ELSEWHERE = {"create_task", "create_series", "update_task", "cancel_series",
                   "propose_shifts", "propose_tasks", "set_rule", "plan_week"}


# The record of what the tools did, added by the code to Ostin's reply in
# the history. Says plainly that the system wrote it: models read the old
# "[saved in the database: …]" as their own words and "corrected" them
# (app chat 23.12, 17:01 and 22:37). The prompt explains both forms.
RECORD = "[system record, not written by you — the tools did this: "


def confirm_record(summary: str, yes: bool, ok: bool) -> str:
    """The system record of a ✅ / ✖: what exactly was confirmed or declined."""
    if not summary:
        return ""
    what = ("confirmed and saved" if yes and ok else "declined, nothing saved" if not yes
            else "not done (expired or already answered)")
    return saved_note([f"{what}: {summary}"])


def saved_note(done: List[str]) -> str:
    """The record appended to a reply in the history ('' if nothing was done)."""
    return f"\n\n{RECORD}" + "; ".join(done) + "]" if done else ""


def done_note(tool: str, out: Dict[str, Any]) -> str:
    """Короткая запись о созданном / изменённом для истории."""
    if not out.get("ok"):
        return ""
    if out.get("needs_confirmation"):
        # Not done yet: the person's ✅ does it, and that answer goes to the
        # history too. Said, so the model does not propose it again.
        return f"{tool}: proposed, waiting for the person's ✅: {out.get('summary', '')}"
    task = out.get("task")
    if out.get("series_id") and not isinstance(task, dict) and tool != "update_series":
        # A series is saved too (18.12): without this note the model
        # believed the 08:00 series did not exist and asked again.
        bits = [f"series #{out['series_id']} «{out.get('title', '')}»",
                out.get("time") or "", out.get("member") or ""]
        if out.get("starts"):
            bits.append(f"from {out['starts']}")
        if out.get("ends"):
            bits.append(f"until {out['ends']}")
        if out.get("reminders") is not None:
            bits.append(f"reminders {out['reminders']}")
        return f"{tool} " + ", ".join(b for b in bits if b)
    if isinstance(task, dict):
        when = " ".join(x for x in (task.get("date") or "no date", task.get("time") or "") if x)
        tag = ("family task given to the person" if out.get("transferred")
               else "already existed" if out.get("existing") else tool)
        return f"{tag} {_task_line(task)}"
    note = NOTES.get(tool)
    return note(out) if note else ""


# Инструменты, которые только смотрят: после них текст рядом с календарём не нужен.
LOOK_ONLY = {"get_family", "list_calendar", "show_calendar", "find_tasks",
             "find_free_slots", "free_time"}

SHORT_LINE_MAX = 150


def short_line(text: str) -> str:
    """Текст рядом с календарём: одна короткая строка или ничего."""
    text = (text or "").strip()
    if not text or "\n" in text or len(text) > SHORT_LINE_MAX:
        return ""
    return text


def shifts_text(proposals: List[Dict[str, Any]], ru: bool) -> str:
    """
    Список предложенных смен — его пишет код (agent_eval 13.12: модель
    то писала часы, то нет). Под ним кнопки ✅/✖.
    """
    days = WEEKDAYS_RU if ru else WEEKDAYS_EN
    out = []
    for p in proposals:
        if "tasks" in p:
            # propose_tasks: everything that will be saved — day, time,
            # who, title — before ✅ (owner, 23.12).
            for x in p["tasks"]:
                when = "без даты" if ru else "no date"
                if x["date"]:
                    d = datetime.strptime(x["date"], "%Y-%m-%d")
                    when = f"{days[d.weekday()]} {d.strftime('%d.%m')}"
                time = PART_SHOWN[ru].get(x["time"], x["time"])
                who = x["member"] or ("вся семья" if ru else "family")
                out.append(f"• {when}{'  ' + time if time else ''} · {escape(who)} · "
                           f"{escape(x['title'])}")
            continue
        out.append(f"<b>{escape(p['member'])}</b>:")
        for x in p["shifts"]:
            d = datetime.strptime(x["date"], "%Y-%m-%d")
            out.append(f"• {days[d.weekday()]} {d.strftime('%d.%m')}  {x['start']}–{x['end']}")
    return "\n".join(out)


PART_SHOWN = {True: {"morning": "утром", "afternoon": "днём", "evening": "вечером"},
              False: {}}


# Короткий ответ на вопрос с кнопками. Только целиком: «да, но в субботу
# с 8» — уже не «да», это уходит модели.
YES_WORDS = {"да", "ага", "ок", "окей", "ok", "okay", "yes", "yep", "yeah", "sure", "давай",
             "добавь", "добавляй", "подтверждаю", "верно", "да добавь", "да давай",
             "да подтверждаю", "да добавляй", "да верно", "yes please", "go ahead", "add them",
             "добре", "так", "звісно", "так додай"}
NO_WORDS = {"нет", "не надо", "не", "отмена", "отмени", "no", "nope", "cancel", "ні", "не треба"}


def typed_answer(text: str) -> Optional[bool]:
    """«да» → True, «нет» → False, всё остальное → None."""
    norm = " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())
    if norm in YES_WORDS:
        return True
    if norm in NO_WORDS:
        return False
    return None


TEXTS.update({
    "too_big": ("Файл слишком большой. Пришли его как обычное фото (не файлом) или скриншот.",
                "The file is too big. Send it as a regular photo (not as a file) or a screenshot."),
    "bad_type": ("Этот файл не прочитаю: понимаю фото, скриншоты и PDF.",
                 "I can't read this file: I understand photos, screenshots and PDFs."),
})


def attachment_blocks(attachments: List[Tuple[str, bytes]]) -> List[Dict[str, Any]]:
    """
    Вложения → блоки для модели. Картинка — image, PDF — document.

    Боевой случай 13.12: «фото или файл мне, скорее всего, не прочитать,
    так что лучше текстом» — график смен у Вовы приходит картинкой.
    """
    blocks = []
    for media_type, data in attachments:
        src = {"type": "base64", "media_type": media_type,
               "data": base64.standard_b64encode(data).decode("ascii")}
        kind = "document" if media_type == PDF_TYPE else "image"
        blocks.append({"type": kind, "source": src})
    return blocks


def attached_note(n: int) -> str:
    """
    Пометка о вложении в истории. Саму картинку в следующие запросы не
    шлём (дорого), а с голой пометкой «[attached]» модель на «да»
    решала, что смены из прошлого ответа взяла ниоткуда (agent_eval 13.12).
    """
    return (f"[{n} photo/file attached here. You read it in your reply below; "
            "it is not shown again. Trust what you wrote about it.]")


def check_attachments(attachments: List[Tuple[str, bytes]]) -> Optional[str]:
    """Ключ текста отказа или None, если всё можно отправить модели."""
    for media_type, data in attachments:
        if media_type not in IMAGE_TYPES and media_type != PDF_TYPE:
            return "bad_type"
        if len(data) > MAX_ATTACHMENT_BYTES:
            return "too_big"
    return None


# ------------------------------------------------------------------
# Разметка ответа
# ------------------------------------------------------------------

def to_html(text: str) -> str:
    """
    Ответ модели → безопасный HTML для Telegram.

    Экранируем всё, потом возвращаем только <b> и <i>. Любой другой «<»
    от модели или из названия задачи иначе сломал бы отправку целиком.
    **жирный** из Markdown, если модель всё же его написала, — в <b>.
    """
    s = escape(text.strip(), quote=False)
    for tag in ("b", "i"):
        s = s.replace(f"&lt;{tag}&gt;", f"<{tag}>").replace(f"&lt;/{tag}&gt;", f"</{tag}>")
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    if len(s) > TELEGRAM_LIMIT:
        s = s[:TELEGRAM_LIMIT] + "…"
    # Незакрытый тег после обрезки ломает разметку — тогда без тегов.
    for tag in ("b", "i"):
        if s.count(f"<{tag}>") != s.count(f"</{tag}>"):
            s = s.replace(f"<{tag}>", "").replace(f"</{tag}>", "")
    return s


def confirm_markup(actions: List[Tuple[int, str]], ru: bool) -> Optional[InlineKeyboardMarkup]:
    if not actions:
        return None
    rows = [[InlineKeyboardButton(t("yes", ru), callback_data=f"act:{aid}:y"),
             InlineKeyboardButton(t("no", ru), callback_data=f"act:{aid}:n")]
            for aid, _ in actions]
    return InlineKeyboardMarkup(rows)


# ------------------------------------------------------------------
# Запрос к модели
# ------------------------------------------------------------------

def _model_params(model: str) -> Dict[str, Any]:
    """
    Настройки, которые понимает только линейка 5.x.

    У Sonnet 5.5 размышления включены по умолчанию; between_tools —
    самый лёгкий режим: без долгого раздумья перед ответом, короткие
    заметки между вызовами инструментов. temperature не передаём:
    модели 5.x отвечают на неё ошибкой 400. Старым моделям (Haiku 4.5)
    эти поля не нужны — для них пусто.

    Через extra_body, а не именованными аргументами: на сервере может
    стоять SDK старше этих полей, а в теле запроса они дойдут всегда.
    """
    major = re.match(r"claude-[a-z]+-(\d+)", model)
    if major and int(major.group(1)) >= 5:
        return {"extra_body": {"thinking": {"type": "between_tools"},
                               "output_config": {"effort": EFFORT}}}
    return {}


def _family_brief(ctx: tools.Ctx) -> str:
    """Сведения о семье на сегодня: экономит модели вызов get_family."""
    info = tools.get_family(ctx)
    info.pop("ok", None)
    return "Family right now (from the database):\n" + json.dumps(
        info, ensure_ascii=False, default=str)


def reply_language(user_content: Any) -> Optional[str]:
    """
    Язык ответа — определяет код. Боевой случай 14.12 (agent_eval №12):
    на «Nct 10.12 в 11» модель повторила по-английски вопрос инструмента
    («10.12 has already passed»). Явная строка в system это исправляет.
    """
    if isinstance(user_content, list):
        texts = [b.get("text", "") for b in user_content
                 if isinstance(b, dict) and b.get("type") == "text"]
        user_content = texts[-1] if texts else ""
    said = str(user_content).split("] ", 1)[-1]
    said = said.split(" [", 1)[0] if said.startswith("(no text)") else said
    if said.startswith("(no text)") or not re.search(r"[^\W\d_]", said):
        return None
    if re.search(r"[іїєґ]", said, re.IGNORECASE):
        return "Ukrainian"
    if re.search(r"[ыэъё]", said, re.IGNORECASE):
        return "Russian"
    if is_ru(said):
        # Ни одной буквы, которая есть только в одном из языков
        # («Додай басейн у суботу»): не угадываем.
        return "the same Cyrillic language as the person (Russian or Ukrainian)"
    return None


# The prompt says what to do with this note (one-line introduction).
FIRST_MESSAGE_NOTE = "This is the first message from this person to you."
# The introduction line, to keep it when the code trims the reply.
INTRO_NAME = re.compile(r"Ostin|Остин|Остін", re.IGNORECASE)

# The same lines as in the prompt. agent_eval 23.12, №29: once in three
# runs the model skipped the introduction on a first message; the code
# makes sure of it (a mechanical rule, not the model's choice).
INTRO_LINES = {"Ukrainian": "Привіт! Я Остін, ваш сімейний AI-помічник.",
               "Russian": "Привет! Я Остин, ваш семейный AI-помощник.",
               "English": "Hi! I'm Ostin, your family AI assistant."}


def with_intro(text: str, user_content: Any) -> str:
    """The first reply to a person starts with the introduction line."""
    if INTRO_NAME.search(text.partition("\n")[0]):
        return text
    lang = reply_language(user_content) or ""
    if lang not in INTRO_LINES:
        lang = "Russian" if is_ru(text) else "English"
    return f"{INTRO_LINES[lang]}\n{text}" if text else INTRO_LINES[lang]


def _system(ctx: tools.Ctx, lang: Optional[str] = None,
            first: bool = False) -> List[Dict[str, Any]]:
    # Неизменная часть помечена для кеша: правила и инструменты (~3 тыс.
    # токенов) читаются из кеша в 10 раз дешевле. Семья, дата и язык
    # меняются, поэтому идут после метки.
    brief = _family_brief(ctx)
    if lang:
        brief += (f"\n\nReply language: {lang}. Write your whole reply in it, "
                  "including anything a tool said in English.")
    if first:
        # Who is new is a fact of the database, not something the model
        # should guess from the history (owner, 20.12).
        brief += f"\n\n{FIRST_MESSAGE_NOTE}"
    return [{"type": "text", "text": PROMPT, "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": brief}]


def _mark_last(messages: List[Dict[str, Any]]) -> None:
    """
    Метка кеша на последнем блоке переписки.

    Внутри одного сообщения модель зовётся до восьми раз, и каждый раз
    с той же историей плюс новые результаты. С меткой повтор читается
    из кеша. Старые метки снимаем: их не больше четырёх на запрос.
    """
    for m in messages:
        if isinstance(m["content"], list):
            for b in m["content"]:
                if isinstance(b, dict):
                    b.pop("cache_control", None)
    last = messages[-1]
    if isinstance(last["content"], str):
        last["content"] = [{"type": "text", "text": last["content"]}]
    block = last["content"][-1]
    if isinstance(block, dict):
        block["cache_control"] = {"type": "ephemeral"}


def _history(chat_id: int) -> List[Dict[str, Any]]:
    """Последние реплики, строго через одну и начиная с человека."""
    return history_pairs(store.history(chat_id, HISTORY_MESSAGES))


def history_pairs(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Rows {role, content}, old to new -> model messages. Shared with the app chat."""
    out: List[Dict[str, Any]] = []
    for row in rows:
        text = row["content"]
        if out and out[-1]["role"] == row["role"]:
            out[-1]["content"] += "\n\n" + text
        else:
            out.append({"role": row["role"], "content": text})
    while out and out[0]["role"] != "user":
        out.pop(0)
    if out and out[-1]["role"] == "user":
        out.pop()          # ответ на неё не сохранился — без пары она путает модель
    return out


def stamp(name: str, when: datetime, text: str) -> str:
    return f"[{name}, {when.strftime('%a %d.%m %H:%M')}] {text}"


@dataclass
class AgentResult:
    text: str
    actions: List[Tuple[int, str]] = field(default_factory=list)
    options: List[str] = field(default_factory=list)
    calls: List[Dict[str, Any]] = field(default_factory=list)
    usage: Dict[str, int] = field(default_factory=lambda: {
        "input": 0, "output": 0, "cache_read": 0, "cache_write": 0})
    rounds: int = 0
    stop: str = ""
    # Предложенные смены: [{"member": имя, "shifts": [...]}] — их список
    # под ответом выводит код, а не модель.
    proposals: List[Dict[str, Any]] = field(default_factory=list)
    # Календари, которые попросили показать: рисует код под ответом.
    calendars: List[Dict[str, Any]] = field(default_factory=list)
    # Что реально записано в базу — в историю, чтобы в следующем ходе
    # модель видела, что дело уже есть (15.12: модель решила, что прошлые
    # дела «не создались», и создала их ещё дважды).
    done: List[str] = field(default_factory=list)


NUDGE_ATTACHMENT = (
    "(system) You have not called any tool, so nothing happened and the person sees only "
    "your text. If the attachment has shifts or dates to add, call propose_shifts or "
    "propose_tasks now. Otherwise write your final answer to the person.")
NUDGE_BUTTON = (
    "(system) You told the person to press ✅, but no confirmation exists: no tool asked "
    "for one. Call the tool now (propose_shifts, cancel_series…), or correct your answer.")


NUDGE_CLAIM = (
    "(system) Your answer says something was added, moved, changed or deleted, but no tool "
    "has changed anything yet in reply to this message. What earlier turns saved (see the "
    "system records in square brackets) is saved: never create it again. If this message asks "
    "for a new change, call the tool now. If your answer retells changes those records show, "
    "it is right: keep it as it is, and do not write \"in this answer\" or deny them. "
    "Otherwise correct your answer: say only what is already there, and change nothing.")

NUDGE_SYSTEM_TALK = (
    "(system) Rewrite your answer, short: no words about tools, calls or system records, "
    "and no apologies or admitted mistakes for what did not happen. Say plainly what is in "
    "the calendar and what was done.")

# What the rewrite looks for (commit 40924f8, split in docs/eval-savings.md, 7).
# Case agent_eval 24.12, №34: to «А зачем ты добавлял 6-7» the reply ended
# with «Ошибка в моём ответе: «Добавил смену» я написал до того, как
# инструмент подтвердил результат» — a mistake that never happened.
# One list for everything also caught honest replies: to «ты удалил
# смену?» the true answer «нет, не удалял» was sent back and the push to
# rewrite could bend it into a false "yes". So three groups:
#
# words about the machinery: always rewritten;
SYSTEM_WORDS = re.compile(
    r"вызов|инструмент|\btool|запис\w* систем|\brecord", re.IGNORECASE)
# denials of own work: only when the system records show exactly that was
# done (DENIED_KIND); otherwise the denial is true and stays;
DENIAL_WORDS = re.compile(
    r"не (?:делал|удалял|удалил|добавлял|добавил|подтвержд)\w*", re.IGNORECASE)
# apologies: only when the person neither asked for something nor
# complained (then there is nothing to apologize for). «Поправлю» is not
# here: «Понял, поправлю субботу» is an ordinary answer.
APOLOGY = re.compile(r"прошу прощения|извин", re.IGNORECASE)
# All three, for the eval's wording checks (tests/agent_eval.py).
SYSTEM_TALK = re.compile("|".join(x.pattern for x in (SYSTEM_WORDS, DENIAL_WORDS, APOLOGY)),
                         re.IGNORECASE)

# Which records make a denial false: the denied verb -> record kinds.
# Records: done_note / confirm_record ("deleted block…", "cancelled «…»",
# "set_block …", "create_task …", "confirmed and saved: …").
_DELETED = r"^(deleted|cancelled|forget|stop_goal)\b|^confirmed and saved: .*(отмен|удал|cancel|delet)"
_ADDED = (r"^(set_block|create_task|create_series|set_goal|remember|set_rule|plan_week|"
          r"family task given)\b|^confirmed and saved: ")
DENIED_KIND = [
    (re.compile(r"удал", re.IGNORECASE), re.compile(_DELETED, re.IGNORECASE)),
    (re.compile(r"добав", re.IGNORECASE), re.compile(_ADDED, re.IGNORECASE)),
    (re.compile(r"подтвержд", re.IGNORECASE), re.compile(r"^confirmed and saved", re.IGNORECASE)),
    # «не делал»: any change at all.
    (re.compile(r"делал", re.IGNORECASE),
     re.compile(r"^(?!proposed|already existed|declined|not done)", re.IGNORECASE)),
]
# The person's message is a complaint: an apology may answer it.
COMPLAINT = re.compile(
    r"ошиб|неправильн|не так|не то\b|опять|снова|зачем|почему|чому|навіщо|"
    r"wrong|mistake|again|why\b", re.IGNORECASE)


def records(history: Optional[List[Dict[str, Any]]], done: List[str]) -> List[str]:
    """What the tools did: the system records of the history and of this turn."""
    out = []
    for m in history or []:
        if m["role"] != "assistant" or not isinstance(m["content"], str):
            continue
        for rec in re.findall(re.escape(RECORD) + r"(.*?)\]", m["content"], re.DOTALL):
            out += [x.strip() for x in rec.split("; ")]
    return out + [x.strip() for x in done]


# Times named in a denial: «06:00», «6:00», «6.00», and hours «6–7» / «6-7».
_CLOCK = re.compile(r"\b(\d{1,2})[:.](\d{2})\b")
_HOURS = re.compile(r"\b(\d{1,2})\s*[–-]\s*(\d{1,2})\b(?![:.]\d)")


def _times(sentence: str) -> List[str]:
    out = [f"{int(h):02d}:{m}" for h, m in _CLOCK.findall(sentence) if int(h) < 24]
    out += [f"{int(h):02d}:" for pair in _HOURS.findall(sentence) for h in pair if int(h) < 24]
    return out


def _sentence(text: str, at: int) -> str:
    start = max(text.rfind(ch, 0, at) for ch in ".!?\n") + 1
    ends = [i for i in (text.find(ch, at) for ch in ".!?\n") if i >= 0]
    return text[start:min(ends) if ends else len(text)]


def false_denial(text: str, recs: List[str]) -> bool:
    """
    The reply denies a change the records show. Exactly this change: a
    denial that names a time is false only if a record of that kind has
    the time. agent_eval 24.12, №34: «Смену 06:00–07:00 я не добавлял»
    was true (18:00–19:00 was added), yet a check by the verb alone sent
    it back for a rewrite.
    """
    text = text or ""
    for m in DENIAL_WORDS.finditer(text):
        kind = next((k for verb, k in DENIED_KIND if verb.search(m.group(0))), None)
        if kind is None:
            continue
        done = [r for r in recs if kind.search(r)]
        times = _times(_sentence(text, m.start()))
        if done and (not times or any(t in r for t in times for r in done)):
            return True
    return False


def system_talk(ctx: "tools.Ctx", text: str, said: str,
                recs: Optional[List[str]] = None) -> bool:
    """
    The reply needs a rewrite: words about the machinery that are not the
    person's own and not from a task title («вызов сантехника» is a task);
    a denial the records contradict; an apology nobody asked for.
    """
    said = (said or "").lower()
    text = text or ""
    for m in SYSTEM_WORDS.finditer(text):
        word = m.group(0).lower()
        if word in said or store.title_mentions(ctx.family_id, word.strip()):
            continue
        return True
    if false_denial(text, recs or []):
        return True
    if APOLOGY.search(text) and not APOLOGY.search(said):
        asked = bool(REQUEST_VERB.search(said)) or asks_about_past(said)
        if not asked and not COMPLAINT.search(said):
            return True
    return False


# "Added / moved / deleted…" said as done. Case 23.12 (app chat): the
# reply «Теперь смена Саши добавлена» is only true if a tool did it.
CHANGE_CLAIM = re.compile(
    r"\b(добавил[аи]?|добавлен[аоы]?|записал[аи]?|записан[аоы]?|перенёс|перенес(?:ла|ли)?"
    r"|перенес[её]н[аоы]?|удалил[аи]?|удал[её]н[аоы]?|отменил[аи]?|отмен[её]н[аоы]?"
    r"|изменил[аи]?|измен[её]н[аоы]?|создал[аи]?|создан[аоы]?|поставил[аи]?"
    r"|додав|видалив|переніс"
    r"|added|moved|deleted|removed|updated|created|scheduled|cancell?ed|rescheduled)\b",
    re.IGNORECASE)
# Right before the verb: a negation or "already" — the reply describes, it
# does not claim («не добавил», «nothing was added», «уже добавлена»).
# Also reported speech: «я написал, что добавил», "I said I added" retells
# an earlier answer (agent_eval 23.12, №32), it is not a claim.
CLAIM_NEGATED = re.compile(
    r"\b(не|ни|ничего|нічого|уже|вже|already|not|nothing|never|no|wasn't|weren't|isn't|"
    r"haven't|hasn't|didn't|написал[аи]?|писал[аи]?|сказал[аи]?|ответил[аи]?|назвал[аи]?"
    r"|said|wrote|told|claimed)\b[^.!?\n]{0,25}$", re.IGNORECASE)


def _in_question(text: str, at: int) -> bool:
    """The sentence around position `at` ends with "?" («Чтобы я перенёс встречу?»)."""
    end = re.search(r"[.!?\n]", text[at:])
    return bool(end) and end.group(0) == "?"


def claims_change(text: str) -> bool:
    """The reply says a change was made (not negated, not "already", not asked)."""
    text = text or ""
    return any(not CLAIM_NEGATED.search(text[max(0, m.start() - 40):m.start()])
               and not _in_question(text, m.end())
               for m in CHANGE_CLAIM.finditer(text))


# An explicit request: an imperative or infinitive («добавь», «удалить», "add").
# Whole words: «удалил» (past tense, as in «ты точно удалил?») is not one.
REQUEST_VERB = re.compile(
    r"\b(добавь(те)?|добавить|запиши(те)?|записать|поставь(те)?|поставить|удали(те)?|удалить|"
    r"убери(те)?|убрать|отмени(те)?|отменить|перенеси(те)?|перенести|измени(те)?|изменить|"
    r"поменяй(те)?|поменять|сдвинь(те)?|сдвинуть|закрой(те)?|закрыть|создай(те)?|создать|"
    r"сделай(те)?|напомни(те)?|напомнить|додай(те)?|видали(ть)?|скасуй(те)?|"
    r"add|delete|remove|cancel|move|change|put|set|schedule|create|book|close)\b",
    re.IGNORECASE)

# A question about what was already done: «ты точно удалил?», «уже добавил?»,
# "did you delete it?". Past tense of a changing verb, or did/have you, in a
# message with "?".
PAST_CHANGE = re.compile(
    r"\b(добавил|записал|поставил|удалил|убрал|отменил|перен[её]с|перенесл|изменил|"
    r"поменял|сдвинул|закрыл|создал|сделал|напомнил|додав|видалив|скасував)\w*|"
    r"\b(did|have|has)\s+(you|it|that|this)\b|"
    r"\b(added|deleted|removed|cancel+ed|moved|changed|created|booked|closed)\b",
    re.IGNORECASE)

# Only thanks or praise, nothing else (fixes 5): «Гуд джоб», «спасибо!», "👍".
SMALL_TALK = re.compile(
    r"^\W*((спасибо|спс|благодарю|дякую|thanks?|thank you|thx|ty|гуд джоб|good job|"
    r"great job|nice|молодец|молодчина|отлично|супер|класс|круто|красава|умница|"
    r"perfect|great|awesome|cool|👍|🙏|❤️|🔥|😊)\W*)+$", re.IGNORECASE)


def current_said(user_text: Any) -> str:
    """The person's own words of this message, without the "[Name, time]" stamp."""
    return _recent_user_text(user_text, None)


# A question or a reproach without "?": «А зачем ты добавлял 6-7 если не был
# уверен» (agent_eval 24.12, №34: the nudge fired, the reply turned into
# «я ничего не менял в этом ответе»), «почему два раза», «ты же удалил».
# At the start of the message (after «а», «ну»…), so «почему-то болит» or
# «к врачу, почему не знаю» inside a request do not count.
PAST_WHY = re.compile(
    r"^\W*((а|и|но|ну|так|so|but|and)\s+)?(зачем|почему|отчего|чому|навіщо|why|how come)\b(?!-)",
    re.IGNORECASE)
# «ты же удалил», «вы же добавили»: the person states a change already made.
PAST_SURE = re.compile(r"\b(ты|вы)\s+же\b", re.IGNORECASE)


def asks_about_past(said: str) -> bool:
    """«ты точно удалил?», «зачем ты добавлял»: about a change already made, no new request."""
    said = said or ""
    # "did you delete it?": the verb after did is a plain form, not a request.
    rest = re.sub(r"\bdid\s+(you|it|that|this)\s+(really\s+)?\w+", " ", said,
                  flags=re.IGNORECASE)
    if REQUEST_VERB.search(rest):
        return False
    past = bool(PAST_CHANGE.search(said))
    return ((past and ("?" in said or bool(PAST_SURE.search(said))))
            or bool(PAST_WHY.search(said)))


def skips_claim_check(said: str) -> bool:
    """
    The person asked for no change: thanks, or a question about the past. There
    a reply saying "deleted" retells what the history records, it is true
    (fixes 5). Every other message is checked: requests often have no
    command verb («купить молоко», «Севе бассейн», «нужно к врачу»), and a
    false "added" there must not pass.
    """
    return is_small_talk(said) or asks_about_past(said)


def is_small_talk(said: str) -> bool:
    return bool(SMALL_TALK.match((said or "").strip()))


def _nudge(res: "AgentResult", text: str, has_attachment: bool,
           current: str = "x") -> Optional[str]:
    """
    Модель закончила, ничего не сделав, хотя должна была.

    Боевой случай 15.12 (agent_eval №17): на фото графика модель
    написала себе заметку («Смены Volodymyr S.: Fri 18/12 12–20…») и
    остановилась, не вызвав ни одного инструмента. Раньше было и
    «нажми ✅» без подтверждения. Одно напоминание — и она доделывает.
    """
    if has_attachment and not res.calls:
        return NUDGE_ATTACHMENT
    if "✅" in text and not res.actions:
        return NUDGE_BUTTON
    changed = any(c["ok"] for c in res.calls if c["tool"] not in LOOK_ONLY)
    # Thanks or «ты точно удалил?»: no change was asked (skips_claim_check).
    if skips_claim_check(current):
        return None
    # A tool asked back (ask / options): the model is passing the question
    # on, pushing it to "call the tool now" would act without an answer
    # (review 23.12, finding 7).
    asked = res.options or any(c.get("ask") for c in res.calls)
    if not changed and not asked and claims_change(text):
        return NUDGE_CLAIM
    return None


def _recent_user_text(user_text: Any, history: Optional[List[Dict[str, Any]]]) -> str:
    def text_of(content: Any) -> str:
        if isinstance(content, list):
            return " ".join(b.get("text", "") for b in content
                            if isinstance(b, dict) and b.get("type") == "text")
        return str(content)
    said = [text_of(user_text)]
    for m in reversed(history or []):
        if m["role"] == "user" and len(said) < 3:
            said.append(text_of(m["content"]))
    # Без «[Вова, Tue 15.12 13:05]» — в нём есть время, это не слова человека.
    return " ".join(re.sub(r"^\[[^\]]*\]\s*", "", x) for x in said).lower()


def run_agent(ctx: tools.Ctx, user_text: Any,
              history: Optional[List[Dict[str, Any]]] = None,
              client: Optional[Any] = None, model: str = MODEL,
              first: bool = False) -> AgentResult:
    """
    Один проход: сообщение → вызовы инструментов → ответ.

    user_text — строка или список блоков (картинка/PDF + текст).
    first — the person never wrote to the agent before: the model
    introduces itself (FIRST_MESSAGE_NOTE).

    client — подменяется в тестах поддельной моделью. Ошибки API
    (нет сети, кончился баланс) не ловятся здесь: решает вызывающий.
    """
    # 18.12: a local agent_eval hung 40 minutes on one API call; without a
    # timeout the person would wait forever. 90 s per request, 2 retries.
    client = client or anthropic.Anthropic(timeout=API_TIMEOUT_S, max_retries=API_RETRIES)
    messages = list(history or []) + [{"role": "user", "content": user_text}]
    # Что человек сказал сам: это и две прошлые его реплики. По этому
    # тексту инструменты проверяют «утром/вечером» от модели.
    if ctx.said is None:
        ctx.said = _recent_user_text(user_text, history)
    res = AgentResult(text="")
    system = _system(ctx, reply_language(user_text), first)
    # Один и тот же вызов дважды за ответ (модель иногда так делает,
    # agent_eval 14.12: два одинаковых списка смен с кнопками) не
    # выполняется второй раз — модель получает прежний результат.
    done_calls: Dict[str, Dict[str, Any]] = {}
    # Человеку — только финальный текст. Текст рядом с вызовом
    # инструмента — заметки модели для себя («I'll create it with
    # weekday=3…»); показывать их семье нельзя (agent_eval 13.12).
    # Чтобы финальный ответ был полным, в промпте правило: сначала все
    # вызовы, потом один ответ со всем, что найдено. Промежуточный текст
    # нужен только как запас, если финальный пуст.
    last_said = ""
    nudged = False
    rewritten = False
    has_attachment = isinstance(user_text, list) and any(
        isinstance(b, dict) and b.get("type") in ("image", "document") for b in user_text)
    # Changing tools refuse in a turn with a file (tools.run_tool, point 7).
    ctx.attachment = has_attachment
    current = current_said(user_text)
    # Only thanks: every tool refuses, one short line (fixes 5).
    ctx.small_talk = not has_attachment and is_small_talk(current)

    # An API error mid-turn (timeout, no balance) propagates, but what the
    # turn already did travels with it as exc.partial: the app keeps it,
    # so a resend does not do it twice (review 23.12, finding 5), and its
    # cost is logged (finding 15).
    try:
        for _ in range(MAX_TOOL_ROUNDS + 1):
            _mark_last(messages)
            resp = client.messages.create(
                model=model, max_tokens=MAX_TOKENS, system=system,
                tools=tools.SPECS, messages=messages, **_model_params(model))
            res.rounds += 1
            u = resp.usage
            res.usage["input"] += u.input_tokens or 0
            res.usage["output"] += u.output_tokens or 0
            res.usage["cache_read"] += getattr(u, "cache_read_input_tokens", 0) or 0
            res.usage["cache_write"] += getattr(u, "cache_creation_input_tokens", 0) or 0
            res.stop = resp.stop_reason or ""

            text = "\n".join(b.text for b in resp.content if b.type == "text").strip()
            uses = [b for b in resp.content if b.type == "tool_use"]

            # Есть вызовы — выполняем, по какой бы причине модель ни
            # остановилась (в том числе max_tokens). Иначе вызов без результата
            # в истории — и API отвечает 400 (agent_eval 15.12: «tool_use ids
            # were found without tool_result blocks» после напоминания).
            if not uses:
                nudge = None if nudged else _nudge(res, text, has_attachment, current)
                # Talk about tools or an apology for nothing: one rewrite per
                # turn, separate from the nudges above (SYSTEM_TALK).
                if (not nudge and not rewritten and text
                        and system_talk(ctx, text, current, records(history, res.done))):
                    nudge, rewritten = NUDGE_SYSTEM_TALK, True
                if nudge and res.rounds <= MAX_TOOL_ROUNDS:
                    # Один раз возвращаем модели напоминание — и она доделывает.
                    nudged = nudged or nudge != NUDGE_SYSTEM_TALK
                    messages.append({"role": "assistant", "content": resp.content})
                    messages.append({"role": "user", "content": nudge})
                    continue
                res.text = text or last_said
                if first and res.text:
                    res.text = with_intro(res.text, user_text)
                break
            if text:
                last_said = text
            if res.rounds > MAX_TOOL_ROUNDS:
                break

            # Ответ модели — целиком, вместе с блоками размышлений: модели 5.x
            # требуют вернуть их без изменений, иначе ошибка 400.
            messages.append({"role": "assistant", "content": resp.content})
            results = []
            for b in uses:
                key = b.name + json.dumps(b.input or {}, sort_keys=True, ensure_ascii=False)
                # Review 17.12, item 4: only changes are deduplicated. A look-up
                # repeated after a change (find_tasks after a cancel) runs again,
                # otherwise the model sees the old state.
                if key in done_calls and b.name not in LOOK_ONLY:
                    out = {**done_calls[key], "repeated": "same call already done in this reply"}
                    results.append({"type": "tool_result", "tool_use_id": b.id,
                                    "content": json.dumps(out, ensure_ascii=False, default=str),
                                    "is_error": "error" in out})
                    continue
                out = tools.run_tool(ctx, b.name, dict(b.input or {}))
                done_calls[key] = out
                res.calls.append({"tool": b.name, "input": b.input, "ok": bool(out.get("ok")),
                                  "error": out.get("error"),
                                  # A question back is not an error (agent_eval №24
                                  # printed "ОШИБКА: None" for «08:00 или 20:00?»).
                                  "ask": out.get("options") if out.get("ask") else None})
                if out.get("calendar"):
                    res.calendars.append(out["calendar"])
                note = done_note(b.name, out)
                if note:
                    res.done.append(note)
                if out.get("needs_confirmation"):
                    res.actions.append((out["action_id"], out["summary"]))
                    if out.get("shifts"):
                        res.proposals.append({"member": out["member"], "shifts": out["shifts"]})
                    if out.get("tasks"):
                        res.proposals.append({"tasks": out["tasks"]})
                if out.get("ask") and out.get("options"):
                    res.options = list(out["options"])
                results.append({"type": "tool_result", "tool_use_id": b.id,
                                "content": json.dumps(out, ensure_ascii=False, default=str),
                                "is_error": "error" in out})
            messages.append({"role": "user", "content": results})

    except Exception as exc:
        exc.partial = res  # type: ignore[attr-defined]
        raise
    return res


# ------------------------------------------------------------------
# Вход из бота
# ------------------------------------------------------------------

def who_markup(fid: int) -> Optional[InlineKeyboardMarkup]:
    free = store.unlinked_members(fid)
    if not free:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(m["name"], callback_data=f"iam:{m['id']}")]
                                 for m in free])


def _identify(chat_id: int, user_id: Optional[int], ru: bool,
              as_owner_of: Optional[int] = None
              ) -> Tuple[Optional[Dict[str, Any]], Optional[Reply]]:
    """
    Участник, который пишет, или готовый ответ, если его нет.

    Family isolation: the writer must belong to the family of THIS chat.
    Before, the family was the writer's only, so a member of family 2 in
    family 1's group got family 2's calendar posted into family 1's chat,
    and a message with no user ran as family 1's owner (`or 1`).
    """
    if as_owner_of is not None:
        # Command line only (python3 app/agent/loop.py): the family is named.
        owner = next((m for m in store.members(as_owner_of) if m["is_owner"]), None)
        return (owner, None) if owner else (None, Reply(t("no_family", ru)))
    if user_id is None:
        log.warning("message without a Telegram user in chat %s — refused", chat_id)
        return None, Reply(t("no_family", ru))

    from router import resolve_family
    fid = resolve_family(chat_id, user_id)
    if fid is None:
        return None, Reply(t("no_family", ru))
    member = store.member_by_telegram(user_id)
    if member:
        if member["family_id"] != fid:
            log.warning("member %s of family %s wrote in chat %s of family %s — refused",
                        member["id"], member["family_id"], chat_id, fid)
            return None, Reply(t("other_family", ru))
        return member, None
    kb = who_markup(fid)
    if kb is None:
        return None, Reply(t("nobody_left", ru))
    return None, Reply(t("who", ru), None, kb)


def _lang_ru(text: str, chat_id: int) -> bool:
    """
    Язык фраз, которые пишет код. Фото без подписи языка не имеет —
    тогда по последней реплике человека в этом чате.
    """
    if text.strip():
        return is_ru(text)
    for row in reversed(store.history(chat_id, HISTORY_MESSAGES)):
        said = row["content"].split("] ", 1)[-1]
        if row["role"] == "user" and not said.startswith("(no text)") \
                and not said.startswith("(pressed"):
            return is_ru(said)
    return True


@dataclass
class Turn:
    res: AgentResult
    reply: str            # plain text for the person: no calendar, no shift list
    saved_reply: str      # what goes to the history for the next turns
    options: List[str]    # quick answers ("today" / "tomorrow"), already in the person's language


def agent_turn(ctx: tools.Ctx, member: Dict[str, Any], content: Any,
               history: List[Dict[str, Any]], ru: bool,
               client: Optional[Any] = None) -> Turn:
    """
    One turn of the agent, shared by the Telegram bot and the app chat:
    run the model, then the same text rules for both. Saving the turn,
    logging and drawing (HTML, buttons, calendars) are the caller's.

    Errors of the API (timeout, unavailable) propagate: each caller says
    it its own way.
    """
    # Checked before the turn is saved: the first saved message ends it.
    first = not store.has_spoken(member["id"])
    res = run_agent(ctx, content, history, client=client, first=first)

    reply = res.text
    if not reply:
        done = [c for c in res.calls if c["ok"]]
        reply = (t("unfinished", ru) + "\n" + "\n".join(f"• {c['tool']}" for c in done)
                 if done else t("nothing_done", ru))
        log.warning("пустой ответ модели: stop=%s rounds=%s", res.stop, res.rounds)

    options = [OPTION_RU.get(o, o) if ru else o for o in res.options]
    # Список смен — и в историю: на «а поменяй субботу на 8–16» агент
    # должен знать, что предлагал.
    saved_reply = reply
    if res.proposals:
        saved_reply += "\n\n" + re.sub(r"<[^>]+>", "", shifts_text(res.proposals, ru))
    # Сам календарь в историю не кладём (длинный и устареет) — только отметку.
    for c in res.calendars:
        saved_reply += f"\n\n[calendar {c['from']}..{c['to']} shown to the person]"
    saved_reply += saved_note(res.done)

    # The one-time introduction survives the trimming next to a calendar
    # below: without this a first «что на неделе» lost it.
    intro = ""
    head, _, rest = reply.partition("\n")
    if first and INTRO_NAME.search(head):
        intro, reply = head.strip(), rest.strip()
    # Просили сводку — даём сводку (Вова, 15.12: перед календарём шли
    # абзацы «теперь всё создано…»; 17.12: «Сводка на неделю 14–20.12
    # ниже…»). Если только смотрели — текста модели нет вовсе; если ещё
    # что-то меняли — одна короткая строка. Вопрос с кнопками остаётся.
    if res.calendars and not res.actions and not res.proposals:
        changed = [c for c in res.calls if c["ok"] and c["tool"] not in LOOK_ONLY]
        reply = short_line(reply) if changed else ""
    # Модель обещает кнопку ✅, а подтверждения нет (инструмент вернул
    # ошибку) — говорим честно, иначе человек ищет несуществующую кнопку
    # (agent_eval 14.12, №17).
    if not res.actions and "✅" in reply:
        reply = f"{reply}\n\n{t('no_button', ru)}"
    if intro:
        reply = f"{intro}\n{reply}" if reply else intro
    return Turn(res, reply, saved_reply, options)


def log_turn(chat_id: int, text: str, member: Dict[str, Any], res: AgentResult,
             attachments: List[str], message_id: Optional[int] = None,
             extra: Optional[Dict[str, Any]] = None) -> None:
    """Journal of the turn (message_log): cost and the calls, for agent/cost.py."""
    db.log_message(
        chat_id, text,
        {"agent": True, "member": member["name"], "member_id": member["id"], "calls": res.calls,
         "attachments": attachments, "rounds": res.rounds, "stop": res.stop,
         "cache_read": res.usage["cache_read"], "cache_write": res.usage["cache_write"],
         "usd": round(usd(MODEL, res.usage), 5), **(extra or {})},
        parse_ok=not any(c["error"] for c in res.calls),
        model=MODEL, input_tokens=res.usage["input"], output_tokens=res.usage["output"],
        message_id=message_id)
    log.info("агент: %s раунд(ов), вызовы %s, токены %s, $%.4f",
             res.rounds, [c["tool"] for c in res.calls], res.usage, usd(MODEL, res.usage))


def handle_agent_message(text: str, chat_id: int, message_id: Optional[int] = None,
                         user_id: Optional[int] = None,
                         client: Optional[Any] = None,
                         attachments: Optional[List[Tuple[str, bytes]]] = None,
                         as_owner_of: Optional[int] = None) -> Reply:
    """
    Ответ агента на сообщение. Возвращает тот же Reply, что и старый разбор.

    attachments — [(тип, байты)]: фото, скриншоты, PDF из Telegram.
    """
    attachments = attachments or []
    ru = _lang_ru(text, chat_id)
    member, early = _identify(chat_id, user_id, ru, as_owner_of)
    if early:
        return early
    if not member["can_message_agent"]:
        return Reply(t("not_allowed", ru))

    if attachments and (bad := check_attachments(attachments)):
        return Reply(t(bad, ru))

    ctx = tools.Ctx.build(member["family_id"], member["id"])

    # «да» / «нет» текстом сразу после вопроса с кнопками — то же, что
    # нажать ✅ / ✖. Решает код, модель не зовём: ей нечего додумывать,
    # и подтверждение не зависит от того, что она помнит.
    answer = typed_answer(text) if not attachments else None
    if answer is not None:
        pending = store.last_turn_actions(ctx.family_id, chat_id)
        if pending:
            return _resolve_typed(ctx, chat_id, member, pending, answer, ru, text)

    tz = ZoneInfo(store.family(ctx.family_id)["timezone"])
    now = datetime.now(tz)
    said = text.strip() or "(no text)"
    user_text = stamp(member["name"], now, said)
    # Картинка — до текста: так модель лучше понимает, о чём подпись.
    content: Any = (attachment_blocks(attachments) + [{"type": "text", "text": user_text}]
                    if attachments else user_text)
    # В историю — только пометка: картинка в каждом следующем запросе
    # стоила бы ~1,5 тыс. токенов, а что на ней — уже в ответе агента.
    saved_text = f"{user_text} {attached_note(len(attachments))}" if attachments else user_text

    try:
        turn = agent_turn(ctx, member, content, _history(chat_id), ru, client)
    except anthropic.APITimeoutError as exc:
        # The API did not answer in time (after retries): say so and ask to
        # repeat — a retry usually works, unlike "unavailable".
        log.error("модель не ответила вовремя: %s", exc)
        db.log_message(chat_id, text, {"agent": True, "member_id": member["id"], "error": "timeout"},
                       parse_ok=False, model=MODEL, message_id=message_id)
        return Reply(t("timeout", ru))
    except anthropic.APIError as exc:
        # Нет сети, кончился баланс, перегрузка — человеку коротко,
        # в лог подробно. Кнопки и сводки работают без модели.
        log.error("модель недоступна: %s", exc)
        db.log_message(chat_id, text, {"agent": True, "member_id": member["id"],
                                       "error": str(exc)[:500]},
                       parse_ok=False, model=MODEL, message_id=message_id)
        return Reply(t("unavailable", ru))

    res = turn.res
    store.save_turn(ctx.family_id, chat_id, member["id"], saved_text, turn.saved_reply)
    log_turn(chat_id, text, member, res, [m for m, _ in attachments], message_id)

    markup = confirm_markup(res.actions, ru)
    reply = turn.reply
    html = to_html(reply) if reply else ""
    if res.proposals:
        html = f"{html}\n\n{shifts_text(res.proposals, ru)}"
    for c in res.calendars:
        import calendar_view
        cal_html = calendar_view.render_range(
            ctx.family_id, datetime.fromisoformat(c["from"]).date(),
            datetime.fromisoformat(c["to"]).date(), ctx.today, ru, c["member_id"],
            now_min=ctx.now_min)
        html = f"{html}\n\n{cal_html}" if html.strip() else cal_html
    return Reply(html, None if markup else (turn.options or None), markup, True)


# ------------------------------------------------------------------
# Нажатия на кнопки агента
# ------------------------------------------------------------------

TEXTS.update({
    "done": ("✅ Готово", "✅ Done"),
    "declined": ("✖ Отменено, ничего не изменил", "✖ Cancelled, nothing changed"),
    "expired": ("⌛ Подтверждение устарело — попроси ещё раз", "⌛ This has expired — please ask again"),
    "gone": ("Уже отвечено", "Already answered"),
    "no_rights": ("Менять дела тебе пока нельзя — попроси владельца семьи.",
                  "You can't change tasks yet — ask the family owner."),
    "pick_first": ("Сначала напиши что-нибудь боту и выбери себя", "Message the bot first and pick yourself"),
    "added": ("добавлено: {n}", "added: {n}"),
    "no_button": ("⚠️ Ничего не добавлено: кнопки подтверждения нет. Повтори, пожалуйста.",
                  "⚠️ Nothing was added: there is no confirmation button. Please try again."),
    "skipped": ("заняты, пропущены: {x}", "busy, skipped: {x}"),
    "hello": ("Привет, {name}! Теперь я знаю, кто пишет.", "Hi {name}! Now I know who is writing."),
    "taken": ("Это имя уже занято или ты уже выбран", "This name is taken, or you have already picked yourself"),
    "other_family": ("Ты не участник семьи этого чата.", "You are not a member of this chat's family."),
})


def on_confirm(chat_id: int, user_id: int, action_id: int, yes: bool,
               message_text: str) -> Tuple[str, bool]:
    """
    Нажатие ✅ / ✖ под ответом агента. Возвращает (строку итога, удалось ли).

    Права проверяются у того, кто нажал, а не у того, кто просил:
    ребёнок без права менять дела не подтвердит удаление за родителя.
    """
    ru = is_ru(message_text)
    member = store.member_by_telegram(user_id)
    if member is None:
        return t("pick_first", ru), False
    # The button is under a message in this chat: only this chat's family
    # may answer it (pending actions are already filtered by the presser's
    # family; this stops a family-1 action being confirmed in family 2's chat).
    from router import resolve_family
    if resolve_family(chat_id, user_id) != member["family_id"]:
        return t("other_family", ru), False
    ctx = tools.Ctx.build(member["family_id"], member["id"])
    note, ok, answered = confirm_note(ctx, action_id, yes, ru)
    if not answered:
        return note, False

    # Агенту в историю: иначе на «а что с планом?» он не узнает, что его приняли.
    tz = ZoneInfo(store.family(ctx.family_id)["timezone"])
    store.save_turn(ctx.family_id, chat_id, member["id"],
                    stamp(member["name"], datetime.now(tz),
                          f"(pressed {'Yes' if yes else 'No'} on the confirmation)"),
                    note + confirm_record(store.pending_summary(ctx.family_id, action_id), yes, ok))
    return note, ok


def confirm_note(ctx: tools.Ctx, action_id: int, yes: bool, ru: bool) -> Tuple[str, bool, bool]:
    """
    ✅ / ✖ on a proposal, shared by the bot buttons and the app chat.
    Returns (note for the person, did it work, was the action reached):
    no rights or a tool error is not reached, so nothing goes to the history.
    Rights are the presser's: a child without the right to change tasks
    cannot confirm a removal for a parent.
    """
    if not ctx.can_edit():
        return t("no_rights", ru), False, False
    try:
        out = (tools.confirm_action(ctx, action_id) if yes
               else tools.decline_action(ctx, action_id))
    except tools.ToolError as exc:
        return f"⚠️ {exc}", False, False

    if not yes:
        note = t("declined", ru) if out.get("ok") else t("gone", ru)
    elif out.get("ok"):
        parts = [t("done", ru)]
        if "added" in out:
            parts.append(t("added", ru).format(n=out["added"]))
        if out.get("skipped_busy"):
            parts.append(t("skipped", ru).format(x=", ".join(out["skipped_busy"])))
        note = "; ".join(parts)
    elif "expired" in (out.get("error") or ""):
        note = t("expired", ru)
    else:
        note = t("gone", ru)
    return note, bool(out.get("ok")), True


def typed_record(ctx: tools.Ctx, pending: List[Dict[str, Any]], yes: bool) -> str:
    """System record for the history of a typed «да» / «нет»: what each proposal was."""
    return "".join(confirm_record(store.pending_summary(ctx.family_id, a["id"]), yes, True)
                   for a in pending) if ctx.can_edit() else ""


def typed_notes(ctx: tools.Ctx, pending: List[Dict[str, Any]], yes: bool, ru: bool) -> str:
    """A typed «да» / «нет» on the open proposals: the same as pressing ✅ / ✖ on each."""
    notes = []
    # Review 17.12, item 2: a typed "yes" from someone without rights used to
    # raise and leave the person with no reply at all.
    if not ctx.can_edit():
        pending = []
        notes.append(t("no_rights", ru))
    for act in pending:
        try:
            out = (tools.confirm_action(ctx, act["id"]) if yes
                   else tools.decline_action(ctx, act["id"]))
        except tools.ToolError as exc:
            notes.append(f"⚠️ {exc}")
            continue
        if not yes:
            notes.append(t("declined", ru))
        elif out.get("ok"):
            note = t("done", ru)
            if "added" in out:
                note += "; " + t("added", ru).format(n=out["added"])
            notes.append(note)
        else:
            notes.append(t("expired", ru) if "expired" in (out.get("error") or "")
                         else t("gone", ru))
    return "\n".join(dict.fromkeys(notes))


def _resolve_typed(ctx: tools.Ctx, chat_id: int, member: Dict[str, Any],
                   pending: List[Dict[str, Any]], yes: bool, ru: bool, text: str) -> Reply:
    reply = typed_notes(ctx, pending, yes, ru)
    tz = ZoneInfo(store.family(ctx.family_id)["timezone"])
    store.save_turn(ctx.family_id, chat_id, member["id"],
                    stamp(member["name"], datetime.now(tz), text),
                    reply + typed_record(ctx, pending, yes))
    return Reply(escape(reply), None, None, True)


def on_pick_member(chat_id: int, user_id: int, member_id: int, ru: bool) -> str:
    """«Кто ты?» — человек выбрал себя из списка участников семьи этого чата."""
    fid = store.family_by_chat(chat_id)
    row = store.claim_member(fid, member_id, user_id) if fid else None
    if row is None:
        return t("taken", ru)
    return t("hello", ru).format(name=row["name"])


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    if len(sys.argv) < 2:
        sys.exit('Использование: python3 app/agent/loop.py "фраза"')
    # Command line: as the owner of family 1, named explicitly.
    r = handle_agent_message(" ".join(sys.argv[1:]), chat_id=0, as_owner_of=1)
    print(r.text)
    if r.options:
        print("Варианты:", r.options)
    if r.markup:
        print("Кнопки:", [[b.text for b in row] for row in r.markup.inline_keyboard])
