#!/usr/bin/env python3
"""
HTTP API: GET /health answers {"ok": true}. No network, no database.

Run:
    python3 tests/test_api_health.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "app"))
from fastapi.testclient import TestClient  # noqa: E402

from api.main import app  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(f"  {'✓' if ok else '✗'} {name}" + ("" if ok else f": {detail}"))
    if not ok:
        failures.append(name)


print("\nAPI /health")
client = TestClient(app)
r = client.get("/health")
check("код 200", r.status_code == 200, str(r.status_code))
check('тело {"ok": true}', r.json() == {"ok": True}, r.text)
check("документация закрыта", client.get("/docs").status_code == 404)

print(f"\n{'ПРОВАЛЕНО ' + str(len(failures)) if failures else 'ВСЁ ПРОШЛО'}")
sys.exit(1 if failures else 0)
