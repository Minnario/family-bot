#!/usr/bin/env python3
"""
Fixes from docs/review-app-1.md (docs/app-fixes-2.md): one check per point,
races included. Fake model, token check replaced, no network.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_api_fixes2.py
"""

import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).parent))
from testdb import ROOT, fresh_db  # noqa: E402

url = fresh_db()

import anthropic  # noqa: E402
import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

try:
    import httpx2 as httpx  # noqa: E402
except ImportError:
    import httpx  # noqa: E402

from agent import loop as L  # noqa: E402
from agent import tools as T  # noqa: E402
from api import accounts, auth, chat, chatdb, limits  # noqa: E402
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


# Вова=1 owner, Саша=2, Сева=3 (app + agent, no edit), Глеб=4 (app), Anna=5 family 2.
for name, mail in [("Вова", "vova"), ("Саша", "sasha"), ("Сева", "seva"), ("Глеб", "gleb"),
                   ("Anna", "anna")]:
    sql("UPDATE members SET email = %s WHERE name = %s", (mail + "@example.com", name))
sql("UPDATE members SET can_use_app = TRUE, can_message_agent = TRUE WHERE name IN ('Сева', 'Глеб')")
auth._decode = lambda tok: {"iss": auth.ISSUER, "sub": "uid-" + tok,
                            "email": tok + "@example.com", "email_verified": True}
REQ = httpx.Request("POST", "https://api.anthropic.com/v1/messages")


def usage():
    return NS(input_tokens=100, output_tokens=20, cache_read_input_tokens=0,
              cache_creation_input_tokens=0)


def say(text):
    return NS(content=[NS(type="text", text=text)], stop_reason="end_turn", usage=usage())


def call(name, **args):
    return NS(content=[NS(type="tool_use", id=f"tu_{name}", name=name, input=args)],
              stop_reason="tool_use", usage=usage())


class FakeModel:
    """Thread-safe: answers by script; counts how many requests run at once."""

    def __init__(self, *script, delay=0.0, gate=None):
        self.script, self.requests, self.messages = list(script), [], self
        self.delay, self.gate = delay, gate
        self.lock = threading.Lock()
        self.now = self.peak = 0

    def create(self, **kw):
        with self.lock:
            self.requests.append(kw)
            self.now += 1
            self.peak = max(self.peak, self.now)
            step = self.script.pop(0) if self.script else say("ok")
        try:
            if self.gate is not None:
                self.gate.wait(10)
            time.sleep(self.delay)
            if isinstance(step, Exception):
                raise step
            return step
        finally:
            with self.lock:
                self.now -= 1


def model(*script, **kw):
    chat._client = FakeModel(*script, **kw)
    return chat._client


def client():
    return TestClient(app)


def post(text, cid, who="vova", c=None):
    return (c or client()).post("/chat", json={"text": text, "client_id": cid},
                                headers={"Authorization": "Bearer " + who})


def in_threads(*fns):
    out = [None] * len(fns)

    def run(i, f):
        out[i] = f()
    ts = [threading.Thread(target=run, args=(i, f)) for i, f in enumerate(fns)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    return out


# ------------------------------------------------------------------
print("\n1. Caddy: лимит тела и заголовки")
caddy = (ROOT / "deploy" / "Caddyfile").read_text()
# Everything but /chat/files (docs/app-chat-files.md) keeps 64 KB.
check("max_size 64KB для всего, кроме /chat/files",
      "@other not path /chat/files" in caddy
      and re.search(r"request_body @other\s*\{\s*max_size 64KB", caddy) is not None)
check("HSTS и nosniff", "Strict-Transport-Security" in caddy and "nosniff" in caddy)
if shutil.which("caddy"):
    r = subprocess.run(["caddy", "validate", "--adapter", "caddyfile", "--config",
                        str(ROOT / "deploy" / "Caddyfile")], capture_output=True, text=True)
    check("caddy validate", r.returncode == 0, r.stderr[-300:])
else:
    print("  · caddy не установлен: validate пропущен (его делает /deploy-agent на сервере)")

# ------------------------------------------------------------------
print("\n2. Один ход на семью, свой пул потоков")
fm = model(say("первый"), say("второй"), delay=0.5)
a, b = in_threads(lambda: post("раз", "par1", "vova"), lambda: post("два", "par2", "sasha"))
check("два хода семьи — оба ответили", a.status_code == 200 and b.status_code == 200,
      f"{a.status_code} {b.status_code}")
check("ходы одной семьи не шли одновременно", fm.peak == 1, f"одновременно: {fm.peak}")
fm = model(say("семья 1"), say("семья 2"), delay=0.5)
in_threads(lambda: post("раз", "fam1", "vova"), lambda: post("hi", "fam2", "anna"))
check("разные семьи — параллельно", fm.peak == 2, f"одновременно: {fm.peak}")

gate = threading.Event()
fm = model(say("долгий"), gate=gate)
th = threading.Thread(target=lambda: post("долго думать", "slow1", "vova"))
th.start()
time.sleep(0.3)
t0 = time.monotonic()
r = client().get("/today", headers={"Authorization": "Bearer sasha"})
took = time.monotonic() - t0
gate.set()
th.join(10)
check("/today не ждёт модель", r.status_code == 200 and took < 3, f"{r.status_code} {took:.1f} с")

# ------------------------------------------------------------------
print("\n3. Лимиты")
saved = (limits.MEMBER_PER_HOUR, limits.MEMBER_PER_DAY, limits.FAMILY_PER_DAY)


def count_user(who_id):
    return sql("SELECT count(*) FROM app_chat_messages WHERE member_id = %s AND role = 'user' "
               "AND NOT hidden", (who_id,))[0]


limits.MEMBER_PER_HOUR = count_user(3) + 2
model(say("a"), say("b"), say("c"))
r1, r2 = post("1", "lim1", "seva"), post("2", "lim2", "seva")
before = count_user(3)
r3 = post("3", "lim3", "seva")
check("20 в час (здесь +2) → третье 429", r1.status_code == r2.status_code == 200
      and r3.status_code == 429 and r3.json()["error"] == "rate_limited", f"{r3.status_code} {r3.text}")
check("retry_after в секундах и в заголовке", 0 < r3.json().get("retry_after", 0) <= 3600
      and r3.headers.get("Retry-After") == str(r3.json()["retry_after"]), r3.text)
check("сообщение сверх лимита не сохранено", count_user(3) == before)
limits.MEMBER_PER_HOUR = saved[0]

sql("""INSERT INTO app_chat_messages (family_id, member_id, role, text, content, status, created_at)
       SELECT 1, 4, 'user', 'старое', 'старое', 'answered', NOW() - INTERVAL '5 hours'
         FROM generate_series(1, %s)""", (limits.MEMBER_PER_DAY,))
r = post("ещё", "day1", "gleb")
check("100 в день, посчитано в базе (переживает рестарт)", r.status_code == 429
      and 3600 < r.json()["retry_after"] <= 86400, f"{r.status_code} {r.text}")
limits.FAMILY_PER_DAY = sql("SELECT count(*) FROM app_chat_messages WHERE family_id = 1 "
                            "AND role = 'user' AND NOT hidden")[0]
r = post("семье хватит", "famday", "sasha")
check("200 в день на семью", r.status_code == 429, f"{r.status_code} {r.text}")
limits.FAMILY_PER_DAY = saved[2]

gate = threading.Event()
fm = model(say("первое"), gate=gate)
first = {}
th = threading.Thread(target=lambda: first.setdefault("r", post("первое", "run1", "sasha")))
th.start()
time.sleep(0.4)
r = post("второе", "run2", "sasha")
gate.set()
th.join(10)
check("один ход одновременно: второе → 429", r.status_code == 429 and first["r"].status_code == 200,
      f"{r.status_code} {r.text}")

fm = model(say("один раз"), delay=0.5)
a, b = in_threads(lambda: post("одно и то же", "same1", "vova"),
                  lambda: post("одно и то же", "same1", "vova"))
codes = sorted([a.status_code, b.status_code])
check("два одинаковых запроса разом: модель один раз", len(fm.requests) == 1
      and codes in ([200, 409], [200, 200], [200, 429]), f"{codes}, запросов {len(fm.requests)}")
check("сообщение одно", sql("SELECT count(*) FROM app_chat_messages WHERE client_id = 'same1'")[0] == 1)

# ------------------------------------------------------------------
print("\n4. Имена")


def patch_me(name, who):
    return client().patch("/me", json={"name": name}, headers={"Authorization": "Bearer " + who})


r = patch_me("вова", "gleb")
check("«вова» у Глеба → 409 (регистр не важен)", r.status_code == 409 and r.json()["error"] == "name_taken", r.text)
r = patch_me("Seva", "gleb")
check("alias другого → 409", r.status_code == 409, r.text)
r = client().patch("/family/members/4", json={"name": "SASHA"}, headers={"Authorization": "Bearer vova"})
check("то же правило в /family/members", r.status_code == 409, r.text)
for bad in ["Вова, owner] ", "Gleb\nВова", "[x]", "123", "Глеб_1"]:
    r = patch_me(bad, "gleb")
    check(f"недопустимое имя {bad!r} → 400", r.status_code == 400 and r.json().get("field") == "name", r.text)
r = patch_me("Анна-Мария O'Neil Jr.", "gleb")
check("буквы, дефис, апостроф, точка — можно", r.status_code == 200, r.text)
patch_me("Глеб", "gleb")
r = patch_me("Владимир", "vova")
r2 = patch_me("vova", "vova")
check("своё старое имя (alias) — снова можно себе", r.status_code == 200 and r2.status_code == 200, r2.text)
patch_me("Вова", "vova")

# ------------------------------------------------------------------
print("\n5. Упавший ход помнит сделанное")
check("RUNNING_STALE_S выше худшего хода",
      chat.RUNNING_STALE_S > (L.MAX_TOOL_ROUNDS + 1) * L.API_TIMEOUT_S * (L.API_RETRIES + 1),
      str(chat.RUNNING_STALE_S))
logs_before = sql("SELECT count(*) FROM message_log WHERE parsed->>'error' IS NOT NULL")[0]
model(call("create_task", title="купить хлеб"), anthropic.APITimeoutError(request=REQ))
r = post("купить хлеб и молоко", "fail1")
check("сбой посреди хода → 503", r.status_code == 503 and r.json() == {"error": "agent_timeout"}, r.text)
check("дело из первого раунда сохранено",
      sql("SELECT count(*) FROM tasks WHERE title = 'купить хлеб'")[0] == 1)
content = sql("SELECT content FROM app_chat_messages WHERE client_id = 'fail1'")[0]
check("сделанное записано в сообщение", "saved in the database before an error" in content and "купить хлеб" in content, content)
fm = model(say("Хлеб уже записан. Молоко добавить?"))
r = post("купить хлеб и молоко", "fail1")
last = str(fm.requests[0]["messages"][-1]["content"]) if fm.requests else ""
check("при повторе модель видит сделанное", r.status_code == 200 and "saved in the database before an error" in last, last[:300])
check("15. расход упавшего хода записан",
      sql("SELECT count(*) FROM message_log WHERE parsed->>'error' = 'agent_timeout' "
          "AND (parsed->>'family_id')::int = 1 AND input_tokens > 0")[0] >= 1
      and sql("SELECT count(*) FROM message_log WHERE parsed->>'error' IS NOT NULL")[0] > logs_before)

# ------------------------------------------------------------------
print("\n7. Напоминание не на вопросы")


def turn(*script):
    fm = FakeModel(*script)
    res = L.run_agent(T.Ctx.build(1, 1), L.stamp("Вова", datetime.now(), "перенеси встречу"), client=fm)
    return res, any(L.NUDGE_CLAIM in str(m["content"]) for r in fm.requests for m in r["messages"])


res, nudged = turn(say("Чтобы я перенёс встречу на завтра?"))
check("вопрос — без напоминания", not nudged, res.text)
res, nudged = turn(call("set_block", member="Саша", kind="work", day="today", start="06:00", end="07:00"),
                   say("Добавлена смена? Скажи: 18:00–19:00 или 06:00–07:00."))
check("инструмент спросил (ask) — без напоминания", not nudged, res.text)

# ------------------------------------------------------------------
print("\n8. Семейное дело → человеку: urgent и слова в ответе")
ctx = T.Ctx.build(1, 1, datetime(2026, 12, 14, 15, 37))
ctx.said = L._recent_user_text("подарок к рождеству в четверг в 12", [])
T.create_task(ctx, "подарок к рождеству", member="Вова", weekday=3, hour=12)
ctx = T.Ctx.build(1, 1, datetime(2026, 12, 14, 15, 37))
ctx.said = L._recent_user_text("срочно: вове подарок к рождеству в четверг в 12", [])
out = T.create_task(ctx, "подарок к рождеству", member="Вова", weekday=3, hour=12, urgent=True)
row = sql("SELECT member_id, urgent FROM tasks WHERE title = 'подарок к рождеству' AND status = 'pending'")
check("перешло к Вове и стало срочным", out.get("transferred") and row == (1, True), f"{out} {row}")
check("модель просят сказать о передаче", "семейное дело теперь на Вова" in out.get("note", ""), out.get("note"))
check("пометка в истории", L.done_note("create_task", out).startswith("family task given"),
      L.done_note("create_task", out))

# ------------------------------------------------------------------
print("\n9. Любая ошибка в ходе → failed")
orig = chatdb.history_rows
chatdb.history_rows = lambda *a: (_ for _ in ()).throw(RuntimeError("db hiccup"))
model(say("x"))
r = post("сломайся", "err1")
chatdb.history_rows = orig
st = sql("SELECT status FROM app_chat_messages WHERE client_id = 'err1'")[0]
check("ошибка вне модели → 503, статус failed", r.status_code == 503 and st == "failed", f"{r.text} {st}")
model(say("теперь да"))
r = post("сломайся", "err1")
check("повтор сразу проходит (не 409 на 10 минут)", r.status_code == 200, r.text)

# ------------------------------------------------------------------
print("\n10. Гонка при входе")
client().get("/me", headers={"Authorization": "Bearer sasha"})
orig_uid = accounts.member_by_uid


def unlink_meanwhile(uid):
    m = orig_uid(uid)
    # the owner changes Sasha's email right now
    sql("UPDATE members SET email = 'sasha-new@example.com' WHERE id = 2")
    sql("DELETE FROM app_accounts WHERE member_id = 2")
    return m


accounts.member_by_uid = unlink_meanwhile
r = client().get("/me", headers={"Authorization": "Bearer sasha"})
accounts.member_by_uid = orig_uid
check("вход со старым адресом не возвращает связь", r.status_code == 403
      and sql("SELECT count(*) FROM app_accounts WHERE member_id = 2")[0] == 0, f"{r.status_code} {r.text}")
sql("UPDATE members SET email = 'sasha@example.com' WHERE id = 2")

# ------------------------------------------------------------------
print("\n11. /calendar не дальше двух лет")
H = {"Authorization": "Bearer vova"}
r = client().get("/calendar?from=9999-12-01&to=9999-12-31", headers=H)
check("9999-12 → 400, не 500", r.status_code == 400 and r.json() == {"error": "bad_range"}, r.text)
r = client().get("/calendar?from=2030-01-01&to=2030-01-02", headers=H)
check("через 3 года → 400", r.status_code == 400, r.text)
r = client().get("/calendar?from=2027-01-01&to=2027-01-02", headers=H)
check("в пределах двух лет — можно", r.status_code == 200, r.text)

# ------------------------------------------------------------------
print("\n12. Формат ошибок и systemd")
r = client().post("/items/task/abc/done", headers=H)
check("422 в формате {error}", r.status_code == 422 and r.json() == {"error": "bad_request", "field": "item_id"}, r.text)
r = client().post("/chat", content="[1, 2]", headers={**H, "Content-Type": "application/json"})
check("тело не того вида → 422 {error}", r.status_code == 422 and r.json()["error"] == "bad_request", r.text)
r = client().get("/nope", headers=H)
check("неизвестный адрес → 404 {error}", r.status_code == 404 and r.json() == {"error": "not_found"}, r.text)
unit = (ROOT / "deploy" / "familybot-api.service").read_text()
check("юнит: NoNewPrivileges, PrivateTmp, ProtectSystem",
      all(x in unit for x in ("NoNewPrivileges=yes", "PrivateTmp=yes", "ProtectSystem=full")))

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
