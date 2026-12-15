#!/usr/bin/env python3
"""
Весь код совместим с Python 3.9 — на сервере стоит 3.9.25.

Боевой случай 15.12: в tools.py попал zip(…, strict=True) из Python 3.10,
и на сервере падала отмена любого дела. Локальные тесты (3.11+) этого
не видели. Здесь — синтаксис 3.9 и вызовы, которых в 3.9 нет.

    python3 tests/test_py39.py
"""

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
FILES = sorted(p for d in ("app", "db", "tests", "parser") for p in (ROOT / d).rglob("*.py"))

# Аргументы, которых нет в 3.9: функция → запрещённые именованные аргументы.
NEW_KWARGS = {"zip": {"strict"}, "dataclass": {"slots", "kw_only"}}

problems = []
for path in FILES:
    src = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(src, filename=str(path), feature_version=(3, 9))
    except SyntaxError as e:
        problems.append(f"{path.relative_to(ROOT)}:{e.lineno}: синтаксис новее 3.9 ({e.msg})")
        continue
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            bad = NEW_KWARGS.get(name, set()) & {k.arg for k in node.keywords}
            if bad:
                problems.append(f"{path.relative_to(ROOT)}:{node.lineno}: {name}({', '.join(bad)}=) — нет в 3.9")
        if isinstance(node, ast.Match if hasattr(ast, "Match") else ()):
            problems.append(f"{path.relative_to(ROOT)}:{node.lineno}: match — нет в 3.9")

print(f"\nПроверено файлов: {len(FILES)}")
for p in problems:
    print(f"  ✗ {p}")
if problems:
    print(f"\nПРОВАЛЕНО: {len(problems)}")
    sys.exit(1)
print("  ✓ всё совместимо с Python 3.9\n\nВсе проверки прошли.")
