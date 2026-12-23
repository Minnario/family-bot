#!/usr/bin/env python3
"""
App chat with Ostin: GET/POST /chat, POST /chat/actions/{id}/confirm|cancel.

Fake model (as in test_agent_loop), token check replaced. No network, no
Telegram: creating a Telegram bot fails the test.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_api_chat.py
"""

import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

url = fresh_db()

import anthropic  # noqa: E402
import psycopg  # noqa: E402
import telegram  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

try:                     # SDK 2.x goes through httpx2, older ones through httpx
    import httpx2 as httpx  # noqa: E402
except ImportError:
    import httpx  # noqa: E402

from agent import loop as L  # noqa: E402
from agent import tools as T  # noqa: E402
from api import auth, chat  # noqa: E402
from api.main import app  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(f"  {'✓' if ok else '✗'} {name}" + ("" if ok else f": {detail}"))
    if not ok:
        failures.append(name)


def sql(q, args=()):
    with psycopg.connect(url, autocommit=True) as c:
        cur = c.execute(q, args)
        return cur.fetchone() if cur.description else None


def _no_bot(*a, **k):
    raise AssertionError("the API must not create a Telegram bot")


telegram.Bot.__init__ = _no_bot

# --- fake model -------------------------------------------------------

def usage():
    return NS(input_tokens=100, output_tokens=20,
              cache_read_input_tokens=0, cache_creation_input_tokens=0)


def say(text):
    return NS(content=[NS(type="text", text=text)], stop_reason="end_turn", usage=usage())


def call(name, **args):
    return NS(content=[NS(type="tool_use", id=f"tu_{name}", name=name, input=args)],
              stop_reason="tool_use", usage=usage())


class FakeModel:
    def __init__(self, *script):
        self.script = list(script)
        self.requests = []
        self.messages = self

    def create(self, **kw):
        self.requests.append(kw)
        step = self.script.pop(0) if self.script else say("ok")
        if isinstance(step, Exception):
            raise step
        return step


def model(*script):
    chat._client = FakeModel(*script)
    return chat._client


REQ = httpx.Request("POST", "https://api.anthropic.com/v1/messages")

# --- family -----------------------------------------------------------
# Вова=1 owner, Саша=2 (edit), Сева=3: in the app, no agent; Anna=5 family 2.
for name, mail in [("Вова", "vova"), ("Саша", "sasha"), ("Сева", "seva"), ("Anna", "anna")]:
    sql("UPDATE members SET email = %s WHERE name = %s", (mail + "@example.com", name))
sql("UPDATE members SET can_use_app = TRUE, can_message_agent = FALSE WHERE name = 'Сева'")
auth._decode = lambda tok: {"iss": auth.ISSUER, "sub": "uid-" + tok,
                            "email": tok + "@example.com", "email_verified": True}
client = TestClient(app)


def post(text, cid, who="vova"):
    return client.post("/chat", json={"text": text, "client_id": cid},
                       headers={"Authorization": "Bearer " + who})


def get(who="vova", q=""):
    return client.get("/chat" + q, headers={"Authorization": "Bearer " + who})


def press(aid, what, who="vova"):
    return client.post(f"/chat/actions/{aid}/{what}", headers={"Authorization": "Bearer " + who})


def tasks_named(title):
    return sql("SELECT count(*) FROM tasks WHERE title = %s AND status = 'pending'", (title,))[0]


print("\nAPI /chat")

# Vova already wrote in Telegram: no second introduction in the app.
sql("""INSERT INTO agent_messages (family_id, chat_id, member_id, role, content)
       VALUES (1, 777, 1, 'user', 'привет'), (1, 777, NULL, 'assistant', 'Привет!')""")

fm = model(call("create_task", title="купить хлеб"), say("Записал: купить хлеб."))
r = post("купить хлеб", "c1")
body = r.json()
check("сообщение → 200, ответ Остина", r.status_code == 200
      and body["reply"]["text"] == "Записал: купить хлеб."
      and body["reply"]["author"] == {"type": "ostin"}
      and body["message"]["author"] == {"type": "member", "id": 1, "name": "Вова"}
      and body["message"]["status"] == "answered", f"{r.status_code} {r.text}")
check("дело записано тем же агентом", tasks_named("купить хлеб") == 1)
check("знакомство не повторяется после Telegram",
      L.FIRST_MESSAGE_NOTE not in str(fm.requests[0]["system"]))
check("история Telegram не попала в чат приложения",
      all("привет" not in str(m["content"]) for m in fm.requests[0]["messages"][:-1]))

fm = model(say("второй раз"))
r = post("купить хлеб", "c1")
check("тот же client_id → прежний ответ, без нового запуска",
      r.status_code == 200 and r.json()["reply"]["text"] == "Записал: купить хлеб."
      and not fm.requests and tasks_named("купить хлеб") == 1, r.text)

fm = model(say("Помню: хлеб."))
r = post("что я просил?", "c2")
hist = fm.requests[0]["messages"] if fm.requests else []
check("агент видит историю чата приложения",
      r.status_code == 200 and any("купить хлеб" in str(m["content"]) for m in hist), str(hist)[:300])

# Sasha writes for the first time anywhere: Ostin introduces himself once.
fm = model(say("Привет, Саша! Я Остин.\nГотово."))
post("привет", "s1", "sasha")
check("первое сообщение Саши — знакомство", L.FIRST_MESSAGE_NOTE in str(fm.requests[0]["system"]))
fm = model(say("ок"))
post("и ещё", "s2", "sasha")
check("второе — без знакомства", L.FIRST_MESSAGE_NOTE not in str(fm.requests[0]["system"]))

r = get()
msgs = r.json()["messages"]
check("GET /chat: новые первыми, автор и текст",
      r.status_code == 200 and msgs[0]["text"] == "ок" and msgs[1]["author"]["name"] == "Саша"
      and msgs[-1]["text"] == "купить хлеб", str([m["text"] for m in msgs]))
r = get(q="?limit=2")
page1 = r.json()
r = get(q=f"?limit=2&before={page1['next_before']}")
check("страницы", len(page1["messages"]) == 2 and page1["next_before"] is not None
      and r.json()["messages"][0]["id"] < page1["messages"][-1]["id"], r.text[:200])
check("limit > 100 → 400", get(q="?limit=500").status_code == 400)
check("другая семья чат не видит", get("anna").json()["messages"] == [])

# --- failures and retries
fm = model(anthropic.APITimeoutError(request=REQ))
r = post("перенеси стоматолога", "f1")
check("модель не ответила → 503 agent_timeout", r.status_code == 503
      and r.json() == {"error": "agent_timeout"}, f"{r.status_code} {r.text}")
failed = get().json()["messages"][0]
check("сообщение человека осталось (failed)", failed["text"] == "перенеси стоматолога"
      and failed["status"] == "failed", str(failed))
fm = model(anthropic.APIConnectionError(request=REQ))
r = post("перенеси стоматолога", "f1")
check("модель недоступна → 503 agent_unavailable", r.status_code == 503
      and r.json() == {"error": "agent_unavailable"}, f"{r.status_code} {r.text}")
fm = model(say("На какой день перенести?"))
r = post("перенеси стоматолога", "f1")
check("повтор с тем же client_id после сбоя → ответ", r.status_code == 200
      and r.json()["reply"]["text"] == "На какой день перенести?"
      and sql("SELECT count(*) FROM app_chat_messages WHERE client_id = 'f1'")[0] == 1, r.text)

mid = sql("""INSERT INTO app_chat_messages (family_id, member_id, role, text, content, client_id, status)
             VALUES (1, 1, 'user', 'долго', 'долго', 'run1', 'running') RETURNING id""")[0]
fm = model(say("x"))
r = post("долго", "run1")
check("ещё выполняется → 409 in_progress", r.status_code == 409
      and r.json() == {"error": "in_progress"} and not fm.requests, f"{r.status_code} {r.text}")
sql("UPDATE app_chat_messages SET updated_at = NOW() - INTERVAL '1 hour' WHERE id = %s", (mid,))
r = post("долго", "run1")
check("зависшее давно — запускается снова", r.status_code == 200, f"{r.status_code} {r.text}")

r = post("привет", "x1", "seva")
check("без can_message_agent → 403", r.status_code == 403, r.text)
check("GET без права → 403", get("seva").status_code == 403)
check("пустой текст → 400", post("  ", "e1").status_code == 400)
check("без client_id → 400", client.post("/chat", json={"text": "a"},
                                         headers={"Authorization": "Bearer vova"}).status_code == 400)
check("без токена → 401", client.get("/chat").status_code == 401)

# --- calendar
fm = model(call("show_calendar", date_from="2026-12-24", date_to="2026-12-27"), say("Вот неделя."))
r = post("что на неделе?", "cal1")
cals = r.json()["reply"].get("calendars")
check("календарь → calendars для приложения", r.status_code == 200 and cals
      and cals[0]["from"] == "2026-12-24" and cals[0]["to"] == "2026-12-27", r.text[:300])

# --- proposals: buttons and typed answers
ctx = T.Ctx.build(1, 1)
sid = T.create_series(ctx, "теннис", [1, 3], member="Сева", hour=16)["series_id"]
fm = model(call("cancel_series", series_id=sid), say("Удалить теннис насовсем? Нажми ✅"))
r = post("отмени теннис совсем", "p1")
acts = r.json()["reply"]["actions"]
check("предложение с подтверждением", r.status_code == 200 and len(acts) == 1
      and acts[0]["state"] == "pending" and "✅" in r.json()["reply"]["text"]
      and "Ничего не добавлено" not in r.json()["reply"]["text"], r.text[:300])
aid = acts[0]["id"]

fm = model(say("Саша, о чём ты?"))
r = post("да", "sa1", "sasha")
state = sql("SELECT resolution FROM pending_actions WHERE id = %s", (aid,))[0]
check("«да» Саши не подтверждает предложение Вове", state is None and fm.requests, str(state))

fm = model()
r = post("да", "p2")
check("«да» Вовы подтверждает его предложение без модели", r.status_code == 200
      and not fm.requests and "Готово" in r.json()["reply"]["text"]
      and sql("SELECT resolution FROM pending_actions WHERE id = %s", (aid,))[0] == "confirmed",
      r.text[:300])
shown = [a for m in get(q="?limit=100").json()["messages"] for a in m.get("actions", [])
         if a["id"] == aid]
check("GET показывает состояние confirmed", shown and shown[0]["state"] == "confirmed", str(shown))

sid2 = T.create_series(ctx, "бассейн", [5], member="Сева", hour=10,
                       part_of_day="morning")["series_id"]
model(call("cancel_series", series_id=sid2), say("Удалить бассейн? Нажми ✅"))
aid2 = post("отмени бассейн", "p3").json()["reply"]["actions"][0]["id"]
r = press(aid2, "confirm", "seva")
check("кнопка без права на чат → 403", r.status_code == 403)
sql("UPDATE members SET can_message_agent = TRUE, can_edit_tasks = FALSE WHERE name = 'Сева'")
r = press(aid2, "confirm", "seva")
check("кнопка без права менять дела → 403", r.status_code == 403
      and sql("SELECT resolution FROM pending_actions WHERE id = %s", (aid2,))[0] is None, r.text)
r = press(aid2, "cancel", "sasha")
check("любой с правом менять дела: Саша отменяет", r.status_code == 200
      and r.json()["action"]["state"] == "declined" and r.json()["note"], r.text)
r = press(aid2, "confirm", "sasha")
check("повторное нажатие — не ошибка, состояние прежнее", r.status_code == 200
      and r.json()["action"]["state"] == "declined" and r.json()["note"] is None, r.text)
hidden = sql("SELECT count(*) FROM app_chat_messages WHERE hidden")[0]
check("нажатие записано в историю агента, но не в ленту", hidden == 2
      and all("pressed" not in m["text"] for m in get().json()["messages"]), str(hidden))
anna_act = sql("""INSERT INTO pending_actions (family_id, kind, payload, summary)
                  VALUES (2, 'cancel_tasks', '{}', 'x') RETURNING id""")[0]
check("чужая семья → 404", press(anna_act, "confirm").status_code == 404)

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
