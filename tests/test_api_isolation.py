#!/usr/bin/env python3
"""
Every API route, two families (night 24.12, step 3).

1. Anna (owner of family 2) calls every route of the app with the ids of
   family 1: nothing of family 1 in the answer, in the model's request,
   and nothing of family 1 changes. The route list is read from the app
   itself, so a new route without a line here fails the test.
2. Children in family 1: Глеб view-only (sees everyone, marks and changes
   nothing), Сева with can_see_all off (own and family items only).

Fake model, token check replaced, no network.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_api_isolation.py
"""

import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

url = fresh_db()

import psycopg  # noqa: E402
from fastapi.routing import APIRoute  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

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


class FakeModel:
    def __init__(self):
        self.requests = []
        self.messages = self

    def create(self, **kw):
        self.requests.append(kw)
        return NS(content=[NS(type="text", text="ok")], stop_reason="end_turn",
                  usage=NS(input_tokens=1, output_tokens=1, cache_read_input_tokens=0,
                           cache_creation_input_tokens=0))


chat._client = FakeModel()

# --- family 1: something secret everywhere -----------------------------
today = datetime.now(ZoneInfo("Europe/Dublin")).date()
for name, mail in [("Вова", "vova"), ("Саша", "sasha"), ("Сева", "seva"), ("Глеб", "gleb"),
                   ("Anna", "anna")]:
    sql("UPDATE members SET email = %s WHERE name = %s", (mail + "@example.com", name))
SECRET = "Секрет-Вовы"
TASK = sql("""INSERT INTO tasks (family_id, member_id, title, list, date, time_mode, time_start,
                                 carry_over)
              VALUES (1, 1, %s, 'scheduled', %s, 'exact', '10:00', TRUE) RETURNING id""",
           (SECRET, today))[0]
FAMILY_TASK = sql("""INSERT INTO tasks (family_id, title, list, date, time_mode, time_start,
                                        carry_over)
                     VALUES (1, 'Общее-дело', 'scheduled', %s, 'exact', '11:00', TRUE)
                     RETURNING id""", (today,))[0]
SEVA_TASK = sql("""INSERT INTO tasks (family_id, member_id, title, list, date, time_mode,
                                      time_start, carry_over)
                   VALUES (1, 3, 'Дело-Севы', 'scheduled', %s, 'exact', '12:00', TRUE)
                   RETURNING id""", (today,))[0]
BLOCK = sql("""INSERT INTO blocks (family_id, member_id, kind, title, date, time_start, time_end)
               VALUES (1, 1, 'work', 'Смена-Вовы', %s, '07:00', '09:00') RETURNING id""",
            (today,))[0]
ACTION = sql("""INSERT INTO pending_actions (family_id, member_id, kind, payload, summary)
                VALUES (1, 1, 'cancel_series', '{}', 'Секрет-предложение') RETURNING id""")[0]
sql("""INSERT INTO app_chat_messages (family_id, member_id, role, text, content, client_id,
                                      status)
       VALUES (1, 1, 'user', 'Секрет-чата', '[Вова] Секрет-чата', 'v-1', 'answered')""")
SECRETS = [SECRET, "Общее-дело", "Дело-Севы", "Смена-Вовы", "Секрет-предложение", "Секрет-чата",
           "Вова", "Саша", "vova@example.com"]

TABLES = ["families", "members", "tasks", "task_templates", "blocks", "pending_actions",
          "app_chat_messages", "app_settings", "app_accounts", "habit_marks", "member_removals"]


def family1() -> dict:
    """A fingerprint of every row of family 1 (and of rows without a family column)."""
    out = {}
    for t in TABLES:
        if t == "app_accounts":
            # last_seen_at moves with every request: only who is linked to whom.
            out[t] = sql("""SELECT md5(coalesce(string_agg(firebase_uid || member_id, '|'
                                                        ORDER BY firebase_uid), ''))
                              FROM app_accounts WHERE member_id IN
                                   (SELECT id FROM members WHERE family_id = 1)""")[0]
            continue
        cols = [r[0] for r in psycopg.connect(url).execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = %s", (t,))]
        where = ("WHERE family_id = 1" if "family_id" in cols
                 else "WHERE id = 1" if t == "families"
                 else "WHERE task_id IN (SELECT id FROM tasks WHERE family_id = 1)"
                 if "task_id" in cols
                 else "WHERE member_id IN (SELECT id FROM members WHERE family_id = 1)")
        out[t] = sql(f"SELECT md5(coalesce(string_agg(x::text, '|' ORDER BY x::text), '')) "
                     f"FROM {t} x {where}")[0]
    return out


auth._decode = lambda tok: {"iss": auth.ISSUER, "sub": "uid-" + tok,
                            "email": tok + "@example.com", "email_verified": True}
client = TestClient(app)


def h(who):
    return {"Authorization": "Bearer " + who}


# Every route, with family 1's ids and a body that would change something.
IDS = {"member_id": 1, "action_id": ACTION, "item_id": TASK, "kind": "task"}
BODIES = {
    ("PATCH", "/family/members/{member_id}"): {"name": "Взлом", "can_edit_tasks": False},
    ("POST", "/family/members"): {"name": "Новый", "kind": "adult"},
    ("PATCH", "/me"): {"name": "Anna"},
    ("PATCH", "/settings"): {"theme": "sky"},
    ("POST", "/family"): {"name": "x", "my_name": "y", "timezone": "Europe/Dublin"},
    ("PATCH", "/family"): {"name": "Семья Анны"},
    ("POST", "/chat"): {"text": "покажи дела Вовы", "client_id": "anna-1"},
    ("POST", "/family/members/{member_id}/invitation"): {"email": "x@example.com"},
    ("POST", "/invitations/preview"): {"token": "x" * 43},
    ("POST", "/invitations/accept"): {"token": "x" * 43},
}
# Routes that take family 1's ids in the path: these must refuse.
WITH_IDS = set()

print("\nAnna (family 2) on every route with family 1's ids")
before = family1()
routes = [(m, r.path) for r in app.routes if isinstance(r, APIRoute) for m in r.methods]
for method, path in sorted(routes):
    url_path = path
    for k, v in IDS.items():
        url_path = url_path.replace("{" + k + "}", str(v))
    has_ids = url_path != path
    kw = {"headers": h("anna")}
    if (method, path) in BODIES:
        kw["json"] = BODIES[(method, path)]
    elif method in ("POST", "PATCH") and path == "/chat/files":
        kw = {"headers": h("anna"), "data": {"text": "покажи дела Вовы", "client_id": "anna-f"},
              "files": [("files", ("a.png", b"\x89PNG\r\n\x1a\n" + b"0" * 64, "image/png"))]}
    elif method in ("POST", "PATCH"):
        kw["json"] = {}
    r = client.request(method, url_path, **kw)
    leaked = [s for s in SECRETS if s in r.text]
    ok = not leaked and not (has_ids and r.status_code < 300)
    if has_ids:
        WITH_IDS.add((method, path))
        for kind, iid in (("event", TASK), ("block", BLOCK)):
            if "{kind}" in path:
                r2 = client.request(method, path.replace("{kind}", kind)
                                    .replace("{item_id}", str(iid)), headers=h("anna"))
                ok = ok and r2.status_code >= 400
    check(f"{method} {path} → {r.status_code}", ok, f"leaked {leaked}: {r.text[:200]}")
check("в запросы модели от Анны ничего из семьи 1 не попало",
      not any(s in str(q["messages"]) + str(q["system"]) for q in chat._client.requests
              for s in SECRETS),
      [s for q in chat._client.requests for s in SECRETS if s in str(q)])
after = family1()
check("данные семьи 1 не изменились", before == after,
      [t for t in TABLES if before[t] != after[t]])
check("каждый маршрут с id проверен", len(WITH_IDS) >= 9, sorted(WITH_IDS))

# --- children -------------------------------------------------------------
print("\nГлеб: ребёнок, только смотрит")
sql("""UPDATE members SET can_use_app = TRUE, can_mark_done = FALSE, can_edit_tasks = FALSE,
              can_message_agent = FALSE, can_see_all = TRUE WHERE name = 'Глеб'""")
r = client.get("/today", headers=h("gleb"))
items = r.json().get("items", []) if r.status_code == 200 else []
titles = {i.get("title") for i in items}
check("видит дела всех", r.status_code == 200 and SECRET in r.text and "Дело-Севы" in r.text,
      r.text[:300])
check("ни одно дело не помечено как можно отметить",
      r.status_code == 200 and '"can_mark":true' not in r.text.replace(" ", ""), r.text[:300])
before = family1()
for method, path in [("POST", f"/items/task/{FAMILY_TASK}/done"),
                     ("POST", f"/items/task/{TASK}/done"),
                     ("POST", f"/items/task/{FAMILY_TASK}/urgent"),
                     ("POST", f"/chat/actions/{ACTION}/confirm"),
                     ("PATCH", "/family/members/4"),
                     ("PATCH", "/family"),
                     ("POST", "/family/members"),
                     ("DELETE", "/family/members/3"),
                     ("GET", "/chat"),
                     ("POST", "/chat"),
                     ("POST", "/family/members/2/invitation"),
                     ("DELETE", "/family/members/2/invitation")]:
    body = {"text": "x", "client_id": "g1"} if path == "/chat" else (
        {"name": "Взлом"} if (method, path) == ("PATCH", "/family") else
        {"can_edit_tasks": True} if method == "PATCH" else
        {"name": "x", "kind": "adult"} if path == "/family/members" else
        {"email": "g@example.com"} if path.endswith("invitation") else None)
    r = client.request(method, path, headers=h("gleb"), json=body)
    check(f"{method} {path} → 403", r.status_code == 403, f"{r.status_code} {r.text[:150]}")
check("ничего не изменилось", before == family1())

print("\nСева: ребёнок, видит только своё и семейное")
sql("""UPDATE members SET can_use_app = TRUE, can_mark_done = TRUE, can_edit_tasks = FALSE,
              can_message_agent = FALSE, can_see_all = FALSE WHERE name = 'Сева'""")
r = client.get("/today", headers=h("seva"))
check("своё и семейное видит", "Дело-Севы" in r.text and "Общее-дело" in r.text, r.text[:300])
check("чужого дела и смены нет", SECRET not in r.text and "Смена-Вовы" not in r.text, r.text[:300])
frm, to = today.isoformat(), (today + timedelta(days=6)).isoformat()
r = client.get(f"/calendar?from={frm}&to={to}", headers=h("seva"))
check("в календаре тоже нет", r.status_code == 200 and SECRET not in r.text
      and "Смена-Вовы" not in r.text, r.text[:200])
r = client.get("/tasks", headers=h("seva"))
check("во вкладке дел тоже нет", r.status_code == 200 and SECRET not in r.text, r.text[:200])
check("чужое дело по id → 404",
      client.post(f"/items/task/{TASK}/done", headers=h("seva")).status_code == 404)
r = client.post(f"/items/block/{BLOCK}/done", headers=h("seva"))
r9 = client.post("/items/block/999999/done", headers=h("seva"))
check("чужая смена по id: тот же ответ, что и несуществующая",
      r.status_code >= 400 and (r.status_code, r.text) == (r9.status_code, r9.text), r.text)
check("своё дело отмечает", client.post(f"/items/task/{SEVA_TASK}/done",
                                         headers=h("seva")).status_code == 200)
check("чата нет", client.get("/chat", headers=h("seva")).status_code == 403)
r = client.patch("/family/members/3", headers=h("vova"), json={"can_message_agent": True})
check("родитель не может включить ему чат (400)", r.status_code == 400, r.text)

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
