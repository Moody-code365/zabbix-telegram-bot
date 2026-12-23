"""Пинг до удалённых площадок (например, второго офиса) с хоста Zabbix.

PEER_PINGS="Офис 2 ISP1=router-office2@203.0.113.10;Офис 2 ISP2=router-office2@198.51.100.20"
Бот сам находит на хосте ICMP-элементы, в ключе которых есть этот адрес:
icmppingsec[...] — задержка, icmppingloss[...] — потери, icmpping[...] — отвечает ли.
Необязательно: link.up[адрес] — есть ли связь вообще (пинг или SNMP). Если он есть, «пинг не проходит»
не выдаётся за «площадка не отвечает»: пинг могут резать по дороге, когда роутер при этом жив.
"""
import html
import time

from config import PEER_FROM, PEER_PINGS


def _parse(raw: str) -> list[dict]:
    out = []
    for part in raw.split(";"):
        if "=" not in part or "@" not in part:
            continue
        label, target = part.split("=", 1)
        host, addr = target.split("@", 1)
        if label.strip() and host.strip() and addr.strip():
            out.append({"label": label.strip(), "host": host.strip(), "addr": addr.strip()})
    return out


PEERS = _parse(PEER_PINGS)


async def find_items(zbx) -> list[dict]:
    """Для каждой цели: label + элементы rtt / loss / up / link (какие нашлись)."""
    if not PEERS:
        return []
    hosts = sorted({p["host"] for p in PEERS})
    hs = await zbx.call("host.get", {"output": ["hostid", "host"], "filter": {"host": hosts}})
    ids = {h["host"]: h["hostid"] for h in hs}
    res = []
    for p in PEERS:
        hid = ids.get(p["host"])
        found = {"label": p["label"], "rtt": None, "loss": None, "up": None, "link": None}
        if hid:
            its = await zbx.call("item.get", {"hostids": hid, "search": {"key_": p["addr"]}, "filter": {"status": 0},
                                              "output": ["itemid", "key_", "value_type", "lastvalue", "lastclock"]})
            for it in its:
                k = it["key_"]
                if k.startswith("icmppingsec"):
                    found["rtt"] = it
                elif k.startswith("icmppingloss"):
                    found["loss"] = it
                elif k.startswith("icmpping["):
                    found["up"] = it
                elif k.startswith("link.up["):
                    found["link"] = it
        res.append(found)
    return res


def _fresh(it, max_age=600):
    return it and int(it.get("lastclock") or 0) > time.time() - max_age


def _ping_blocked(f) -> bool:
    """Пинг не проходит, но связь с площадкой есть."""
    return bool(_fresh(f["up"]) and f["up"]["lastvalue"] == "0"
                and _fresh(f["link"]) and f["link"]["lastvalue"] == "1")


def title() -> str:
    return f"📶 <b>Пинг до площадок</b>" + (f" (из {html.escape(PEER_FROM)})" if PEER_FROM else "")


def status_lines(found: list[dict]) -> list[str]:
    lines = []
    for f in found:
        if _ping_blocked(f):
            lines.append(f"• {html.escape(f['label'])}: связь есть, но пинг не проходит")
            continue
        parts = []
        if _fresh(f["up"]) and f["up"]["lastvalue"] == "0":
            parts.append("❌ не отвечает")
        if _fresh(f["rtt"]) and float(f["rtt"]["lastvalue"]) > 0:
            parts.append(f"{float(f['rtt']['lastvalue']) * 1000:.0f} мс")
        if _fresh(f["loss"]):
            parts.append(f"потери {float(f['loss']['lastvalue']):.0f}%")
        if not parts and _fresh(f["up"]):
            parts.append("отвечает")
        lines.append(f"• {html.escape(f['label'])}: " + (", ".join(parts) if parts else "нет данных"))
    return lines
