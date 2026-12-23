"""Все настройки берутся из переменных окружения (.env). В коде нет ничего про конкретный офис."""
import os
import re
from zoneinfo import ZoneInfo


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _int(name: str, default: int) -> int:
    raw = _env(name, str(default)) or str(default)
    try:
        return int(raw)
    except ValueError:
        raise SystemExit(f"{name}={raw!r} в .env: нужно целое число") from None


def _sites(raw: str) -> list[dict]:
    """SITES="Офис 1=router1;Офис 2=router2,router2-backup"
    Первый хост площадки — основной (с него берётся загрузка), остальные — запасные пути опроса."""
    out = []
    for part in raw.split(";"):
        if "=" not in part:
            continue
        title, hosts = part.split("=", 1)
        hs = [h.strip() for h in hosts.split(",") if h.strip()]
        if title.strip() and hs:
            out.append({"title": title.strip(), "hosts": hs})
    return out


BOT_TOKEN = _env("BOT_TOKEN")
CHAT_ID = _int("CHAT_ID", 0)
ZBX_URL = _env("ZBX_URL")
ZBX_TOKEN = _env("ZBX_TOKEN")
WEBHOOK_SECRET = _env("WEBHOOK_SECRET")
try:
    ALLOWED = {int(x) for x in _env("ALLOWED_USER_IDS").replace(" ", "").split(",") if x}
except ValueError:
    raise SystemExit("ALLOWED_USER_IDS в .env: нужны числа через запятую") from None
TZ = ZoneInfo(_env("TZ", "UTC") or "UTC")
DB_PATH = _env("DB_PATH", "/data/bot.db")
BOT_ZBX_USER = _env("BOT_ZBX_USER", "telegram-bot")
MORNING_HOUR = _int("MORNING_HOUR", 9)

REPORT_TIME = _env("REPORT_TIME", "02:00")           # пусто = отчёт выключен
if REPORT_TIME and not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", REPORT_TIME):
    raise SystemExit(f"REPORT_TIME={REPORT_TIME!r} в .env: нужно время от 00:00 до 23:59 или пусто")
REPORT_DAYS = _env("REPORT_DAYS", "fri").lower()     # mon..sun через запятую или daily
REPORT_HOURS = _int("REPORT_HOURS", 168)      # 168 = неделя

# Площадки и ключи элементов данных
SITES = _sites(_env("SITES"))
KEY_ISP_ACTIVE = _env("KEY_ISP_ACTIVE", "isp.active")   # 1 = ISP1, 2 = ISP2
KEY_ISP1_UTIL = _env("KEY_ISP1_UTIL", "isp1.util")      # % от тарифа
KEY_ISP2_UTIL = _env("KEY_ISP2_UTIL", "isp2.util")
# Необязательно: код состояния с причиной (см. zabbix/isp-state.js). Пусто — не используется
KEY_ISP_STATE = _env("KEY_ISP_STATE", "isp.state")
STATE_TEXT = {
    # без пояснений: только провайдер; причина — лишь когда определить нельзя
    "1": "ISP1 (основной)", "11": "ISP1 (основной)", "21": "ISP1 (основной)", "31": "ISP1 (основной)",
    "2": "⚠️ ISP2 (резерв)", "12": "⚠️ ISP2 (резерв)", "22": "⚠️ ISP2 (резерв)", "32": "⚠️ ISP2 (резерв)",
    "0": "❔ непонятно: трафик низкий на обоих, оба доступны",
    "8": "❔ непонятно: трафика мало, оба доступны",
    "9": "❔ непонятно: трафик идёт по обоим",
    "40": "❔ непонятно: оба провайдера недоступны",
}

# Проверки интернета по площадкам (необязательно): см. _nets() ниже и .env.example
PING_LABEL = _env("PING_LABEL", "Интернет")   # что пингуем, например Google
# Пинг и потери через того провайдера, на котором офис сейчас (см. docs/zabbix-setup.md).
# Если такие элементы есть на хосте проверок, /status и отчёт берут их вместо PING_*_KEY
KEY_INET_RTT = _env("KEY_INET_RTT", "inet.rtt")
KEY_INET_LOSS = _env("KEY_INET_LOSS", "inet.loss")

# Пинг до других площадок (необязательно): "Название=хост@адрес;..." — см. bot/peers.py
PEER_PINGS = _env("PEER_PINGS")
PEER_FROM = _env("PEER_FROM")          # откуда пингуем (где стоит Zabbix)

# Телефония / любой сервис из нескольких узлов (необязательно)
VOIP_LABEL = _env("VOIP_LABEL", "Телефония")
VOIP_TOTAL = _int("VOIP_TOTAL", 0)


def _nets() -> list[dict]:
    """Источники проверок интернета: NET_* — первый, NET2_*, NET3_* … — следующие площадки.
    У каждого: хост, откуда пингуем, ключи пинга/потерь и сервиса из нескольких узлов."""
    out = []
    for n in ("", "2", "3", "4", "5"):
        host = _env(f"NET{n}_HOST")
        if not host:
            continue
        out.append({
            "host": host,
            "from": _env(f"NET{n}_FROM") or _env(f"PING{n}_FROM"),
            "rtt": _env(f"PING{n}_RTT_KEY"),
            "loss": _env(f"PING{n}_LOSS_KEY"),
            "vup": _env(f"VOIP{n}_UP_KEY"),
            "vrtt": _env(f"VOIP{n}_RTT_KEY"),
        })
    return out


NETS = _nets()


def missing() -> list[str]:
    return [n for n, v in (("BOT_TOKEN", BOT_TOKEN), ("CHAT_ID", CHAT_ID), ("ZBX_URL", ZBX_URL),
                           ("ZBX_TOKEN", ZBX_TOKEN)) if not v]
