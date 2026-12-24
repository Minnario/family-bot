#!/usr/bin/env python3
"""
A local stand-in for join.ostinai.com: serves web/join with the same
Content-Security-Policy as deploy/Caddyfile (connect-src pointed at
itself), a config.js aimed at itself, and fakes of the two API routes
and of the Firebase Auth REST calls. No network, no real accounts.

    python3 tests/join_fake.py 8765
    open http://127.0.0.1:8765/#aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa   (new account)
    open http://127.0.0.1:8765/#bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb   (has an account)
    open http://127.0.0.1:8765/#cccccccccccccccccccccccccccccccccccccccccc    (bad invitation)

The existing account's password is "Secret-1!". Every request is printed,
so a check can see what the page sent.
"""

import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).parent.parent / "web" / "join"
CADDY = (Path(__file__).parent.parent / "deploy" / "Caddyfile").read_text()
CSP = re.search(r'Content-Security-Policy "([^"]+)"', CADDY).group(1)
CSP = re.sub(r"connect-src [^;]+", "connect-src 'self'", CSP)

NEW, OLD = "a" * 43, "b" * 43
PREVIEW = {
    NEW: {"family_name": "Sotnikov <b>Family</b>", "inviter_name": "Vova", "member_name": "Sasha",
          "email": "sasha@example.com", "relation": "partner", "is_admin": True,
          "has_account": False},
    OLD: {"family_name": "Sotnikov Family", "inviter_name": "Vova", "member_name": "Gran",
          "email": "gran@example.com", "relation": "grandparent", "is_admin": False,
          "has_account": True},
}
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".png": "image/png"}
LOG = []


class Fake(BaseHTTPRequestHandler):
    def _send(self, status, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0]
        name = "index.html" if path == "/" else path.lstrip("/")
        if name == "config.js":
            base = f"http://{self.headers['Host']}"
            body = ("var OSTIN_CONFIG = " + json.dumps({
                "apiBase": base, "firebaseApiKey": "fake-key", "authBase": base,
                "openAppUrl": "ostin://"}) + ";").encode()
            return self._send(200, body, TYPES[".js"])
        f = ROOT / name
        if "/" in name or not f.is_file() or name.startswith("config"):
            return self._send(404, b"not found", "text/plain")
        self._send(200, f.read_bytes(), TYPES.get(f.suffix, "application/octet-stream"))

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        path = self.path.split("?")[0]
        LOG.append((path, body, self.headers.get("Authorization")))
        print("POST", path, json.dumps(body), self.headers.get("Authorization"), flush=True)
        if path == "/invitations/preview":
            p = PREVIEW.get(body.get("token"))
            return self._send(200, p) if p else self._send(404, {"error": "bad_invitation"})
        if path == "/invitations/accept":
            ok = body.get("token") in PREVIEW and (self.headers.get("Authorization") or "") \
                .startswith("Bearer fake-id-")
            return self._send(200, {"member": {"id": 1}}) if ok else \
                self._send(404, {"error": "bad_invitation"})
        if path == "/v1/accounts:signUp":
            if body.get("email") == PREVIEW[OLD]["email"]:
                return self._send(400, {"error": {"message": "EMAIL_EXISTS"}})
            return self._send(200, {"idToken": "fake-id-new"})
        if path == "/v1/accounts:signInWithPassword":
            if body.get("password") == "Secret-1!":
                return self._send(200, {"idToken": "fake-id-old"})
            return self._send(400, {"error": {"message": "INVALID_LOGIN_CREDENTIALS"}})
        if path == "/v1/accounts:sendOobCode":
            return self._send(200, {"email": body.get("email")})
        self._send(404, {"error": "not_found"})

    def log_message(self, *args):
        pass


def serve(port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Fake)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    print(f"http://127.0.0.1:{port}/#{NEW}", flush=True)
    serve(port).serve_forever()
