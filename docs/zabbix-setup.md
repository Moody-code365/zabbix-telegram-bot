# Настройка Zabbix под бота (8.0)

Всё делается в веб-интерфейсе Zabbix один раз.

## 1. Роль для бота
**Users → User roles → Create user role**
- Name: `Telegram-бот`, User type: `User`
- Access to UI elements: всё выключить
- **API access: Enabled**, API methods: **Allow list**:
  `problem.get`, `event.get`, `event.acknowledge`, `trigger.get`, `item.get`, `history.get`, `host.get`, `hostgroup.get`
- Access to actions: оставить только
  *Acknowledge problems*, *Suppress problems*, *Close problems*, *Add problem comments*

## 2. Группа и пользователь
- **Users → User groups → Create**: `Telegram-бот`, Frontend access: `Disabled`,
  Host permissions: **Read** на группы хостов, по которым будут алерты.
- **Users → Users → Create**: логин `telegram-bot` (как `BOT_ZBX_USER` в `.env`), группа `Telegram-бот`, роль `Telegram-бот`.
  Пароль не нужен — бот ходит по API-токену.
- Вкладка **Media**: тип `Telegram-бот (кнопки)` (см. ниже), Send to: `telegram`, все уровни важности.
- **Users → API tokens → Create**: пользователь `telegram-bot` → токен положить в `ZBX_TOKEN`.

## 3. Медиатип
**Alerts → Media types → Create media type**
- Type: `Webhook`, Name: `Telegram-бот (кнопки)`
- Script: содержимое [`zabbix/mediatype.js`](../zabbix/mediatype.js)
- Timeout: `30s`; вкладка Options: Attempts `10`, Attempt interval `60s`
- Parameters:

| Name | Value |
|---|---|
| url | `http://zbx-bot:8080/zabbix` |
| secret | пусто или тот же `WEBHOOK_SECRET` |
| subject | `{ALERT.SUBJECT}` |
| message | `{ALERT.MESSAGE}` |
| send_to | `{ALERT.SENDTO}` |
| event_id | `{EVENT.ID}` |
| event_value | `{EVENT.VALUE}` |
| event_update_status | `{EVENT.UPDATE.STATUS}` |
| event_update_action | `{EVENT.UPDATE.ACTION}` |
| event_update_user | `{USER.FULLNAME}` |
| event_update_message | `{EVENT.UPDATE.MESSAGE}` |
| severity | `{EVENT.SEVERITY}` |
| nseverity | `{EVENT.NSEVERITY}` |
| event_name | `{EVENT.NAME}` |
| trigger_description | `{TRIGGER.DESCRIPTION}` |
| trigger_id | `{TRIGGER.ID}` |
| opdata | `{EVENT.OPDATA}` |
| host | `{HOST.NAME}` |
| event_date | `{EVENT.DATE}` |
| event_time | `{EVENT.TIME}` |
| recovery_date | `{EVENT.RECOVERY.DATE}` |
| recovery_time | `{EVENT.RECOVERY.TIME}` |
| duration | `{EVENT.DURATION}` |
| event_age | `{EVENT.AGE}` |
| ack_status | `{EVENT.ACK.STATUS}` |

`url` с именем `zbx-bot` работает, когда бот в той же Docker-сети, что `zabbix-server`. Если нет — укажи `http://<IP сервера>:8080/zabbix` и пробрось порт в `docker-compose.yml`.

## 4. Действие (Trigger action)
- Операции: шаг 1 — отправить группе `Telegram-бот`; шаг 2 через 30 мин, условие *Event is not acknowledged* — ещё раз (бот пришлёт напоминание).
- Recovery operations: уведомить группу `Telegram-бот` (или *Notify all involved*) — бот отметит «✅ Решено».
- Update operations: *Notify all involved* — бот допишет, кто подтвердил в веб-интерфейсе.

Что бот понимает по полям:
- `event_value=1`, нового события нет в базе → новое сообщение с кнопками
- то же событие ещё раз (через 20+ мин) → напоминание «никто не принял»
- `event_update_status=1` → строка «кто и что сделал в Zabbix» (свои кнопки бот не дублирует)
- `event_value=0` → «✅ Решено, длилось …»; если исходного сообщения нет — отдельное сообщение (удобно для уведомлений «постфактум»)

## 5. Элементы данных для /status и отчёта (необязательно)
Бот читает ключи из `.env`. Пример вычисляемых (Calculated) элементов на хосте роутера:
- `isp1.util` — `100*max(last(//net.if.in[...ISP1...]),last(//net.if.out[...ISP1...]))/({$ISP1.SPEED.MBIT}*1000000)`
- `isp2.util` — то же для ISP2
- `isp.active` — `1+(avg(//<вход ISP2>,5m)>avg(//<вход ISP1>,5m))` → 1 = на ISP1, 2 = на ISP2

Если этих элементов нет — /status и отчёт просто покажут «нет данных», алерты и кнопки работают без них.
