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
- Timeout: `30s`; вкладка Options: Attempts `60`, Attempt interval `60s` (час попыток: тревога не потеряется, если Telegram или интернет в офисе с Zabbix недоступны дольше 10 минут)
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
| recovery_text | `{EVENT.TAGS.recovery_text}` |

`url` с именем `zbx-bot` работает, когда бот в той же Docker-сети, что `zabbix-server`. Если нет — укажи `http://<IP сервера>:8080/zabbix` и пробрось порт в `docker-compose.yml`.

## 4. Действие (Trigger action)
- Операции: шаг 1 — отправить группе `Telegram-бот`; шаг 2 через 30 мин, условие *Event is not acknowledged* — ещё раз. Бот пришлёт напоминание, только если важность High или Disaster; об остальных промолчит, но если исходная тревога до него не дошла, покажет её.
- Recovery operations: уведомить группу `Telegram-бот` (или *Notify all involved*) — бот отметит «✅ Решено».
- Update operations: *Notify all involved* — бот допишет, кто подтвердил в веб-интерфейсе.

Что бот понимает по полям:
- `event_value=1`, нового события нет в базе → новое сообщение с кнопками
- то же событие ещё раз (через 20+ мин) → напоминание «никто не принял», только для High и Disaster (`nseverity` 4 и 5)
- `event_update_status=1` → строка «кто и что сделал в Zabbix» (свои кнопки бот не дублирует)
- `event_value=0` → «✅ Решено, длилось …» (или свой текст из тега триггера `recovery_text`, например «Вернулись на ISP1»); если исходного сообщения нет — отдельное сообщение (удобно для уведомлений «постфактум»)
- звук: «Решено» и новые тревоги Warning и ниже приходят без звука, Average и выше со звуком; сообщение «постфактум» о High и Disaster тоже со звуком

## 5. Элементы данных для /status и отчёта (необязательно)
Бот читает ключи из `.env`. Пример вычисляемых (Calculated) элементов на хосте роутера:
- `isp1.util` — `100*max(avg(//net.if.in[...ISP1...],3m),avg(//net.if.out[...ISP1...],3m))/({$ISP1.SPEED.MBIT}*1000000)`
  (`avg(...,3m)`, а не `last(...)`: когда роутер молчит, `last` бесконечно повторяет старую загрузку как свежую)
- `isp2.util` — то же для ISP2
- `isp.active` — какой провайдер сейчас рабочий: 1 = ISP1, 2 = ISP2, 0 = не удалось определить.

### Как точно определить активного провайдера (MikroTik)
Не по трафику (ночью, когда офис пустой, фон на резервном канале бывает больше, чем на основном), а по таблице маршрутов роутера:
1. SNMP-элемент `routes.walk`, тип SNMP agent, текст, раз в минуту:
   `walk[1.3.6.1.2.1.4.24.4.1.5,1.3.6.1.2.1.4.24.4.1.11,1.3.6.1.2.1.4.24.4.1.16,1.3.6.1.2.1.4.20.1.2,1.3.6.1.2.1.4.20.1.3]`
   (маршруты: интерфейс, метрика, статус + адреса роутера и их маски).
2. Зависимый элемент `route.active` с предобработкой JavaScript из [`zabbix/route-active.js`](../zabbix/route-active.js):
   берёт маршрут по умолчанию с наименьшей метрикой, находит, в подсети какого интерфейса его шлюз,
   и сравнивает номер интерфейса с макросами `{$ISP1.IFINDEX}` / `{$ISP2.IFINDEX}`. Не понял — 0.
3. `isp.state` — вычисляемый элемент: маршрут + трафик + доступность провайдеров, упакованные в одно число
   (формула в [`zabbix/isp-state.js`](../zabbix/isp-state.js)), предобработка JavaScript из того же файла превращает его в код состояния
   с причиной: 1/11/21/31 = ISP1, 2/12/22/32 = ISP2, 0/8/9/40 = непонятно.
   Пороги трафика — макросы хоста `{$ISP1.LOW.BPS}`, `{$ISP1.HIGH.BPS}`, `{$ISP2.LOW.BPS}`, `{$ISP2.HIGH.BPS}`:
   ниже LOW канал считается пустым, выше HIGH — по нему идёт заметный трафик. Подбирайте по своей истории: LOW выше постоянного фона
   резервного канала (NVR, VPN, мониторинг), HIGH — заметно выше LOW.
4. `isp.active` = 1, если `isp.state` из ISP1-группы, 2 — из ISP2-группы, иначе 0.
   Триггеры «переключились на ISP2» и «вернулись» смотрят на `isp.active`, поэтому «непонятно» их не включает и не закрывает.

RouterOS отдаёт в этой таблице только достижимые маршруты: маршрут, у которого check-gateway не прошёл
или который скрипт отключил, пропадает, а смена distance видна как смена метрики.
Если переключение сделано через policy routing (routing-mark), таблица его не покажет.

### Интернет через текущего провайдера
Если на роутере для адреса пинга прописан постоянный маршрут через одного провайдера, пинг проверяет этого провайдера, а не интернет офиса.
Так было с Google 8.8.8.8: он всегда шёл через ISP1, даже когда офис работал через ISP2. Поэтому пингуются два адреса,
каждый через своего провайдера (8.8.8.8 через ISP1, 1.1.1.1 через ISP2), а вычисляемые элементы на хосте проверок выбирают нужный по `isp.active`:
- `inet.up` — `(last(/<роутер>/isp.active)=1)*last(//icmpping[8.8.8.8,5])+(last(/<роутер>/isp.active)=2)*last(//icmpping[1.1.1.1,5])+(last(/<роутер>/isp.active)=0)*max(last(//icmpping[8.8.8.8,5]),last(//icmpping[1.1.1.1,5]))`
- `inet.loss` — то же по `icmppingloss[...]` (для `isp.active=0` берётся `min`)
- `inet.rtt` — то же по `icmppingsec[...]`

Триггеры:
- «не было интернета» — `max(//inet.up,#3)=0`;
- «упал ISP1» — порт погас или `max(//icmpping[8.8.8.8,5],#3)=0 and last(//icmpping[1.1.1.1,5])=1` (кабель на месте, интернета нет);
- «не работает резервный ISP2» — порт погас или `max(//icmpping[1.1.1.1,5],#5)=0 and last(//icmpping[8.8.8.8,5])=1`;
- «интернет плохой» — `avg(//inet.loss,5m)>20 and count(//inet.loss,5m,"ge","20")>=3 and last(//inet.loss)>=20 and last(//inet.loss)<100`:
  при потерях 100% это уже «упал», вторая тревога о той же поломке не нужна.

`/status` и отчёт берут `inet.rtt` и `inet.loss` сами, если эти элементы есть на хосте из `NET_HOST`.

### Связь с удалённой площадкой: не только пинг
Пинг до площадки может пропасть, хотя она работает. Так было 23.12.2026: офис с Zabbix перешёл на резервный ISP2,
пинг до обоих адресов второй площадки пропал, а SNMP с тех же адресов шёл без перерыва. Поэтому «площадка упала»
определяется по вычисляемым элементам `link.up[адрес]` (раз в минуту, 1 = связь есть) на хосте площадки:
- `link.up[<адрес ISP1>]` — `last(//icmpping[<адрес ISP1>,3])=1 or (last(//zabbix[host,snmp,available])=1 and count(//<SNMP-элемент раз в минуту>,3m)>0)`
- `link.up[<адрес ISP2>]` — `last(//icmpping[<адрес ISP2>,3])=1 or (last(/<хост через ISP2>/zabbix[host,snmp,available])=1 and count(/<хост через ISP2>/system.uptime,3m)>0)`

`count(...,3m)>0` нужен, чтобы старые данные не считались живыми: за последние 3 минуты должно прийти хотя бы одно новое значение.
SNMP-интерфейс каждого хоста должен смотреть именно на адрес своего провайдера.
Триггеры «нет связи», «упал ISP1», «не работает ISP2» и формула `isp.state` смотрят на `link.up`, а не на `icmpping`.
Мёртвый роутер Zabbix признаёт недоступным по SNMP примерно за 2 минуты, поэтому тревога приходит минут через 4–5.
Триггер «ISP1 теряет пакеты» срабатывает, только если пинг до ISP2 в эти 5 минут проходил или ISP2 действительно лежит:
когда пинг пропал сразу до обоих адресов, а SNMP жив, судить о потерях по нему нельзя.
Если интернета нет или он плохой в офисе, где стоит Zabbix, про вторую площадку ничего сказать нельзя. Поэтому «нет связи» зависит
от триггеров «упали оба провайдера», «не было интернета» и «интернет плохой» этого офиса и требует `min(/<хост проверок>/inet.up,#5)=1`.
Остальные тревоги второй площадки зависят от «нет связи», так что молчат вместе с ней.
SNMP-интерфейсы второй площадки заданы по IP, а не по имени: иначе сбой DNS выглядит как падение провайдера.
Бот сам находит `link.up[...]` по адресу из `PEER_PINGS` и вместо «не отвечает» пишет «связь есть, но пинг не проходит».

Если этих элементов нет — /status и отчёт просто покажут «нет данных», алерты и кнопки работают без них.
