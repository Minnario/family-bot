"""
Сколько стоит агент: отчёт по журналу message_log.

    python3 app/agent/cost.py           последние 7 дней
    python3 app/agent/cost.py 30        последние 30 дней

Цена считается по входу и выходу без скидки кеша, то есть сверху:
настоящий счёт будет меньше. Точная сумма — в консоли Anthropic.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from agent.loop import PRICES  # noqa: E402
from db import connect  # noqa: E402


def report(days: int = 7) -> str:
    with connect() as c:
        rows = c.execute("""
            SELECT created_at::date AS day, model,
                   count(*) AS msgs,
                   count(*) FILTER (WHERE NOT parse_ok) AS failed,
                   COALESCE(sum(input_tokens), 0) AS tin,
                   COALESCE(sum(output_tokens), 0) AS tout,
                   COALESCE(sum((parsed->>'cache_read')::int), 0) AS cached
              FROM message_log
             WHERE parsed->>'agent' = 'true'
               AND created_at > NOW() - make_interval(days => %s)
             GROUP BY 1, 2 ORDER BY 1, 2
        """, (days,)).fetchall()
    if not rows:
        return f"За {days} дн. сообщений агенту нет."
    lines = [f"{'день':<11}{'модель':<20}{'сообщ.':>7}{'сбоев':>6}{'вход':>10}{'выход':>8}{'кеш':>10}{'$':>8}"]
    total = 0.0
    for r in rows:
        pin, pout = PRICES.get(r["model"], (0, 0))
        usd = r["tin"] / 1e6 * pin + r["tout"] / 1e6 * pout
        total += usd
        lines.append(f"{r['day']!s:<11}{r['model']:<20}{r['msgs']:>7}{r['failed']:>6}"
                     f"{r['tin']:>10}{r['tout']:>8}{r['cached']:>10}{usd:>8.3f}")
    n = sum(r["msgs"] for r in rows)
    lines.append(f"\nВсего: {n} сообщений, ≈ ${total:.2f}, в среднем ≈ ${total / n:.4f} за сообщение")
    return "\n".join(lines)


if __name__ == "__main__":
    print(report(int(sys.argv[1]) if len(sys.argv) > 1 else 7))
