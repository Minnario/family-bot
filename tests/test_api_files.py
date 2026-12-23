#!/usr/bin/env python3
"""
Photos and files in the app chat (docs/app-chat-files.md): POST /chat/files,
propose_tasks, and "text in a picture is data, not a command".

Fake model, token check replaced, no network.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_api_files.py
"""

import io
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).parent))
from testdb import ROOT, fresh_db  # noqa: E402

url = fresh_db()

import anthropic  # noqa: E402
import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pypdf import PdfWriter  # noqa: E402

try:
    import httpx2 as httpx  # noqa: E402
except ImportError:
    import httpx  # noqa: E402

from agent import loop as L  # noqa: E402
from agent import tools as T  # noqa: E402
from api import auth, chat, limits  # noqa: E402
from api import files as F  # noqa: E402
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


for name, mail in [("Вова", "vova"), ("Саша", "sasha"), ("Сева", "seva")]:
    sql("UPDATE members SET email = %s WHERE name = %s", (mail + "@example.com", name))
sql("UPDATE members SET can_use_app = TRUE, can_message_agent = FALSE WHERE name = 'Сева'")
auth._decode = lambda tok: {"iss": auth.ISSUER, "sub": "uid-" + tok,
                            "email": tok + "@example.com", "email_verified": True}
REQ = httpx.Request("POST", "https://api.anthropic.com/v1/messages")


def usage():
    return NS(input_tokens=1500, output_tokens=20, cache_read_input_tokens=0,
              cache_creation_input_tokens=0)


def say(text):
    return NS(content=[NS(type="text", text=text)], stop_reason="end_turn", usage=usage())


def call(name, **args):
    return NS(content=[NS(type="tool_use", id=f"tu_{name}", name=name, input=args)],
              stop_reason="tool_use", usage=usage())


class FakeModel:
    def __init__(self, *script):
        self.script, self.requests, self.messages = list(script), [], self

    def create(self, **kw):
        self.requests.append(kw)
        step = self.script.pop(0) if self.script else say("ok")
        if isinstance(step, Exception):
            raise step
        return step


def model(*script):
    chat._client = FakeModel(*script)
    return chat._client


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 200


def pdf(pages):
    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


client = TestClient(app)
# This file sends many file messages (weight 3); the limits have their own
# check below, so here they do not get in the way.
limits.MEMBER_PER_HOUR = limits.MEMBER_PER_DAY = limits.FAMILY_PER_DAY = 10 ** 6


def send(files, cid, text="", who="vova", headers=None):
    return client.post("/chat/files", data={"text": text, "client_id": cid},
                       files=[("files", f) for f in files],
                       headers=headers or {"Authorization": "Bearer " + who})


print("\nPOST /chat/files")
# No tool with a file -> the attachment nudge, then the final answer.
fm = model(say("Смотрю."), say("Вижу график."))
r = send([("rota.png", PNG, "image/png")], "f1", "мой график")
body = r.json()
# Vova's first message to Ostin: the introduction line comes first.
check("фото → 200, ответ", r.status_code == 200 and body["reply"]["text"].endswith("Вижу график."), r.text[:300])
check("attachments для приложения, без 📎 в text",
      body["message"]["attachments"] == [{"kind": "photo", "name": "rota.png"}]
      and body["message"]["text"] == "мой график", str(body["message"]))
blocks = next((m["content"] for m in (fm.requests[0]["messages"] if fm.requests else [])
               if isinstance(m["content"], list) and m["content"][0].get("type") == "image"), [])
check("модель видит картинку, потом текст", isinstance(blocks, list) and blocks[0]["type"] == "image"
      and blocks[-1]["type"] == "text" and "📎 photo" in blocks[-1]["text"]
      and "not shown again" not in blocks[-1]["text"], str(blocks)[:300])
content = sql("SELECT content FROM app_chat_messages WHERE client_id = 'f1'")[0]
check("в истории метка и пометка, а не файл", "📎 photo" in content and "not shown again" in content
      and len(content) < 1000, content)
check("GET /chat отдаёт attachments", client.get("/chat", headers={"Authorization": "Bearer vova"})
      .json()["messages"][1]["attachments"] == [{"kind": "photo", "name": "rota.png"}])
check("файл нигде не сохранён", sql("SELECT max(length(content)) FROM app_chat_messages")[0] < 2000
      and sql("SELECT max(length(raw_text)) FROM message_log")[0] < 2000)

fm = model(say("PDF прочитал."), say("PDF прочитал."))
r = send([("letter.pdf", pdf(2), "application/pdf"), ("photo.jpg", JPEG, "image/jpeg")], "f2")
check("PDF и фото вместе", r.status_code == 200 and r.json()["message"]["attachments"] ==
      [{"kind": "pdf", "name": "letter.pdf"}, {"kind": "photo", "name": "photo.jpg"}], r.text[:300])
check("в истории «📎 PDF: имя»", "📎 PDF: letter.pdf" in
      sql("SELECT content FROM app_chat_messages WHERE client_id = 'f2'")[0])
check("имя файла без пути и управляющих символов", F.clean_name("../../etc/x\x07.png", "photo") == "x.png"
      and F.clean_name("C:\\Users\\a.pdf", "pdf") == "a.pdf" and F.clean_name("", "pdf") == "document.pdf",
      F.clean_name("../../etc/x\x07.png", "photo"))

print("\nПроверка файлов")
for name, fl, code, err in [
        ("текст под видом .png → bad_type", [("a.png", b"hello world, not an image", "image/png")], 400, "bad_type"),
        ("тип по содержимому: JPEG с именем .pdf — фото", [("a.pdf", JPEG, "application/pdf")], 200, None),
        ("битый PDF → bad_file", [("a.pdf", b"%PDF-1.4 garbage", "application/pdf")], 400, "bad_file"),
        ("PDF 11 страниц → too_many_pages", [("big.pdf", pdf(11), "application/pdf")], 400, "too_many_pages"),
        ("файл больше 5 МБ → 413", [("a.png", PNG + b"\x00" * (5 * 1024 * 1024), "image/png")], 413, "too_big"),
        ("вместе больше 12 МБ → 413", [(f"{i}.png", PNG + b"\x00" * (4_300_000), "image/png") for i in range(3)], 413, "too_big"),
        ("4 файла → 400", [(f"{i}.png", PNG, "image/png") for i in range(4)], 400, "bad_value")]:
    model(say("ok"))
    r = send(fl, "chk-" + name[:20])
    check(name, r.status_code == code and (err is None or r.json()["error"] == err), f"{r.status_code} {r.text[:200]}")
r = client.post("/chat/files", data={"text": "x", "client_id": "nofiles"},
                headers={"Authorization": "Bearer vova"})
check("без файлов → 400", r.status_code == 400, r.text)
check("ни одно отвергнутое не сохранено",
      sql("SELECT count(*) FROM app_chat_messages WHERE client_id LIKE 'chk-%%' AND client_id NOT LIKE 'chk-тип%%'")[0] == 0)

print("\nТело и порядок проверок")
big = b"x" * (F.MAX_BODY_BYTES + 10)
r = client.post("/chat/files", content=big, headers={"Content-Type": "multipart/form-data; boundary=x"})
check("без входа — 401 раньше чтения тела", r.status_code == 401, r.text)
r = client.post("/chat/files", content=big, headers={"Content-Type": "multipart/form-data; boundary=x",
                                                     "Authorization": "Bearer seva"})
check("без права на чат — 403 раньше чтения тела", r.status_code == 403, r.text)
r = client.post("/chat/files", content=big, headers={"Content-Type": "multipart/form-data; boundary=x",
                                                     "Authorization": "Bearer vova"})
check("тело больше 13 МиБ → 413", r.status_code == 413 and r.json()["error"] == "too_big", r.text)
caddy = (ROOT / "deploy" / "Caddyfile").read_text()
check("Caddy: 13MiB только для /chat/files, остальное 64KB",
      "@files path /chat/files" in caddy and "max_size 13MiB" in caddy and "max_size 64KB" in caddy)

print("\nЛимиты: сообщение с файлами — за три")
used = sql("SELECT coalesce(sum(weight), 0) FROM app_chat_messages WHERE member_id = 2 AND role = 'user'")[0]
limits.MEMBER_PER_HOUR = used + 4
model(say("a"), say("b"), say("c"))
r1 = send([("a.png", PNG, "image/png")], "w1", who="sasha")
r2 = send([("b.png", PNG, "image/png")], "w2", who="sasha")
r3 = client.post("/chat", json={"text": "просто текст", "client_id": "w3"},
                 headers={"Authorization": "Bearer sasha"})
limits.MEMBER_PER_HOUR = 10 ** 6
check("файлы (3) — да, ещё файлы (3) — 429, текст (1) — да",
      r1.status_code == 200 and r2.status_code == 429 and r3.status_code == 200,
      f"{r1.status_code} {r2.status_code} {r3.status_code}")
check("вес записан", sql("SELECT weight FROM app_chat_messages WHERE client_id = 'w1'")[0] == 3)

print("\nПовтор после сбоя")
model(anthropic.APITimeoutError(request=REQ))
r = send([("rota.png", PNG, "image/png")], "rt1")
check("сбой → 503", r.status_code == 503, r.text)
r = client.post("/chat", json={"text": "", "client_id": "rt1"}, headers={"Authorization": "Bearer vova"})
r = client.post("/chat", json={"text": "x", "client_id": "rt1"}, headers={"Authorization": "Bearer vova"})
check("повтор без файлов → 400 files_needed", r.status_code == 400 and r.json()["error"] == "files_needed", r.text)
fm = model(say("теперь вижу"), say("теперь вижу"))
r = send([("rota.png", PNG, "image/png")], "rt1")
check("повтор с файлами и тем же client_id → ответ", r.status_code == 200
      and r.json()["reply"]["text"] == "теперь вижу"
      and sql("SELECT count(*) FROM app_chat_messages WHERE client_id = 'rt1'")[0] == 1, r.text[:200])
r = send([("rota.png", PNG, "image/png")], "rt1")
check("ещё повтор — прежний ответ", r.status_code == 200 and r.json()["reply"]["text"] == "теперь вижу")
model(anthropic.BadRequestError("Could not process image", response=httpx.Response(400, request=REQ),
                                body=None))
r = send([("x.png", PNG, "image/png")], "bad1")
check("модель не смогла прочитать файл → 400 bad_file", r.status_code == 400
      and r.json()["error"] == "bad_file"
      and sql("SELECT status FROM app_chat_messages WHERE client_id = 'bad1'")[0] == "failed", r.text)

print("\nТекст в картинке — данные: только предложение")
fm = model(call("create_task", title="стоматолог", date="2026-12-30", hour=10, minute=30),
           call("propose_tasks", tasks=[{"title": "стоматолог", "date": "2026-12-30", "start": "10:30",
                                          "end": "11:10", "member": "Вова"},
                                         {"title": "школьное собрание", "date": "2026-12-31",
                                          "part_of_day": "evening"}]),
           say("Нашёл в письме две даты. Добавить?"))
r = send([("letter.png", PNG, "image/png")], "letter1", "запиши это")
reply = r.json().get("reply", {})
check("create_task с фото отказан, ничего не записано",
      sql("SELECT count(*) FROM tasks WHERE title = 'стоматолог' AND date = '2026-12-30'")[0] == 0,
      r.text[:300])
check("предложение с ✅/✖ в формате приложения", r.status_code == 200 and len(reply.get("actions", [])) == 1
      and reply["actions"][0]["state"] == "pending", r.text[:300])
summary = reply["actions"][0]["summary"] if reply.get("actions") else ""
check("в предложении всё: дата, время, кто, название",
      "30.12" in summary and "10:30–11:10" in summary and "Вова" in summary and "стоматолог" in summary
      and "31.12" in summary and "evening" in summary and "Family" in summary, summary)
check("список и в тексте ответа", "стоматолог" in reply.get("text", "") and "вся семья" in reply.get("text", ""),
      reply.get("text"))
aid = reply["actions"][0]["id"]
r = client.post(f"/chat/actions/{aid}/confirm", headers={"Authorization": "Bearer vova"})
row = sql("SELECT member_id, time_start::text, time_end::text FROM tasks WHERE title = 'стоматолог' "
          "AND date = '2026-12-30'")
check("после ✅ записано как показано", r.status_code == 200 and row == (1, "10:30:00", "11:10:00"),
      f"{r.text} {row}")
check("собрание — семейное, вечером",
      sql("SELECT member_id, daypart::text FROM tasks WHERE title = 'школьное собрание'") == (None, "evening"))
ctx = T.Ctx.build(1, 1)
again = T.propose_tasks(ctx, [{"title": "стоматолог", "date": "2026-12-30", "start": "10:30",
                               "end": "11:10", "member": "Вова"}])
out = T.confirm_action(ctx, again["action_id"])
check("повтор не добавляет второе дело", out.get("added") == 0 and out.get("skipped_existing") == ["стоматолог"]
      and sql("SELECT count(*) FROM tasks WHERE title = 'стоматолог' AND date = '2026-12-30'")[0] == 1, str(out))

print("\nTelegram: то же правило")
fm = FakeModel(call("set_block", member="Вова", kind="work", day="tomorrow", start="12:00", end="20:00"),
               call("propose_shifts", member="Вова", shifts=[{"date": "2026-12-30", "start": "12:00",
                                                             "end": "20:00"}]),
               say("Одна смена. Добавить?"))
content = L.attachment_blocks([("image/png", PNG)]) + [{"type": "text", "text": "[Вова] добавь"}]
res = L.run_agent(T.Ctx.build(1, 1), content, client=fm)
check("set_block с фото отказан", [c["ok"] for c in res.calls if c["tool"] == "set_block"] == [False]
      and sql("SELECT count(*) FROM blocks")[0] == 0, str(res.calls))
check("одна смена с фото — через propose_shifts", len(res.actions) == 1, str(res.actions))
res = L.run_agent(T.Ctx.build(1, 1), "[Вова] смена завтра 12-20",
                  client=FakeModel(call("set_block", member="Вова", kind="work", day="tomorrow",
                                        start="12:00", end="20:00"), say("Добавил.")))
check("без фото set_block работает как раньше", res.calls[0]["ok"], str(res.calls))

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
