"""Telegram-бот для алертов Zabbix 8.0 с кнопками.

Zabbix (медиатип-вебхук) -> POST http://zbx-bot:8080/zabbix -> сообщение в Telegram.
Кнопки -> Zabbix API (event.acknowledge): принял, заглушить, закрыть.
"""
import asyncio
import html
import io
import logging
import os
import re
import time
from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.types import (BufferedInputFile, CallbackQuery,
                           InlineKeyboardButton, InlineKeyboardMarkup, Message)
from aiohttp import web

from config import (ALLOWED, BOT_TOKEN, BOT_ZBX_USER, CHAT_ID, DB_PATH,
                    KEY_INET_LOSS, KEY_INET_RTT,
                    KEY_ISP1_UTIL, KEY_ISP2_UTIL, KEY_ISP_ACTIVE, KEY_ISP_STATE, MORNING_HOUR, STATE_TEXT,
                    NETS, PING_LABEL, REPORT_DAYS,
                    REPORT_HOURS, REPORT_TIME, SITES, TZ, VOIP_LABEL,
                    VOIP_TOTAL, WEBHOOK_SECRET, ZBX_TOKEN, ZBX_URL, missing)
import peers
from report import build_report, cut_lines
from storage import Storage
from texts import clean_opdata, zbx_dur
from zbx import Zabbix, ZabbixError

_WD = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
SEV = {0: "⚪", 1: "🔵", 2: "🟡", 3: "🟠", 4: "🔴", 5: "⛔"}
SEV_NAME = {0: "без важности", 1: "информация", 2: "предупреждение", 3: "средняя важность",
            4: "высокая важность", 5: "авария"}
SEV_RED = 4    # с этой важности (🔴 и ⛔) напоминаем, если никто не принял
SEV_SOUND = 3  # новые тревоги слабее (🟡 и ниже) приходят без звука

if missing():
    raise SystemExit("Не заполнено в .env: " + ", ".join(missing()))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("zbx-bot")

bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
zbx = Zabbix(ZBX_URL, ZBX_TOKEN)
db = Storage(DB_PATH)
router = Router()


# ---------- помощники ----------
def clean(v) -> str:
    """Пустая строка вместо нераскрытого макроса вроде {EVENT.OPDATA}."""
    s = str(v or "").strip()
    if s.startswith("{") and s.endswith("}") and " " not in s:
        return ""
    return s


def esc(v) -> str:
    return html.escape(clean(v))


def now_hm() -> str:
    return datetime.now(TZ).strftime("%H:%M")


def who(cb: CallbackQuery) -> str:
    u = cb.from_user
    name = u.full_name or u.username or str(u.id)
    return name


def allowed(user_id: int) -> bool:
    return not ALLOWED or user_id in ALLOWED


MAX_LINES = 12  # сколько последних строк истории держим под алертом


def render(data: dict) -> str:
    text = data["head"]
    lines = data.get("lines") or []
    if len(lines) > MAX_LINES:
        lines = ["…"] + lines[-MAX_LINES:]
    if lines:
        text += "\n\n" + "\n".join(lines)
    return cut_lines(text, 4000)


_locks: dict[str, asyncio.Lock] = {}


def event_lock(eventid: str) -> asyncio.Lock:
    """Один замок на событие: вебхук и кнопки не перетирают друг другу запись в базе."""
    if len(_locks) > 2000:
        for k in [k for k, v in _locks.items() if not v.locked()][:1000]:
            _locks.pop(k, None)
    return _locks.setdefault(str(eventid), asyncio.Lock())


async def tg(fn, *args, **kwargs):
    """Вызов Telegram с повтором, если Telegram просит подождать (flood control)."""
    for attempt in range(3):
        try:
            return await fn(*args, **kwargs)
        except TelegramRetryAfter as e:
            if attempt == 2:
                raise
            await asyncio.sleep(e.retry_after + 1)


def keyboard(eventid: str, data: dict) -> InlineKeyboardMarkup | None:
    if data.get("resolved"):
        return None
    row1 = []
    if not data.get("acked"):
        row1.append(InlineKeyboardButton(text="👀 Принял", callback_data=f"ack:{eventid}"))
    row1.append(InlineKeyboardButton(text="🔕 Заглушить", callback_data=f"mute:{eventid}"))
    row2 = [InlineKeyboardButton(text="📈 График", callback_data=f"graph:{eventid}")]
    if data.get("manual_close"):
        row2.append(InlineKeyboardButton(text="✅ Закрыть", callback_data=f"close:{eventid}"))
    return InlineKeyboardMarkup(inline_keyboard=[row1, row2])


def mute_keyboard(eventid: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="1 час", callback_data=f"m:{eventid}:1h"),
         InlineKeyboardButton(text="4 часа", callback_data=f"m:{eventid}:4h"),
         InlineKeyboardButton(text="До утра", callback_data=f"m:{eventid}:am")],
        [InlineKeyboardButton(text="↩️ Назад", callback_data=f"back:{eventid}")],
    ])


async def refresh(eventid: str, rec: dict, markup="auto", strict: bool = False):
    """strict=True — сбой связи с Telegram пробрасываем наружу, чтобы Zabbix повторил отправку."""
    data = rec["data"]
    kb = keyboard(eventid, data) if markup == "auto" else markup
    try:
        await tg(bot.edit_message_text, render(data), chat_id=rec["chat_id"],
                 message_id=rec["message_id"], reply_markup=kb)
    except TelegramBadRequest as e:  # «message is not modified», сообщение удалено и т.п.
        log.info("edit skipped: %s", e)
    except Exception as e:
        if strict:
            raise
        log.warning("edit failed: %s", e)


async def zbx_ack(eventid: str, action: int, message: str, **extra):
    params = {"eventids": eventid, "action": action, "message": message, **extra}
    try:
        return await zbx.call("event.acknowledge", params)
    except ZabbixError as e:
        # уже подтверждено — пишем хотя бы комментарий; любой другой отказ показываем человеку
        if action & 2 and "already acknowledged" in str(e).lower():
            params["action"] = action & ~2
            return await zbx.call("event.acknowledge", params)
        raise


# ---------- вебхук от Zabbix ----------
async def handle_zabbix(request: web.Request) -> web.Response:
    if WEBHOOK_SECRET and request.headers.get("X-Zabbix-Secret") != WEBHOOK_SECRET:
        return web.Response(status=403, text="bad secret")
    try:
        p = await request.json()
    except Exception:
        return web.Response(status=400, text="bad json")
    try:
        await process_alert(p)
    except Exception as e:
        log.exception("alert failed")
        return web.Response(status=500, text=str(e)[:300])  # Zabbix повторит отправку
    return web.Response(text="ok")


async def process_alert(p: dict):
    eventid = clean(p.get("event_id"))
    if not eventid:
        return await _process_alert(p, eventid)
    async with event_lock(eventid):
        return await _process_alert(p, eventid)


def severity(p: dict) -> int:
    try:
        return int(clean(p.get("nseverity")) or 0)
    except ValueError:
        return 0


async def _process_alert(p: dict, eventid: str):
    value = clean(p.get("event_value"))           # 1 — проблема, 0 — решено
    is_update = clean(p.get("event_update_status")) == "1"
    rec = await db.get(eventid) if eventid else None

    # 1) Обновление (кто-то подтвердил/заглушил в Zabbix)
    if is_update:
        user = clean(p.get("event_update_user"))
        if BOT_ZBX_USER in user or not rec:
            return  # это наша же кнопка или сообщения у нас нет
        line = f"✍️ {html.escape(user)} в Zabbix: {esc(p.get('event_update_action'))}"
        msg = clean(p.get("event_update_message"))
        if msg:
            line += f" — {html.escape(msg)}"
        if rec["data"].get("lines") and rec["data"]["lines"][-1] == line:
            return  # Zabbix повторил ту же отправку
        rec["data"].setdefault("lines", []).append(line)
        action = clean(p.get("event_update_action")).lower()
        if re.search(r"\bunacknowledged\b", action):
            rec["data"]["acked"] = False  # подтверждение сняли — кнопка и напоминание снова нужны
        elif re.search(r"\backnowledged\b", action):
            rec["data"]["acked"] = True
        await db.save(eventid, rec["chat_id"], rec["message_id"], rec["data"], int(time.time()))
        await refresh(eventid, rec)
        return

    # 2) Проблема решена
    if value == "0":
        if rec and rec["data"].get("recovery_sent"):
            return  # повтор той же отправки от Zabbix
        if rec:
            d = rec["data"]
            dur = zbx_dur(clean(p.get("duration")))
            if not d.get("resolved"):
                d["resolved"] = True
                d["head"] = "✅ " + d["head"].split(" ", 1)[-1]
                d.setdefault("lines", []).append(
                    f"✅ Решено в {esc(p.get('recovery_time')) or now_hm()}" + (f", длилось {html.escape(dur)}" if dur else ""))
                await db.save(eventid, rec["chat_id"], rec["message_id"], d, int(time.time()))
            # Telegram недоступен — здесь будет ошибка, Zabbix повторит, и мы дошлём оставшееся
            await refresh(eventid, rec, strict=True)
            # текст «решено» можно задать тегом триггера recovery_text (например «Вернулись на ISP1»)
            title = esc(p.get("recovery_text")) or f"Решено: {esc(p.get('event_name'))}"
            await tg(bot.send_message, rec["chat_id"], f"✅ <b>{title}</b>"
                     + (f"\nДлилось: {html.escape(dur)}" if dur else ""),
                     reply_to_message_id=rec["message_id"], disable_notification=True)
            d["recovery_sent"] = True
            await db.save(eventid, rec["chat_id"], rec["message_id"], d, int(time.time()))
        else:
            # сообщение «постфактум» (например, офис был без интернета) или старое событие
            subject = esc(p.get("subject")) or esc(p.get("event_name"))
            body = esc(p.get("message"))
            text = f"✅ <b>{subject}</b>\n{body}".strip()
            # про красную аварию это первое сообщение, поэтому со звуком
            msg = await tg(bot.send_message, CHAT_ID, text, disable_notification=severity(p) < SEV_RED)
            if eventid:
                # запоминаем: если сам алерт дойдёт позже, не показываем его как открытый
                await db.save(eventid, CHAT_ID, msg.message_id,
                              {"head": text, "lines": [], "resolved": True, "recovery_sent": True}, int(time.time()))
        return

    # 3) Напоминание (шаг 2 действия: через 30 мин никто не принял), только о красных тревогах
    if rec:
        if time.time() - rec["data"].get("sent", 0) < 20 * 60:
            return  # повтор той же отправки от Zabbix
        if rec["data"].get("acked") or rec["data"].get("resolved") or severity(p) < SEV_RED:
            return
        age = html.escape(zbx_dur(clean(p.get("event_age"))))
        if rec["data"].get("muted_until") and time.time() >= rec["data"]["muted_until"] - 60:
            text = "🔕 Заглушка закончилась, проблема ещё есть" + (f" (длится {age})" if age else "")
        else:
            text = f"⏰ Никто не принял уже {age or '30 минут'}"
        await tg(bot.send_message, rec["chat_id"], text, reply_to_message_id=rec["message_id"])
        return

    # 4) Новая проблема
    sev = severity(p)
    name = esc(p.get("event_name")) or esc(p.get("subject"))
    desc = esc(p.get("trigger_description"))
    op = html.escape(clean_opdata(clean(p.get("opdata"))))
    started = esc(p.get("event_time")) or now_hm()
    head = f"{SEV.get(sev, '⚪')} <b>{name}</b>"
    if desc:
        head += f"\n{desc}"
    if op:
        head += f"\n📊 {op}"
    head += f"\n🕒 с {started} · {SEV_NAME.get(sev, '')}"

    manual_close = False
    trig = clean(p.get("trigger_id"))
    if trig:
        try:
            t = await zbx.call("trigger.get", {"triggerids": trig, "output": ["manual_close"]})
            manual_close = bool(t) and t[0].get("manual_close") == "1"
        except Exception as e:
            log.warning("trigger.get: %s", e)

    data = {"head": head, "lines": [], "acked": False, "resolved": False,
            "manual_close": manual_close, "sent": time.time(), "name": name}
    chat = CHAT_ID
    msg = await tg(bot.send_message, chat, render(data), reply_markup=keyboard(eventid, data),
                   disable_notification=sev < SEV_SOUND)
    if eventid:
        await db.save(eventid, chat, msg.message_id, data, int(time.time()))


# ---------- кнопки ----------
async def load(cb: CallbackQuery, eventid: str):
    if not allowed(cb.from_user.id):
        await cb.answer("Нет доступа", show_alert=True)
        return None
    rec = await db.get(eventid)
    if not rec:
        await cb.answer("Это старое сообщение, бот его не помнит", show_alert=True)
    return rec


@router.callback_query(F.data.startswith("ack:"))
async def on_ack(cb: CallbackQuery):
    eventid = cb.data.split(":")[1]
    async with event_lock(eventid):
        rec = await load(cb, eventid)
        if not rec:
            return
        name = who(cb)
        try:
            await zbx_ack(eventid, 2 | 4, f"Принял в Telegram: {name}")
        except Exception as e:
            log.exception("ack")
            await cb.answer(f"Zabbix не принял: {str(e)[:150]}", show_alert=True)
            return
        rec["data"]["acked"] = True
        rec["data"]["lines"].append(f"👀 Принял: {html.escape(name)}, {now_hm()}")
        await db.save(eventid, rec["chat_id"], rec["message_id"], rec["data"], int(time.time()))
        await refresh(eventid, rec)
        await cb.answer("Отметил в Zabbix")


@router.callback_query(F.data.startswith("mute:"))
async def on_mute_menu(cb: CallbackQuery):
    eventid = cb.data.split(":")[1]
    if await load(cb, eventid):
        await cb.message.edit_reply_markup(reply_markup=mute_keyboard(eventid))
        await cb.answer()


@router.callback_query(F.data.startswith("back:"))
async def on_back(cb: CallbackQuery):
    eventid = cb.data.split(":")[1]
    rec = await load(cb, eventid)
    if rec:
        await cb.message.edit_reply_markup(reply_markup=keyboard(eventid, rec["data"]))
        await cb.answer()


@router.callback_query(F.data.startswith("m:"))
async def on_mute(cb: CallbackQuery):
    _, eventid, period = cb.data.split(":")
    async with event_lock(eventid):
        rec = await load(cb, eventid)
        if not rec:
            return
        now = datetime.now(TZ)
        if period == "1h":
            until = now + timedelta(hours=1)
        elif period == "4h":
            until = now + timedelta(hours=4)
        else:
            until = now.replace(hour=MORNING_HOUR, minute=0, second=0, microsecond=0)
            if until <= now:
                until += timedelta(days=1)
        name = who(cb)
        try:
            await zbx_ack(eventid, 32 | 4, f"Заглушил в Telegram до {until:%d.%m %H:%M}: {name}",
                          suppress_until=int(until.timestamp()))
        except Exception as e:
            log.exception("mute")
            await cb.answer(f"Zabbix не принял: {str(e)[:150]}", show_alert=True)
            return
        rec["data"]["muted_until"] = int(until.timestamp())
        rec["data"]["lines"].append(f"🔕 Заглушено до {until:%H:%M}" + (" (утро)" if period == "am" else "")
                                    + f" — {html.escape(name)}")
        await db.save(eventid, rec["chat_id"], rec["message_id"], rec["data"], int(time.time()))
        await refresh(eventid, rec)
        await cb.answer("Заглушил")


@router.callback_query(F.data.startswith("close:"))
async def on_close(cb: CallbackQuery):
    eventid = cb.data.split(":")[1]
    async with event_lock(eventid):
        rec = await load(cb, eventid)
        if not rec:
            return
        name = who(cb)
        try:
            await zbx_ack(eventid, 1 | 4, f"Закрыл вручную в Telegram: {name}")
        except Exception as e:
            log.exception("close")
            await cb.answer(f"Zabbix не дал закрыть: {str(e)[:150]}", show_alert=True)
            return
        rec["data"]["lines"].append(f"✅ Закрыл вручную: {html.escape(name)}, {now_hm()}")
        await db.save(eventid, rec["chat_id"], rec["message_id"], rec["data"], int(time.time()))
        await refresh(eventid, rec)
        await cb.answer("Закрыл")


@router.callback_query(F.data.startswith("graph:"))
async def on_graph(cb: CallbackQuery):
    eventid = cb.data.split(":")[1]
    rec = await load(cb, eventid)
    if not rec:
        return
    await cb.answer("Рисую график…")
    try:
        png = await make_graph(eventid)
    except Exception as e:
        log.exception("graph")
        await cb.message.reply(f"Не смог нарисовать график: {html.escape(str(e)[:200])}")
        return
    if not png:
        await cb.message.reply("У этого алерта нет числовых данных для графика.")
        return
    await cb.message.reply_photo(BufferedInputFile(png, "graph.png"), caption="Последние 3 часа")


async def make_graph(eventid: str) -> bytes | None:
    ev = await zbx.call("event.get", {"eventids": eventid, "output": ["objectid"]})
    if not ev:
        return None
    tr = await zbx.call("trigger.get", {"triggerids": ev[0]["objectid"], "output": ["triggerid"],
                                         "selectItems": ["itemid", "name", "value_type", "units"]})
    items = [i for i in (tr[0]["items"] if tr else []) if i["value_type"] in ("0", "3")][:3]
    if not items:
        return None
    since = int(time.time()) - 3 * 3600
    series = []
    for it in items:
        hist = await zbx.call("history.get", {"history": int(it["value_type"]), "itemids": it["itemid"],
                                               "time_from": since, "sortfield": "clock", "sortorder": "ASC",
                                               "output": ["clock", "value"]})
        series.append((it, [(int(h["clock"]), float(h["value"])) for h in hist]))
    return await asyncio.to_thread(_draw_graph, series)  # рисование не держит вебхук и кнопки


def _draw_graph(series) -> bytes:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(len(series), 1, figsize=(9, 2.6 * len(series)), squeeze=False)
    for ax, (it, pts) in zip(axes[:, 0], series):
        xs = [datetime.fromtimestamp(t, TZ) for t, _ in pts]
        ys = [v for _, v in pts]
        unit = it["units"]
        if unit == "bps":
            ys, unit = [y / 1e6 for y in ys], "Мбит/с"
        elif unit == "s":
            ys, unit = [y * 1000 for y in ys], "мс"
        ax.plot(xs, ys, linewidth=1.6)
        ax.set_title(f"{it['name']} ({unit})" if unit else it["name"], fontsize=10)
        ax.grid(alpha=0.3)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=TZ))
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110)
    plt.close(fig)
    return buf.getvalue()


# ---------- команды ----------
async def last_values(hosts: list[str], keys: list[str]) -> dict:
    hs = await zbx.call("host.get", {"output": ["hostid", "host"], "filter": {"host": hosts}})
    if not hs:
        return {}
    its = await zbx.call("item.get", {"hostids": [h["hostid"] for h in hs],
                                      "output": ["hostid", "key_", "lastvalue", "lastclock"],
                                      "filter": {"key_": keys}})
    names = {h["hostid"]: h["host"] for h in hs}
    return {(names[i["hostid"]], i["key_"]): i for i in its}


LOAD_MAX_AGE = 180  # загрузка считается раз в минуту; старше 3 минут — роутер уже молчит, не показываем


def fresh(item, max_age=600):
    return item and int(item.get("lastclock") or 0) > time.time() - max_age


@router.message(Command("status"))
async def cmd_status(m: Message):
    if not allowed(m.from_user.id):
        return
    try:
        hosts = [h for s in SITES for h in s["hosts"]]
        keys = [KEY_ISP_ACTIVE, KEY_ISP1_UTIL, KEY_ISP2_UTIL] + ([KEY_ISP_STATE] if KEY_ISP_STATE else [])
        v = await last_values(hosts, keys) if hosts else {}
        lines = [f"📡 <b>Сейчас, {now_hm()}</b>"]
        for s in SITES:
            active = None
            for h in s["hosts"]:
                it = v.get((h, KEY_ISP_ACTIVE))
                if fresh(it):
                    active = it["lastvalue"]
                    break
            main = s["hosts"][0]
            u1, u2 = v.get((main, KEY_ISP1_UTIL)), v.get((main, KEY_ISP2_UTIL))
            act = {"1": "ISP1 (основной)", "2": "⚠️ ISP2 (резерв)",
                   "0": "❔ не удалось определить"}.get(active, "нет данных")
            for h in s["hosts"]:  # если есть код состояния — показываем с причиной
                st = v.get((h, KEY_ISP_STATE)) if KEY_ISP_STATE else None
                if fresh(st) and st["lastvalue"] in STATE_TEXT:
                    act = STATE_TEXT[st["lastvalue"]]
                    break
            load = ""
            if fresh(u1, LOAD_MAX_AGE) and fresh(u2, LOAD_MAX_AGE):
                load = f"\n   загрузка: ISP1 {float(u1['lastvalue']):.0f}%, ISP2 {float(u2['lastvalue']):.0f}% от тарифа"
            lines.append(f"\n<b>{html.escape(s['title'])}</b>: сидим на {act}{load}")
        for net in NETS:
            keys = [k for k in (net["rtt"], net["loss"], net["vup"], net["vrtt"], KEY_INET_RTT, KEY_INET_LOSS) if k]
            n = await last_values([net["host"]], keys) if keys else {}
            g, gl, label = n.get((net["host"], net["rtt"])), n.get((net["host"], net["loss"])), PING_LABEL
            if fresh(n.get((net["host"], KEY_INET_RTT))):  # пинг через текущего провайдера точнее
                g, gl = n[(net["host"], KEY_INET_RTT)], n.get((net["host"], KEY_INET_LOSS))
                label = "Интернет"
            rc, rr = n.get((net["host"], net["vup"])), n.get((net["host"], net["vrtt"]))
            src = f" из {html.escape(net['from'])}" if net["from"] else ""
            lines.append(f"\n🌐 <b>Связь{src}</b> (через текущего провайдера)")
            if not (fresh(g) or fresh(rc)):
                lines.append("   нет данных")
            if fresh(g):
                lines.append(f"   {html.escape(label)}: {float(g['lastvalue']) * 1000:.0f} мс"
                             + (f", потери {float(gl['lastvalue']):.0f}%" if fresh(gl) else ""))
            if fresh(rc):
                total = f" из {VOIP_TOTAL}" if VOIP_TOTAL else ""
                lines.append(f"   ☎️ {html.escape(VOIP_LABEL)}: отвечает {float(rc['lastvalue']):.0f}{total}"
                             + (f", пинг {float(rr['lastvalue']) * 1000:.0f} мс" if fresh(rr) else ""))
        found = await peers.find_items(zbx)
        if found:
            lines += ["", peers.title()] + peers.status_lines(found)
        probs = await zbx.call("problem.get", {"output": ["eventid", "acknowledged"], "severities": [2, 3, 4, 5]})
        unacked = sum(1 for x in probs if x["acknowledged"] == "0")
        lines.append(f"\n🚨 Открытых проблем: {len(probs)}" + (f", не принято: {unacked}" if unacked else ""))
        await m.answer("\n".join(lines))
    except Exception as e:
        log.exception("status")
        await m.answer(f"Не смог достучаться до Zabbix: {html.escape(str(e)[:200])}")


@router.message(Command("problems"))
async def cmd_problems(m: Message):
    if not allowed(m.from_user.id):
        return
    try:
        probs = await zbx.call("problem.get", {"output": ["eventid", "name", "severity", "clock", "acknowledged"],
                                               "severities": [2, 3, 4, 5], "sortfield": ["eventid"],
                                               "sortorder": "DESC", "limit": 20})
    except Exception as e:
        await m.answer(f"Не смог достучаться до Zabbix: {html.escape(str(e)[:200])}")
        return
    if not probs:
        await m.answer("✅ Проблем нет")
        return
    out = ["🚨 <b>Открытые проблемы</b>"]
    for x in probs:
        since = datetime.fromtimestamp(int(x["clock"]), TZ).strftime("%d.%m %H:%M")
        mark = "👀" if x["acknowledged"] == "1" else "❗"
        out.append(f"{SEV.get(int(x['severity']), '⚪')} {mark} {html.escape(x['name'])} — с {since}")
    await m.answer("\n".join(out))


_report_lock = asyncio.Lock()
REPORT_RETRY_DELAYS = (300, 900, 1800, 3600, 3600, 3600, 3600)  # не ушёл — повторяем, всего около 5 часов
LAST_REPORT_FILE = os.path.join(os.path.dirname(DB_PATH) or ".", "last_report")


async def send_report(chat_id: int, hours: int = 0):
    async with _report_lock:  # два /report подряд не собираются параллельно
        caption, png, full = await build_report(zbx, TZ, hours or REPORT_HOURS)
        if png and len(full) <= 1020:
            await tg(bot.send_photo, chat_id, BufferedInputFile(png, "report.png"), caption=full)
        else:
            await tg(bot.send_message, chat_id, cut_lines(full, 4000))
            if png:
                await tg(bot.send_photo, chat_id, BufferedInputFile(png, "report.png"))


@router.message(Command("report"))
async def cmd_report(m: Message):
    if not allowed(m.from_user.id):
        return
    # «/report 1», «/report@bot 1», «/report 1@bot» — убираем упоминание бота где угодно
    arg = re.sub(r"@\w+", " ", m.text or "").split()[1:]
    hours = int(arg[0]) * 24 if arg and arg[0].isdigit() else 0  # /report 1 = за сутки
    if _report_lock.locked():
        await m.answer("Уже собираю отчёт, подожди минуту")
        return
    try:
        await send_report(m.chat.id, hours)
    except Exception as e:
        log.exception("report")
        await m.answer(f"Не смог собрать отчёт: {html.escape(str(e)[:200])}")


async def report_loop():
    if not REPORT_TIME:
        return
    hh, mm = (int(x) for x in REPORT_TIME.split(":"))
    if REPORT_DAYS in ("daily", "*", ""):
        days = set(range(7))
    else:
        days = {_WD[d.strip()[:3]] for d in REPORT_DAYS.split(",") if d.strip()[:3] in _WD}
    if not days:
        log.error("REPORT_DAYS=%r: не понял дни недели, отчёт выключен", REPORT_DAYS)
        return
    def last_sent() -> float:
        try:
            with open(LAST_REPORT_FILE) as f:
                return float(f.read().strip() or 0)
        except (OSError, ValueError):
            return 0.0

    async def run():
        for delay in (*REPORT_RETRY_DELAYS, None):
            try:
                await send_report(CHAT_ID)
                break
            except Exception:
                log.exception("scheduled report")
            if delay is None:
                log.error("отчёт так и не отправился, следующий — по расписанию")
                return
            log.info("повторю отчёт через %s мин", delay // 60)
            await asyncio.sleep(delay)
        try:
            with open(LAST_REPORT_FILE, "w") as f:
                f.write(str(time.time()))
        except OSError:
            log.exception("last_report")

    # бот перезапускался как раз во время отчёта — дошлём, если с плановой отправки прошло меньше 6 часов
    now = datetime.now(TZ)
    prev = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    while prev > now or prev.weekday() not in days:
        prev -= timedelta(days=1)
    if (now - prev).total_seconds() < 6 * 3600 and last_sent() < prev.timestamp():
        log.info("отчёт за %s не был отправлен, отправляю сейчас", prev)
        await run()
    while True:
        now = datetime.now(TZ)
        nxt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        while nxt <= now or nxt.weekday() not in days:
            nxt += timedelta(days=1)
        log.info("следующий отчёт: %s", nxt)
        await asyncio.sleep((nxt - now).total_seconds())
        await run()


@router.message(Command("id"))
async def cmd_id(m: Message):
    await m.answer(f"chat_id: <code>{m.chat.id}</code>\nтвой user_id: <code>{m.from_user.id}</code>")


@router.message(Command("start", "help"))
async def cmd_help(m: Message):
    await m.answer("Я шлю алерты Zabbix сюда.\n/status — какой провайдер сейчас и загрузка\n"
                   "/problems — открытые проблемы\n/report — отчёт за неделю (/report 1 — за сутки)\n/id — показать chat_id")


# ---------- запуск ----------
async def cleanup_loop():
    while True:
        try:
            await db.cleanup(int(time.time()) - 30 * 86400)
        except Exception:
            log.exception("cleanup")
        await asyncio.sleep(6 * 3600)


def drop_privileges():
    """Стартуем от root, чиним права на папку с базой (bind mount Docker создаёт от root)
    и дальше работаем от обычного пользователя."""
    if os.getuid() != 0:
        return
    uid, gid = int(os.environ.get("RUN_UID", "1000")), int(os.environ.get("RUN_GID", "1000"))
    data_dir = os.path.dirname(DB_PATH) or "."
    os.makedirs(data_dir, exist_ok=True)
    for root, dirs, files in os.walk(data_dir):
        for name in [root] + [os.path.join(root, f) for f in dirs + files]:
            os.chown(name, uid, gid)
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)


async def main():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    await db.init()
    app = web.Application()
    app.router.add_post("/zabbix", handle_zabbix)
    app.router.add_get("/health", lambda r: web.Response(text="ok"))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", 8080).start()
    log.info("webhook слушает :8080/zabbix")

    dp = Dispatcher()
    dp.include_router(router)
    await bot.delete_webhook(drop_pending_updates=False)
    bg = [asyncio.create_task(cleanup_loop()), asyncio.create_task(report_loop())]  # noqa: F841
    try:
        await dp.start_polling(bot)
    finally:
        await zbx.close()
        await runner.cleanup()


if __name__ == "__main__":
    drop_privileges()
    asyncio.run(main())
