#!/usr/bin/env python3
"""
Pass file of the paid eval (docs/eval-savings.md, 2): one full run per
version, not one on the Mac and the same again on the server.

tests/agent_eval.py writes a record here after a successful run: the hash
of everything the agent's answers depend on, model, effort, result, date,
cost. /deploy-agent asks before it starts:

    python3 tests/eval_pass.py check      what the deploy needs (see below)
    python3 tests/eval_pass.py deployed   after a deploy: remember this hash
    python3 tests/eval_pass.py hash       just the hash

`check` prints one line and exits with:
    0  pass       a passing run exists for this hash, model and effort
    0  unchanged  the agent part did not change since the last deploy
    1  needed     run what docs/eval-savings.md, 3 asks, locally, once
    2  full due   5 deploys changed the agent since the last full run
                  (all cases, 3 runs): say so, give the estimate, ask

The file itself is not in git (.eval_pass.json): it is this Mac's memory.
"""

import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).parent.parent
FILE = ROOT / ".eval_pass.json"
# A full run every this many deploys that changed the agent.
FULL_EVERY = 5

# What the answers depend on: the agent (prompt and tool texts are in
# app/agent), what it imports from app/, the app chat path the eval also
# drives, the schema, and the cases themselves.
PARTS = ["app/agent", "app/db.py", "app/handle.py", "app/api/chat.py", "app/api/chatdb.py",
         "app/api/files.py", "app/api/limits.py", "db/schema.sql",
         "tests/agent_eval.py", "tests/fixtures"]
SKIP = {"__pycache__", "cost.py"}      # cost.py only reports, it changes no answer


def files() -> List[Path]:
    out = []
    for part in PARTS:
        p = ROOT / part
        if p.is_file():
            out.append(p)
        elif p.is_dir():
            out += [f for f in p.rglob("*") if f.is_file()
                    and not SKIP.intersection(f.relative_to(ROOT).parts)
                    and f.suffix != ".pyc"]
    return sorted(out)


def agent_hash() -> str:
    h = hashlib.sha256()
    for f in files():
        h.update(str(f.relative_to(ROOT)).encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()[:16]


def load() -> Dict[str, Any]:
    if FILE.exists():
        return json.loads(FILE.read_text(encoding="utf-8"))
    return {"passes": [], "deployed_hash": None, "deploys_since_full": 0, "case_costs": {}}


def save(data: Dict[str, Any]) -> None:
    FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def model_effort() -> Dict[str, str]:
    return {"model": os.environ.get("AGENT_MODEL", "claude-sonnet-5-5"),
            "effort": os.environ.get("AGENT_EFFORT", "medium")}


def record_pass(rec: Dict[str, Any]) -> None:
    data = load()
    rec = {"hash": agent_hash(), "date": datetime.now().strftime("%Y-%m-%d %H:%M"), **rec}
    data["passes"] = (data["passes"] + [rec])[-50:]
    if rec.get("full"):
        data["deploys_since_full"] = 0
    save(data)


def record_costs(costs: Dict[int, float]) -> None:
    """Last real cost of one run of each case: the estimate of the next run."""
    data = load()
    data.setdefault("case_costs", {}).update({str(k): round(v, 5) for k, v in costs.items()})
    save(data)


def case_cost(n: int) -> Optional[float]:
    return load().get("case_costs", {}).get(str(n))


def check() -> int:
    data, h, me = load(), agent_hash(), model_effort()
    if data.get("deploys_since_full", 0) >= FULL_EVERY:
        print(f"full due: {data['deploys_since_full']} deploys changed the agent since the "
              f"last full run (all cases, --runs 3)")
        return 2
    hit = [p for p in data["passes"] if p["hash"] == h
           and p.get("model") == me["model"] and p.get("effort") == me["effort"]]
    if hit:
        p = hit[-1]
        print(f"pass: {p['result']} on {p['date']} ({p.get('scope', '')}), ${p.get('cost', 0):.2f}")
        return 0
    if data.get("deployed_hash") == h:
        print("unchanged: the agent part is the same as at the last deploy")
        return 0
    print(f"needed: no passing run for hash {h} ({me['model']}, effort {me['effort']})")
    return 1


def deployed() -> None:
    data, h = load(), agent_hash()
    if data.get("deployed_hash") != h:
        data["deploys_since_full"] = data.get("deploys_since_full", 0) + 1
    data["deployed_hash"] = h
    save(data)
    print(f"deployed {h}; deploys since the last full run: {data['deploys_since_full']}")


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    if cmd == "hash":
        print(agent_hash())
    elif cmd == "deployed":
        deployed()
    else:
        sys.exit(check())
