#!/usr/bin/env python3
"""
The join page (web/join, night 24.12 step 3) without a browser:
  * nothing inline (the CSP allows only our files), no foreign scripts;
  * every text in all six languages;
  * the app's password rules, language choice, token check (node);
  * the Caddy block: strict CSP; the API: CORS only for join.ostinai.com
    and only the two invitation routes.

    python3 tests/test_join_page.py
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
JOIN = ROOT / "web" / "join"
sys.path.insert(0, str(ROOT / "app"))
# No database here: a request that reached one would fail, not touch .env's.
os.environ["DATABASE_URL"] = "postgresql://127.0.0.1:1/no_database_test"

failures = []


def check(name, ok, detail=""):
    print(f"  {'✓' if ok else '✗'} {name}" + ("" if ok else f": {detail}"))
    if not ok:
        failures.append(name)


print("The page:")
html = (JOIN / "index.html").read_text(encoding="utf-8")
scripts = re.findall(r"<script([^>]*)>(.*?)</script>", html, re.S)
check("every script is a file of ours, empty body",
      scripts and all(re.search(r'src="[a-z0-9.]+\.js"', a) and not b.strip()
                      for a, b in scripts), str(scripts))
check("no style attribute, no <style>", "style=" not in html and "<style" not in html)
check("no on…= handlers", not re.search(r"\son[a-z]+\s*=", html))
check("no other origin in the page", not re.search(r"(src|href)=\"(https?:)?//", html))
js = (JOIN / "join.js").read_text(encoding="utf-8")
check("join.js: no innerHTML, no eval", "innerHTML" not in js and "eval(" not in js
      and "new Function" not in js)
check("config.js not in git, the example is",
      "web/join/config.js" in (ROOT / ".gitignore").read_text() and
      (JOIN / "config.example.js").is_file())

caddy = (ROOT / "deploy" / "Caddyfile").read_text()
block = caddy[caddy.index("join.ostinai.com {"):]
csp = re.search(r'Content-Security-Policy "([^"]+)"', block).group(1)
check("CSP: own scripts only, nothing inline, no frames",
      "script-src 'self'" in csp and "unsafe" not in csp and "default-src 'none'" in csp
      and "frame-ancestors 'none'" in csp, csp)
check("CSP: talks only to the API and Firebase Auth",
      re.search(r"connect-src ([^;]+)", csp).group(1).split() ==
      ["https://api.ostinai.com", "https://identitytoolkit.googleapis.com"], csp)

node = shutil.which("node")
if node is None:
    print("  ⚠ node not found: the script checks are skipped")
else:
    print("\nThe script (node):")
    prog = r"""
const T = require(process.argv[1] + '/i18n.js');
const J = require(process.argv[1] + '/join.js');
const keys = l => Object.keys(T[l]).sort().join(',');
const rel = l => Object.keys(T[l].relations).sort().join(',');
console.log(JSON.stringify({
  langs: Object.keys(T),
  sameKeys: Object.keys(T).every(l => keys(l) === keys('en') && rel(l) === rel('en')),
  empty: Object.keys(T).filter(l => Object.values(T[l]).some(v => v === '')),
  en: Object.keys(T.en),
  rules: ['Aa1!aaaa', 'aaaaaaa', 'AAAA1111!', 'Пароль1!', 'Ab1 cdefg', 'Ab1!'].map(J.passwordChecks),
  lang: [J.pickLanguage(['de-AT', 'en']), J.pickLanguage(['pl', 'uk-UA']),
         J.pickLanguage(['pl']), J.pickLanguage([])],
  token: [J.tokenFromHash('#' + 'a'.repeat(43)), J.tokenFromHash('#<script>'),
          J.tokenFromHash('#short')],
  fill: J.fill('{a} and {b}', {a: '<b>x</b>'}),
  fb: ['EMAIL_EXISTS', 'WEAK_PASSWORD : Password should be at least 6 characters',
       'INVALID_LOGIN_CREDENTIALS', 'TOO_MANY_ATTEMPTS_TRY_LATER', 'X'].map(J.firebaseError)
}));
"""
    out = subprocess.run([node, "-e", prog, str(JOIN)], capture_output=True, text=True)
    if out.returncode != 0:
        check("node runs the script", False, out.stderr[-500:])
    else:
        r = json.loads(out.stdout)
        check("six languages", r["langs"] == ["en", "ru", "uk", "fr", "es", "de"], r["langs"])
        check("the same keys in every language", r["sameKeys"])
        check("no empty text", r["empty"] == [], r["empty"])
        used = set(re.findall(r'data-t="(\w+)"', html)) | set(re.findall(r'"(\w+)"', js))
        missing = [k for k in re.findall(r'data-t="(\w+)"', html) if k not in r["en"]]
        check("every data-t key exists", not missing, missing)
        said = set(re.findall(r'say\([^,]+, (?:[^"]*\? )?"(\w+)"', js)) | \
            set(re.findall(r'(?:bad|setError)\("(\w+)"', js))
        check("every text key the script uses exists",
              said and not [k for k in said if k not in r["en"]], said)
        want = [{"length": True, "lower": True, "upper": True, "digit": True, "symbol": True},
                {"length": False, "lower": True, "upper": False, "digit": False, "symbol": False},
                {"length": True, "lower": False, "upper": True, "digit": True, "symbol": True},
                {"length": True, "lower": True, "upper": True, "digit": True, "symbol": True},
                {"length": True, "lower": True, "upper": True, "digit": True, "symbol": False},
                {"length": False, "lower": True, "upper": True, "digit": True, "symbol": True}]
        check("password rules as in the app (8, lower, upper, digit, symbol; Cyrillic too)",
              r["rules"] == want, r["rules"])
        check("language from the browser, English otherwise",
              r["lang"] == ["de", "uk", "en", "en"], r["lang"])
        check("only a token-shaped hash is taken", r["token"] == ["a" * 43, "", ""], r["token"])
        check("fill() leaves markup as text (shown with textContent)",
              r["fill"] == "<b>x</b> and {b}", r["fill"])
        check("Firebase errors -> texts",
              r["fb"] == ["emailExists", "weakPassword", "wrongPassword", "tooMany", "generic"],
              r["fb"])

print("\nCORS on the API:")
from fastapi.testclient import TestClient  # noqa: E402
from api.main import JOIN_ORIGIN, app  # noqa: E402

client = TestClient(app)
pre = {"Origin": JOIN_ORIGIN, "Access-Control-Request-Method": "POST",
       "Access-Control-Request-Headers": "authorization, content-type"}
r = client.options("/invitations/accept", headers=pre)
check("preflight from the join page: allowed, POST, the two headers",
      r.status_code == 204 and r.headers.get("access-control-allow-origin") == JOIN_ORIGIN
      and r.headers.get("access-control-allow-methods") == "POST"
      and "authorization" in r.headers.get("access-control-allow-headers", ""), dict(r.headers))
r = client.options("/invitations/accept", headers={**pre, "Origin": "https://evil.example"})
check("preflight from another site: no CORS",
      "access-control-allow-origin" not in r.headers, dict(r.headers))
r = client.options("/me", headers=pre)
check("preflight for another route: no CORS", "access-control-allow-origin" not in r.headers)
r = client.post("/invitations/accept", json={}, headers={"Origin": JOIN_ORIGIN})
check("the answer carries the origin (an error too)",
      r.status_code == 401 and r.headers.get("access-control-allow-origin") == JOIN_ORIGIN,
      dict(r.headers))
r = client.get("/health", headers={"Origin": JOIN_ORIGIN})
check("other routes: no CORS even for the join page",
      "access-control-allow-origin" not in r.headers)

print()
if failures:
    print(f"ПРОВАЛ: {len(failures)}")
    sys.exit(1)
print("ВСЁ ПРОШЛО")
