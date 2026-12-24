#!/usr/bin/env python3
"""
Что именно уходит в API — через настоящую библиотеку anthropic.

Сеть подменена на уровне HTTP: SDK собирает настоящий запрос, а ответ
приходит заготовленный. Ловит то, чего не видно с поддельной моделью:
аргумент, которого нет в этой версии SDK (так 13.12 нашлось, что
в SDK 2.x у create() больше нет temperature), поле не на своём месте,
блок размышлений, который не возвращается обратно.

    TEST_DATABASE_URL=postgresql://.../familybot_test python3 tests/test_sdk_requests.py
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from testdb import fresh_db  # noqa: E402

fresh_db()

import anthropic  # noqa: E402
try:                     # SDK 2.x ходит в сеть через httpx2, старые — через httpx
    import httpx2 as httpx  # noqa: E402
except ImportError:
    import httpx  # noqa: E402

from agent import loop as L  # noqa: E402
from agent import tools as T  # noqa: E402
import parser as P  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'✓' if cond else '✗'} {name}" + ("" if cond else f"\n      {detail}"))
    if not cond:
        failures.append(name)


def message(content, stop):
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": "m",
            "content": content, "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 5,
                      "cache_read_input_tokens": 3, "cache_creation_input_tokens": 0}}


def client_with(*answers):
    sent = []
    queue = list(answers)

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=queue.pop(0))

    c = anthropic.Anthropic(api_key="test", max_retries=0,
                            http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    return c, sent


print(f"\nSDK anthropic {anthropic.__version__}")

print("\nСтарый разбор (Haiku 4.5)")
c, sent = client_with(message([{"type": "tool_use", "id": "t1", "name": "parse_message",
                                "input": {"title": "теннис"}}], "tool_use"))
out = P.parse("Севе теннис в 4", open_tasks=[], client=c)
body = sent[0]
check("запрос собран без ошибки", out.get("title") == "теннис", out)
check("temperature 0 дошла до API", body.get("temperature") == 0, body.keys())
check("модель прежняя", body["model"] == P.MODEL)

print("\nАгент (Sonnet 5.5)")
ctx = T.Ctx.build(1, 1)
c, sent = client_with(
    message([{"type": "thinking", "thinking": "", "signature": "sig-1"},
             {"type": "tool_use", "id": "toolu_1", "name": "find_tasks", "input": {"query": "x"}}],
            "tool_use"),
    message([{"type": "text", "text": "Ничего не нашёл."}], "end_turn"))
res = L.run_agent(ctx, "[Вова, Sun 13.12 10:00] найди x", client=c)
first, second = sent
check("ответ получен", res.text == "Ничего не нашёл." and res.rounds == 2, res)
check("нет temperature (модели 5.x отвечают на неё ошибкой 400)", "temperature" not in first)
check("thinking: between_tools", first.get("thinking") == {"type": "between_tools"}, first.get("thinking"))
check(f"effort: {L.EFFORT}", first.get("output_config") == {"effort": L.EFFORT})
check("нет принудительного tool_choice (тоже 400 у 5.x)", "tool_choice" not in first)
check(f"{len(T.SPECS)} инструментов, у всех additionalProperties: false",
      len(first["tools"]) == len(T.SPECS)
      and all(t["input_schema"]["additionalProperties"] is False for t in first["tools"]))
check("правила — в кеше, сведения о семье — после метки",
      first["system"][0].get("cache_control") == {"type": "ephemeral"}
      and "cache_control" not in first["system"][1])
back = second["messages"][1]["content"]
check("блок размышлений вернулся с подписью", back[0] == {"type": "thinking", "thinking": "",
                                                          "signature": "sig-1"}, back[0])
tr = second["messages"][2]["content"][0]
check("tool_result по id вызова, с меткой кеша", tr["tool_use_id"] == "toolu_1"
      and tr.get("cache_control") == {"type": "ephemeral"}, tr)
marks = sum("cache_control" in b for m in second["messages"] if isinstance(m["content"], list)
            for b in m["content"])
check("меток кеша в переписке ровно одна", marks == 1, marks)
check("кешированные токены посчитаны", res.usage["cache_read"] == 6, res.usage)
# docs/eval-savings.md, 1: all four parts of the price (Sonnet 5.5: input $2,
# cache write $2.50, cache read $0.10, output $10 per million).
cost = L.usd("claude-sonnet-5-5", {"input": 1_000_000, "cache_write": 1_000_000,
                                   "cache_read": 1_000_000, "output": 1_000_000})
check("цена: вход, запись и чтение кеша, выход", abs(cost - 14.6) < 1e-9, cost)

print("\nКартинка через SDK")
c, sent = client_with(message([{"type": "text", "text": "Вижу график."}], "end_turn"),
                      message([{"type": "text", "text": "Вижу график."}], "end_turn"))  # после напоминания
blocks = L.attachment_blocks([("image/jpeg", b"\xff\xd8\xff" + b"0" * 50)])
res = L.run_agent(ctx, blocks + [{"type": "text", "text": "[Вова] график"}], client=c)
img = sent[0]["messages"][-1]["content"][0]
check("image base64 дошёл до API как есть",
      img["type"] == "image" and img["source"]["type"] == "base64"
      and img["source"]["media_type"] == "image/jpeg" and res.text == "Вижу график.", img.get("source", {}).get("type"))

print("\nОшибка API")
c = anthropic.Anthropic(api_key="test", max_retries=0, http_client=httpx.Client(
    transport=httpx.MockTransport(lambda r: httpx.Response(
        400, json={"type": "error", "error": {"type": "invalid_request_error",
                                              "message": "Your credit balance is too low"}}))))
try:
    L.run_agent(ctx, "привет", client=c)
    check("кончился баланс — исключение APIError", False)
except anthropic.APIError as exc:
    check("кончился баланс — исключение APIError (его ловит handle_agent_message)",
          "credit balance" in str(exc))

print()
if failures:
    print(f"ПРОВАЛЕНО: {len(failures)}")
    sys.exit(1)
print("Все проверки прошли.")
