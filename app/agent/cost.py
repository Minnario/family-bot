"""
Сколько стоит агент: отчёт по журналу message_log.

    python3 app/agent/cost.py           последние 7 дней
    python3 app/agent/cost.py 30        последние 30 дней

The cost counts all four parts: input, cache write, cache read, output
(input_tokens does not include the cached part; before 24.12 only input
and output were counted and the sum came out too LOW). The exact bill is
in the Anthropic console.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from agent.loop import usd  # noqa: E402
from db import connect  # noqa: E402


def report(days: int = 7) -> str:
    with connect() as c:
        rows = c.execute("""
            SELECT created_at::date AS day, model,
                   count(*) AS msgs,
                   count(*) FILTER (WHERE NOT parse_ok) AS failed,
                   COALESCE(sum(input_tokens), 0) AS tin,
                   COALESCE(sum(output_tokens), 0) AS tout,
                   COALESCE(sum((parsed->>'cache_read')::int), 0) AS cached,
                   COALESCE(sum((parsed->>'cache_write')::int), 0) AS written
              FROM message_log
             WHERE parsed->>'agent' = 'true'
               AND created_at > NOW() - make_interval(days => %s)
             GROUP BY 1, 2 ORDER BY 1, 2
        """, (days,)).fetchall()
    if not rows:
        return f"За {days} дн. сообщений агенту нет."
    lines = [f"{'день':<11}{'модель':<20}{'сообщ.':>7}{'сбоев':>6}{'вход':>10}{'выход':>8}{'кеш чт.':>10}{'кеш зап.':>10}{'$':>8}"]
    total = 0.0
    for r in rows:
        cost = usd(r["model"], {"input": r["tin"], "output": r["tout"],
                                "cache_read": r["cached"], "cache_write": r["written"]})
        total += cost
        lines.append(f"{r['day']!s:<11}{r['model']:<20}{r['msgs']:>7}{r['failed']:>6}"
                     f"{r['tin']:>10}{r['tout']:>8}{r['cached']:>10}{r['written']:>10}{cost:>8.3f}")
    n = sum(r["msgs"] for r in rows)
    lines.append(f"\nВсего: {n} сообщений, ≈ ${total:.2f}, в среднем ≈ ${total / n:.4f} за сообщение")
    return "\n".join(lines)


if __name__ == "__main__":
    print(report(int(sys.argv[1]) if len(sys.argv) > 1 else 7))
