# zabbix-telegram-bot

Telegram-бот для алертов **Zabbix 8.0** с кнопками: «Принял», «Заглушить», «График», «Закрыть» — всё пишется обратно в Zabbix. Плюс `/status` по каналам связи и еженедельный отчёт с графиками.

*Telegram alert bot for Zabbix 8.0 with inline buttons (acknowledge, suppress, graph, close) that write back via the Zabbix API, a `/status` command and a weekly report. Self-hosted, one Docker container.*

## Что умеет
- **Алерт с кнопками.** Важность цветом, имя проблемы, описание «что это значит», с какого времени.
  - 👀 **Принял** — подтверждает проблему в Zabbix с комментарием «Принял в Telegram: имя». Напоминание больше не придёт.
  - 🔕 **Заглушить** — на 1 час, 4 часа или до утра (suppress в Zabbix).
  - 📈 **График** — графики элементов триггера за последние 3 часа.
  - ✅ **Закрыть** — только если в триггере разрешено ручное закрытие.
- **Решено.** Когда проблема уходит, сообщение меняется на «✅ Решено, длилось …» и приходит короткий ответ.
- **Без спама.** Повторную отправку того же события Zabbix'ом бот не дублирует. Напоминания («никто не принял», «заглушка закончилась») приходят только о красных тревогах (High и Disaster), если никто не нажал «Принял». «Решено» и тревоги Warning и ниже приходят без звука.
- **Подтвердили в вебке** — бот допишет в сообщение, кто и что сделал.
- **Команды:** `/status` (на каком провайдере сидит каждая площадка, загрузка от тарифа, пинг, телефония), `/problems`, `/report` (`/report 1` — за сутки), `/id`.
- **Отчёт по расписанию** (по умолчанию пятница 02:00, за 7 дней): вердикт, разбивка по дням (алерты, время на резервном канале), пики загрузки, пинг до площадок, график загрузки каналов. Для недели на графике среднее и пик за каждый час, для суток — поминутно.

## Как устроено
```
Zabbix ──(медиатип Webhook)──> POST http://zbx-bot:8080/zabbix ──> бот ──> Telegram
Telegram (кнопки, команды) ──> бот ──> Zabbix API (event.acknowledge, history.get …)
```
Python 3.12, aiogram 3 (long polling), aiohttp, SQLite (`./data/bot.db`: какое сообщение к какому событию), matplotlib для графиков.

## Установка
1. Настрой Zabbix: роль, пользователь, API-токен, медиатип и действие — [docs/zabbix-setup.md](docs/zabbix-setup.md).
2. На сервере с Docker:
   ```bash
   git clone https://github.com/<you>/zabbix-telegram-bot.git
   cd zabbix-telegram-bot
   cp .env.example .env
   nano .env            # BOT_TOKEN, ZBX_URL, ZBX_TOKEN, SITES …
   docker network ls    # имя сети zabbix-server → ZBX_NETWORK в .env
   docker compose up -d --build
   ```
3. Добавь бота в группу, напиши `/id`, впиши `CHAT_ID` в `.env`, затем `docker compose up -d`.
4. Zabbix → Alerts → Media types → твой медиатип → **Test**: в группе должно появиться сообщение.

## Обновление
```bash
git pull && docker compose up -d --build
```
`.env` и `data/` в `.gitignore`, их `git pull` не трогает.

## Настройки
Все в `.env`, с комментариями в [`.env.example`](.env.example). Главное:

| Переменная | Что это |
|---|---|
| `BOT_TOKEN`, `CHAT_ID` | бот и чат для алертов |
| `ZBX_URL`, `ZBX_TOKEN` | Zabbix API и токен пользователя бота |
| `WEBHOOK_SECRET` | общий секрет с медиатипом (заголовок `X-Zabbix-Secret`) |
| `ALLOWED_USER_IDS` | кто может жать кнопки |
| `SITES` | площадки для `/status` и отчёта: `Офис 1=router1;Офис 2=router2,router2-backup` |
| `KEY_ISP_ACTIVE`, `KEY_ISP1_UTIL`, `KEY_ISP2_UTIL` | ключи элементов: активный канал и загрузка, % от тарифа |
| `NET_HOST`, `PING_*`, `VOIP_*` | хост с проверками интернета и сервиса (необязательно) |
| `PEER_PINGS`, `PEER_FROM` | пинг до других площадок: задержка, потери, сколько не отвечала |
| `REPORT_DAYS`, `REPORT_TIME`, `REPORT_HOURS` | расписание отчёта |
| `TZ` | часовой пояс |
| `ZBX_NETWORK` | Docker-сеть с `zabbix-server` |

## Если что-то не работает
- Zabbix → **Reports → Action log**: ушло ли сообщение и что ответил бот.
- `docker compose logs -f zbx-bot`
- Кнопка пишет «Zabbix не принял» — у пользователя бота нет прав на хост или истёк токен.
- Один токен бота не должен использоваться в двух местах (старый Zabbix, другой скрипт) — иначе дубли.

## Тесты
```bash
pip install -r requirements.txt
python -m unittest discover -s tests
```

## Лицензия
MIT
