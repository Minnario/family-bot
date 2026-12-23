---
name: deploy-agent
description: Выкатить ветку agent на сервер семейного бота — push, pull, копия базы, миграции, боевой прогон agent_eval, перезапуск только при 100%. Запускать командой /deploy-agent.
disable-model-invocation: true
---

# Деплой агента на сервер

Сервер: `ssh opc@158.178.213.121`, проект `~/family-bot`, сервисы `familybot` (бот) и `familybot-api` (HTTP API).
Команды на сервер — через ssh, не интерактивно, по одной. Показывай вывод каждой.
Python бота — из `ExecStart` в `systemctl cat familybot`, Python API — из `systemctl cat familybot-api`.
Если это разные интерпретаторы, `pip install` нужен для обоих.

## Шаги

1. `git push` (ветка `agent`).
2. На сервере: `git pull`. Посмотри, какие файлы изменились.
3. Если среди них есть `db/migrations/*` или `requirements.txt`:
   - копия базы: `pg_dump familybot > ~/backup_$(date +%F_%H%M).sql`, проверь, что файл не пустой;
   - `pip install -r requirements.txt --upgrade` (если менялся requirements.txt);
   - `db/migrate.py` — покажи, какие миграции применились.
4. API — независимо от прогона агента (eval его не проверяет), если менялись `app/api/*`, `app/db.py`,
   `requirements.txt` или миграции:
   `sudo systemctl restart familybot-api`, потом `systemctl show familybot-api -p ActiveEnterTimestamp`
   и `curl -s https://api.ostinai.com/health` — должно быть `{"ok":true}`.
   Если нет — `journalctl -u familybot-api -n 30 --no-pager`, покажи и остановись. Бот при этом не трогай.
5. Боевой прогон на тестовой базе (`TEST_DATABASE_URL` = `DATABASE_URL` из `.env` с базой `familybot_test`):
   `tests/agent_eval.py --runs 3`. Запускай в фоне через `nohup … > ~/eval_<коммит>.log`, жди строку «Итог».
   Если Вова назвал конкретные кейсы — только их (`--only N`).
6. Только если **все кейсы прошли и нестабильных 0**:
   `sudo systemctl restart familybot`, потом `systemctl show familybot -p ActiveEnterTimestamp`
   и `journalctl -u familybot -n 20 --no-pager`.

Если менялся только `app/api/*` (агент и бот не задеты) — шаги 5–6 пропусти: eval и перезапуск бота не нужны.

## Нельзя

- Перезапускать бота, если прогон не 100% — покажи провалы со строками «·» и остановись.
- Менять `MODE` в `.env` без прямой просьбы Вовы.
- Трогать рабочую базу `familybot` чем-то, кроме `db/migrate.py`.
- Если ошибка «credit balance is too low» — это не провал агента: скажи пополнить баланс в консоли Anthropic.

## Отчёт Вове

Коротко, по-русски: что отправлено, какие миграции, перезапущен ли API и ответ /health, итог прогона (N/N, нестабильных), перезапущен ли бот и во сколько, есть ли ошибки в журнале.
