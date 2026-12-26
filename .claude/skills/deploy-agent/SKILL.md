---
name: deploy-agent
description: Выкатить ветку agent на сервер семейного бота — push, pull, копия базы, миграции, проверка файла прохода agent_eval (прогон на Mac, один раз на версию), перезапуск только после прохода. Запускать командой /deploy-agent.
disable-model-invocation: true
---

# Деплой агента на сервер

Сервер: `ssh opc@158.178.213.121`, проект `~/family-bot`, сервисы `familybot` (бот), `familybot-api` (HTTP API)
и `familybot-jobs` (фоновые задачи: серии, push, чистка).
Команды на сервер — через ssh, не интерактивно, по одной. Показывай вывод каждой.
Python бота — из `ExecStart` в `systemctl cat familybot`, Python API — из `systemctl cat familybot-api`,
Python jobs — из `systemctl cat familybot-jobs`.
Если это разные интерпретаторы, `pip install` нужен для каждого.

## Шаги

0. На Mac, до всего остального: `python3 tests/eval_pass.py check` (рабочее дерево чистое, всё закоммичено).
   - `pass` или `unchanged` — платный прогон не нужен ни здесь, ни на сервере;
   - `needed` — прогон по `docs/eval-savings.md`, раздел 3, **на Mac, один раз**: назови теги, число прогонов
     и оценку, жди «да». Только после прохода — дальше;
   - `full due` — пора полный прогон (все кейсы, `--runs 3`): скажи Вове и дай оценку, жди «да».
   Прогон упал — правь, потом только упавшие кейсы и их теги (не всё заново). Сервер не трогай.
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
4а. Файлы сервера вне проекта — если изменились `deploy/Caddyfile`, `deploy/familybot-api.service`
   или `deploy/familybot-jobs.service`
   (они ставятся в `/etc`, `git pull` их не трогает). По одному файлу:
   - копия старого: `sudo cp /etc/caddy/Caddyfile /etc/caddy/Caddyfile.$(date +%F_%H%M)`
     (для юнита — `/etc/systemd/system/<имя>.service`);
   - установить: `sudo cp ~/family-bot/deploy/Caddyfile /etc/caddy/Caddyfile`;
   - Caddyfile: `caddy validate --adapter caddyfile --config /etc/caddy/Caddyfile`, потом
     `sudo systemctl reload caddy`;
   - юнит API: `sudo systemctl daemon-reload`, `sudo systemctl restart familybot-api`;
   - юнит jobs: `sudo systemctl daemon-reload`, перезапуск и проверка — шаг 6а;
   - проверить: `curl -s https://api.ostinai.com/health` → `{"ok":true}` и что тело в 100 КБ
     получает 413:
     `head -c 102400 /dev/zero | curl -s -o /dev/null -w "%{http_code}" -X PATCH -H 'Content-Type: application/json' --data-binary @- https://api.ostinai.com/me`;
   - ошибка на любом шаге — вернуть копию на место, reload / daemon-reload + restart,
     снова /health, показать `journalctl -u caddy` или `-u familybot-api -n 30` и остановиться.
4б. Страница приглашений — если менялся `web/join/*` (Caddy читает копию в `/srv/join`, `git pull` её не трогает):
   - `ls -la /srv/join`. Папки или `config.js` нет — страница ещё не запущена: шаг пропусти и скажи Вове,
     сам её не создавай;
   - копия старого: `sudo cp -r /srv/join /srv/join.$(date +%F_%H%M)`;
   - скопировать файлы страницы, кроме `config.example.js`:
     `cd ~/family-bot/web/join && sudo cp index.html join.css join.js i18n.js favicon.png logo.png /srv/join/`
     (появился новый файл в `web/join/` — добавь его сюда);
   - `/srv/join/config.js` не трогай: он есть только на сервере. Изменился `config.example.js` — покажи
     Вове разницу и спроси;
   - проверить: `diff -r ~/family-bot/web/join /srv/join` — отличаться могут только `config.js` и
     `config.example.js`; `curl -s -o /dev/null -w "%{http_code}" https://join.ostinai.com/` → `200`;
   - ошибка — вернуть файлы из копии и остановиться.
5. Боевого прогона на сервере нет: проход этой версии уже записан на Mac (шаг 0).
6. Только если шаг 0 дал `pass` / `unchanged` или прогон на Mac прошёл:
   `sudo systemctl restart familybot`, потом `systemctl show familybot -p ActiveEnterTimestamp`
   и `journalctl -u familybot -n 20 --no-pager`.
   Если менялся `app/agent/*` — перезапусти и `familybot-api`: чат приложения использует тот же код
   агента. Потом `systemctl show familybot-api -p ActiveEnterTimestamp` и
   `curl -s https://api.ostinai.com/health` → `{"ok":true}`.
6а. Jobs — если менялись `app/*`, `requirements.txt`, миграции или `deploy/familybot-jobs.service`
   (сервис использует код бота, агента и API; без перезапуска он остаётся на старом):
   - `sudo systemctl restart familybot-jobs`;
   - через 30 секунд `systemctl show familybot-jobs -p ActiveState -p NRestarts -p ActiveEnterTimestamp` —
     `active`, `NRestarts=0`, время новое (24.12 сервис падал после первого тика, сразу это не видно);
   - `journalctl -u familybot-jobs -n 20 --no-pager` — есть `jobs started`, нет ошибок;
   - дублей дел нет, ответ `0` (только чтение):
     `psql familybot -Atc "select count(*) from (select 1 from tasks where template_id is not null group by template_id, series_day having count(*) > 1) x"`;
   - ошибка — покажи журнал и остановись. Бот и API не трогай: серии разворачивает и бот.
7. На Mac: `python3 tests/eval_pass.py deployed` — запоминает версию и считает деплои до полного прогона.

Если менялся только `app/api/*` (агент и бот не задеты) — шаг 6 пропусти: перезапуск бота не нужен.
Шаг 6а при этом нужен.

## Нельзя

- Перезапускать бота без прохода этой версии — покажи провалы со строками «·» и остановись.
- Гонять eval на сервере ту же версию, что прошла на Mac.
- Платный прогон дороже $1 или с `--budget` больше 0.50 — без согласия Вовы.
- Менять `MODE` в `.env` без прямой просьбы Вовы.
- Менять рабочую базу `familybot` чем-то, кроме `db/migrate.py`.
- Включать `APP_PUSH` в `.env` без прямой просьбы Вовы.
- Если ошибка «credit balance is too low» — это не провал агента: eval останавливается сразу, без повторов; скажи пополнить баланс в консоли Anthropic.

## Отчёт Вове

Коротко, по-русски: что отправлено, какие миграции, перезапущен ли API и ответ /health, проход eval (откуда: файл прохода или прогон на Mac, N/N, принятые после повторов, расход $), перезапущены ли бот и jobs и во сколько, обновлён ли `/srv/join`, есть ли ошибки в журналах.
