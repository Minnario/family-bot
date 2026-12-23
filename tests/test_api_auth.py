#!/usr/bin/env python3
"""
HTTP API sign-in: Firebase token -> member, GET /me.

Token verification is replaced (_decode returns the claims we give it), so
no network. Issuer and email_verified checks still run for real.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_api_auth.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

url = fresh_db()

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import auth  # noqa: E402
from api.main import app  # noqa: E402

with psycopg.connect(url, autocommit=True) as c:
    c.execute("UPDATE members SET email = 'vova@example.com' WHERE name = 'Вова'")
    c.execute("UPDATE members SET email = 'seva@example.com' WHERE name = 'Сева'")
    c.execute("UPDATE members SET email = 'anna@example.com' WHERE name = 'Anna'")

failures = []


def check(name, ok, detail=""):
    print(f"  {'✓' if ok else '✗'} {name}" + ("" if ok else f": {detail}"))
    if not ok:
        failures.append(name)


TOKENS = {}


def token(name, **claims):
    base = {"iss": auth.ISSUER, "aud": auth.PROJECT_ID, "sub": "uid-" + name,
            "email": name + "@example.com", "email_verified": True}
    base.update(claims)
    TOKENS[name] = base
    return {"Authorization": "Bearer tok-" + name}


def fake_decode(tok):
    claims = TOKENS.get(tok[len("tok-"):])
    if claims is None:
        raise ValueError("bad signature")
    return dict(claims)


auth._decode = fake_decode
client = TestClient(app)


def accounts_count():
    with psycopg.connect(url) as c:
        return c.execute("SELECT count(*) FROM app_accounts").fetchone()[0]


print("\nAPI: вход")
r = client.get("/me", headers=token("vova", email="Vova@Example.com"))
check("валидный токен → 200", r.status_code == 200, f"{r.status_code} {r.text}")
body = r.json()
check("это Вова", body.get("member", {}).get("name") == "Вова", r.text)
check("семья своя", body.get("family", {}).get("name") == "Test Family", r.text)
names = [m["name"] for m in body.get("members", [])]
check("участники только своей семьи", names == ["Вова", "Саша", "Сева", "Глеб"], str(names))
check("аккаунт привязан", accounts_count() == 1)

# Same uid, email changed in Firebase: still Вова, found by uid.
TOKENS["vova"]["email"] = "new@example.com"
r = client.get("/me", headers={"Authorization": "Bearer tok-vova"})
check("повторный вход по uid", r.status_code == 200 and r.json()["member"]["name"] == "Вова",
      f"{r.status_code} {r.text}")
check("второй строки нет", accounts_count() == 1)

r = client.get("/me", headers=token("stranger"))
check("чужой email → 403 not_invited",
      r.status_code == 403 and r.json() == {"error": "not_invited"}, f"{r.status_code} {r.text}")

r = client.get("/me", headers=token("anna", email_verified=False))
check("неподтверждённый email → 403",
      r.status_code == 403 and r.json() == {"error": "email_not_verified"}, f"{r.status_code} {r.text}")

r = client.get("/me", headers=token("seva"))
check("без can_use_app → 403 no_app_access",
      r.status_code == 403 and r.json() == {"error": "no_app_access"}, f"{r.status_code} {r.text}")
check("ребёнок не привязан", accounts_count() == 1)

r = client.get("/me")
check("нет токена → 401", r.status_code == 401 and r.json() == {"error": "no_token"},
      f"{r.status_code} {r.text}")
r = client.get("/me", headers={"Authorization": "Bearer garbage"})
check("плохая подпись → 401", r.status_code == 401 and r.json() == {"error": "invalid_token"},
      f"{r.status_code} {r.text}")
r = client.get("/me", headers=token("anna2", iss="https://securetoken.google.com/other",
                                    email="anna@example.com"))
check("чужой проект (iss) → 401", r.status_code == 401, f"{r.status_code} {r.text}")

r = client.get("/me", headers=token("anna"))
check("другая семья видит только себя",
      r.status_code == 200 and [m["name"] for m in r.json()["members"]] == ["Anna"],
      f"{r.status_code} {r.text}")

try:
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("UPDATE members SET email = 'ANNA@example.com' WHERE name = 'Саша'")
    check("email уникален во всех семьях", False, "дубль записался")
except psycopg.errors.UniqueViolation:
    check("email уникален во всех семьях", True)

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
