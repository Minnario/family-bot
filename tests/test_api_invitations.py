#!/usr/bin/env python3
"""
Invitations (docs/app-signup.md, part B, points 1–6): send, cancel,
preview, accept; the letter through a fake mailer; who may enter by an
address alone. Token check replaced, no network, no letters sent.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_api_invitations.py
"""

import io
import logging
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

url = fresh_db()

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import mailer  # noqa: E402
from api import auth, invitations  # noqa: E402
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


# Accounts: token -> (email, verified). uid = "uid-" + token.
ACCOUNTS = {
    "vova": ("vova@example.com", True),         # owner of family 1
    "anna": ("anna@example.com", True),         # owner of family 2
    "sasha": ("sasha@example.com", True),       # family 1, not an admin
    "new": ("saul@example.com", False),         # invited, not verified yet
    "google": ("saul.other@gmail.com", True),   # the same person with another address
    "google-unv": ("saul.third@gmail.com", False),
    "stranger": ("typo@example.com", True),     # owns a mistyped address
    "gran": ("gran@example.com", True),
}


def decode(tok):
    email, verified = ACCOUNTS[tok]
    return {"iss": auth.ISSUER, "sub": "uid-" + tok, "email": email, "email_verified": verified}


auth._decode = decode
for name, mail in [("Вова", "vova"), ("Саша", "sasha"), ("Anna", "anna")]:
    sql("UPDATE members SET email = %s WHERE name = %s", (mail + "@example.com", name))
sql("UPDATE members SET can_use_app = TRUE, can_edit_tasks = TRUE WHERE name = 'Саша'")
sql("INSERT INTO app_settings (member_id, language) VALUES (1, 'ru')")
client = TestClient(app)
# As behind Caddy: the peer is 127.0.0.1, the caller's address in X-Forwarded-For.
proxied = TestClient(app, client=("127.0.0.1", 50000))


def h(who):
    return {"Authorization": "Bearer " + who}


sent = []
fail_next = []


def fake_post(payload):
    if fail_next:
        fail_next.pop()
        raise mailer.MailError("resend answered 500")
    sent.append(payload)


mailer._post = fake_post
logbuf = io.StringIO()
handler = logging.StreamHandler(logbuf)
logging.getLogger().addHandler(handler)
logging.getLogger().setLevel(logging.INFO)


def token_of(letter):
    return re.search(r"#([A-Za-z0-9_\-]+)", letter["text"]).group(1)


def add(name, kind="adult", who="vova", **kw):
    r = client.post("/family/members", json={"name": name, "kind": kind, **kw}, headers=h(who))
    assert r.status_code == 200, r.text
    return r.json()["id"]


def invite(mid, email, who="vova"):
    return client.post(f"/family/members/{mid}/invitation", json={"email": email}, headers=h(who))


def preview(token, ip="1.2.3.4"):
    return proxied.post("/invitations/preview", json={"token": token},
                        headers={"X-Forwarded-For": "6.6.6.6, " + ip})


def accept(who, body):
    return client.post("/invitations/accept", json=body, headers=h(who))


def count(q, args=()):
    return sql(q, args)[0]


# ------------------------------------------------------------------
print("\nВписанный адрес сам по себе семью не открывает")
SAUL = add("Саул", email="typo@example.com")
r = client.get("/me", headers=h("stranger"))
check("владелец адреса с опечаткой не входит (403 not_invited)",
      r.status_code == 403 and r.json()["error"] == "not_invited", r.text)
r = client.get("/account", headers=h("stranger"))
check("для него state no_family, без приглашения", r.json().get("state") == "no_family"
      and "invitation" not in r.json(), r.text)
check("и вход не записан", count("SELECT count(*) FROM app_accounts WHERE member_id = %s", (SAUL,)) == 0)
check("но семью с этим адресом создать нельзя (адрес занят)",
      r.json().get("can_create_family") is False, r.text)
os.environ.update(APP_SIGNUP="list", APP_SIGNUP_LIST="typo@example.com")
r = client.post("/family", json={"name": "Typo", "my_name": "Ty", "timezone": "Europe/Dublin"},
                headers=h("stranger"))
check("POST /family → 409 email_taken, не 500 и не чужая семья", r.status_code == 409
      and r.json()["error"] == "email_taken", r.text)
os.environ.pop("APP_SIGNUP"); os.environ.pop("APP_SIGNUP_LIST")
check("прежние адреса семьи входят как раньше",
      client.get("/me", headers=h("sasha")).status_code == 200)

# ------------------------------------------------------------------
print("\nПочта выключена")
r = invite(SAUL, "saul@example.com")
check("без ключа → 503 mail_off", r.status_code == 503 and r.json()["error"] == "mail_off", r.text)
check("приглашение не создано, адрес не изменён",
      count("SELECT count(*) FROM invitations") == 0
      and sql("SELECT email FROM members WHERE id = %s", (SAUL,))[0] == "typo@example.com")

os.environ["RESEND_API_KEY"] = "test-key"

# ------------------------------------------------------------------
print("\nОтправка")
r = invite(SAUL, "saul@example.com")
body = r.json()
check("взрослому → 200, участник с приглашением", r.status_code == 200
      and body["invitation"]["status"] == "pending" and body["invitation"]["email"] == "saul@example.com"
      and body["joined"] is False and body["can_use_app"] is True, r.text)
check("одно письмо на этот адрес", len(sent) == 1 and sent[0]["to"] == ["saul@example.com"], sent)
TOKEN1 = token_of(sent[0])
check("письмо на языке пригласившего (ru), ссылка с токеном после #",
      "приглашает" in sent[0]["subject"] and f"join.ostinai.com/#{TOKEN1}" in sent[0]["text"]
      and "<img" not in sent[0]["html"], sent[0]["subject"])
check("в базе только хеш токена", count("SELECT count(*) FROM invitations WHERE token_hash = %s",
                                       (invitations.token_hash(TOKEN1),)) == 1
      and count("SELECT count(*) FROM invitations WHERE token_hash = %s", (TOKEN1,)) == 0)
check("токена нет в журнале", TOKEN1 not in logbuf.getvalue())

r = invite(SAUL, "saul@example.com")
TOKEN2 = token_of(sent[-1])
check("повтор: новое письмо, старое приглашение отменено", r.status_code == 200 and len(sent) == 2
      and TOKEN2 != TOKEN1 and count("SELECT count(*) FROM invitations WHERE cancelled_at IS NULL "
                                     "AND used_at IS NULL") == 1)
check("старая ссылка больше не работает", preview(TOKEN1).status_code == 404)

KID = add("Малыш", kind="child")
r = invite(KID, "kid@example.com")
check("ребёнку → 400 bad_value kind", r.status_code == 400 and r.json() == {
    "error": "bad_value", "field": "kind"}, r.text)
r = invite(SAUL, "anna@example.com")
check("адрес из другой семьи → 409 email_taken, ничего не перенесено",
      r.status_code == 409 and r.json()["error"] == "email_taken"
      and sql("SELECT family_id FROM members WHERE email = 'anna@example.com'")[0] == 2, r.text)
r = invite(2, "sasha.new@example.com")
check("уже вошедшему → 409 already_joined", r.status_code == 409
      and r.json()["error"] == "already_joined", r.text)
r = invite(SAUL, "x@example.com", who="sasha")
check("не админ → 403", r.status_code == 403, r.text)
r = invite(SAUL, "x@example.com", who="anna")
check("админ другой семьи → 404", r.status_code == 404, r.text)
r = invite(SAUL, "not-an-email")
check("плохой адрес → 400 bad_value email", r.status_code == 400
      and r.json().get("field") == "email", r.text)

GRAN = add("Бабушка")
fail_next.append(1)
r = invite(GRAN, "gran@example.com")
check("письмо не ушло → 503 mail_failed, ничего не осталось", r.status_code == 503
      and r.json()["error"] == "mail_failed"
      and count("SELECT count(*) FROM invitations WHERE member_id = %s", (GRAN,)) == 0
      and sql("SELECT email FROM members WHERE id = %s", (GRAN,))[0] is None, r.text)

# ------------------------------------------------------------------
print("\nGET /family")
fam = {m["id"]: m for m in client.get("/family", headers=h("vova")).json()["members"]}
check("админ видит приглашение и joined", fam[SAUL]["invitation"]["status"] == "pending"
      and fam[SAUL]["joined"] is False and fam[2]["joined"] is True, fam[SAUL])
fam_s = {m["id"]: m for m in client.get("/family", headers=h("sasha")).json()["members"]}
check("не админ не видит приглашение (адрес)", fam_s[SAUL]["invitation"] is None
      and "email" not in fam_s[SAUL], fam_s[SAUL])
sql("UPDATE invitations SET expires_at = NOW() - INTERVAL '1 minute' WHERE member_id = %s "
    "AND cancelled_at IS NULL", (SAUL,))
fam = {m["id"]: m for m in client.get("/family", headers=h("vova")).json()["members"]}
check("истёкшее → status expired", fam[SAUL]["invitation"]["status"] == "expired", fam[SAUL])
check("истёкшее не открывается", preview(TOKEN2).status_code == 404)
sql("UPDATE invitations SET expires_at = NOW() + INTERVAL '7 days' WHERE member_id = %s "
    "AND cancelled_at IS NULL", (SAUL,))

# ------------------------------------------------------------------
print("\nПросмотр без входа")
r = preview(TOKEN2)
REL = sql("SELECT role::text FROM members WHERE id = %s", (SAUL,))[0]
check("верный токен → семья, кто, кого, адрес, has_account", r.status_code == 200 and r.json() == {
    "family_name": "Test Family", "inviter_name": "Вова", "member_name": "Саул",
    "email": "saul@example.com", "relation": REL, "is_admin": False,
    "has_account": False}, r.text)
bad = [preview("x" * 43), preview(TOKEN1), client.post("/invitations/preview", json={"token": 5}),
       client.post("/invitations/preview", json={})]
check("любой плохой токен → один и тот же 404 bad_invitation",
      all(b.status_code == 404 and b.json() == {"error": "bad_invitation"} for b in bad),
      [b.text for b in bad])
for _ in range(invitations.PREVIEWS_PER_HOUR):
    last = preview("y" * 43, ip="9.9.9.9")
r = preview(TOKEN2, ip="9.9.9.9")
check("больше 20 в час с одного адреса → 429", r.status_code == 429
      and r.json()["error"] == "rate_limited", r.text)
check("другой адрес не задет", preview(TOKEN2, ip="8.8.8.8").status_code == 200)
n0 = sql("SELECT count(*) FROM invitation_previews WHERE ip = 'testclient'")[0]
r = client.post("/invitations/preview", json={"token": TOKEN2},
                headers={"X-Forwarded-For": "8.8.8.8"})
check("без прокси X-Forwarded-For не верим: считается адрес соединения",
      sql("SELECT count(*) FROM invitation_previews WHERE ip = 'testclient'")[0] == n0 + 1, r.text)

# ------------------------------------------------------------------
print("\nПриглашённый входит")
r = client.get("/account", headers=h("google"))
check("чужой адрес без приглашения: no_family", r.json()["state"] == "no_family", r.text)
r = accept("google-unv", {"token": TOKEN2})
check("другой адрес, не подтверждён → 403 email_not_verified", r.status_code == 403
      and r.json()["error"] == "email_not_verified", r.text)
r = client.get("/me", headers=h("new"))
check("до принятия неподтверждённый не входит", r.status_code == 403, r.text)
r = accept("new", {"token": TOKEN2})
check("тот же адрес, Firebase «не подтверждён» → 200, ответ как /me",
      r.status_code == 200 and r.json()["member"]["id"] == SAUL, r.text)
r = client.get("/me", headers=h("new"))
check("потом /me работает без подтверждения Firebase", r.status_code == 200, r.text)
check("и /today тоже", client.get("/today", headers=h("new")).status_code == 200)
r = accept("new", {"token": TOKEN2})
check("повтор тем же аккаунтом → тот же ответ", r.status_code == 200
      and r.json()["member"]["id"] == SAUL, r.text)
r = accept("google", {"token": TOKEN2})
check("второй аккаунт с тем же токеном → 404", r.status_code == 404, r.text)
check("приглашение использовано, в семье joined",
      {m["id"]: m for m in client.get("/family", headers=h("vova")).json()["members"]}[SAUL]
      ["joined"] is True)
check("человека не создали", count("SELECT count(*) FROM members WHERE name = 'Саул'") == 1)
check("токена нет в журнале и после входа", TOKEN2 not in logbuf.getvalue())

# Another address (Google), verified: allowed, admins see which.
TOM = add("Том")
invite(TOM, "tom@example.com")
TT = token_of(sent[-1])
ACCOUNTS["tom-google"] = ("tom.private@gmail.com", True)
r = accept("tom-google", {"token": TT})
check("другой подтверждённый адрес → 200", r.status_code == 200
      and r.json()["member"]["id"] == TOM, r.text)
fam = {m["id"]: m for m in client.get("/family", headers=h("vova")).json()["members"]}
check("админ видит, с каким адресом вошёл", fam[TOM]["joined_email"] == "tom.private@gmail.com"
      and fam[TOM]["email"] == "tom@example.com", fam[TOM])

# {} for an invited, verified address (signed up in the app, skipped the letter).
add("Бабуля")
GRAN2 = sql("SELECT id FROM members WHERE name = 'Бабуля'")[0]
invite(GRAN, "gran@example.com")
r = client.get("/account", headers=h("gran"))
check("GET /account: invited + семья, кто пригласил, кого", r.json()["state"] == "invited"
      and r.json()["invitation"] == {"family_name": "Test Family", "inviter_name": "Вова",
                                     "member_name": "Бабушка"}
      and r.json()["can_create_family"] is False, r.text)
check("до принятия /me → 403", client.get("/me", headers=h("gran")).status_code == 403)
r = accept("gran", {})
check("{} → 200, вошла в своего участника", r.status_code == 200
      and r.json()["member"]["id"] == GRAN, r.text)
r = accept("new", {})
check("{} уже вошедшим аккаунтом без подтверждения → его /me", r.status_code == 200
      and r.json()["member"]["id"] == SAUL, r.text)
r = accept("stranger", {})
check("{} без приглашения → 404 bad_invitation", r.status_code == 404, r.text)

# An account already in a family cannot join another.
invite(GRAN2, "sasha2@example.com")
ST = token_of(sent[-1])
r = accept("sasha", {"token": ST})
check("аккаунт уже в семье → 409 already_joined", r.status_code == 409
      and r.json()["error"] == "already_joined", r.text)

# ------------------------------------------------------------------
print("\nОтмена")
r = client.delete(f"/family/members/{GRAN2}/invitation", headers=h("vova"))
check("DELETE → участник без приглашения", r.status_code == 200 and r.json()["invitation"] is None,
      r.text)
check("ссылка больше не работает", preview(ST, ip="7.7.7.7").status_code == 404)
invite(GRAN2, "granny@example.com")
T3 = token_of(sent[-1])
client.patch(f"/family/members/{GRAN2}", json={"email": "other@example.com"}, headers=h("vova"))
check("смена адреса отменяет приглашение", preview(T3, ip="7.7.7.7").status_code == 404)
invite(GRAN2, "granny@example.com")
T4 = token_of(sent[-1])
client.patch(f"/family/members/{GRAN2}", json={"can_use_app": False}, headers=h("vova"))
check("снятый доступ отменяет приглашение", preview(T4, ip="7.7.7.7").status_code == 404)
client.patch(f"/family/members/{GRAN2}", json={"can_use_app": True}, headers=h("vova"))
invite(GRAN2, "granny@example.com")
T5 = token_of(sent[-1])
client.delete(f"/family/members/{GRAN2}", headers=h("vova"))
check("удаление участника отменяет приглашение", preview(T5, ip="7.7.7.7").status_code == 404)

# ------------------------------------------------------------------
print("\nЛимит")
sql("UPDATE invitations SET created_at = NOW() WHERE family_id = 1")
n = count("SELECT count(*) FROM invitations WHERE family_id = 1")
sql("""INSERT INTO invitations (family_id, member_id, email, token_hash, expires_at, cancelled_at)
       SELECT 1, %s, 'x@example.com', md5(random()::text || g), NOW(), NOW()
         FROM generate_series(1, %s) g""", (TOM, max(0, invitations.PER_FAMILY_PER_DAY - n)))
LAST = add("Последний")
r = invite(LAST, "last@example.com")
check("11-е за сутки → 429 invite_limit с retry_after", r.status_code == 429
      and r.json()["error"] == "invite_limit" and r.json()["retry_after"] > 0, r.text)
r = invite(LAST, "last@example.com", who="anna")
check("лимит одной семьи не мешает другой (404 тут — чужой участник)", r.status_code == 404)

logging.getLogger().removeHandler(handler)
print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
