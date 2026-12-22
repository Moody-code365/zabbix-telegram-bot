"""Мелкие помощники для понятного текста в сообщениях."""
import re


def zbx_dur(text: str) -> str:
    """Длительность от Zabbix («6h 0m 11s», «1d 2h 3m», «45s») -> «6 ч 0 мин», «1 д 2 ч», «меньше минуты»."""
    parts = re.findall(r"(\d+)\s*([dhms])", text or "")
    if not parts:
        return (text or "").strip()
    sec = sum(int(n) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[u] for n, u in parts)
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d} д {h} ч"
    if h:
        return f"{h} ч {m} мин"
    return f"{m} мин" if m else "меньше минуты"


def clean_opdata(text: str) -> str:
    """«ISP2 (2), ISP2 (2)» -> «ISP2»: убираем числовые коды в скобках и повторы."""
    out = []
    for part in (text or "").split(","):
        part = re.sub(r"\s*\(\d+\)", "", part).strip()
        if part and part not in out:
            out.append(part)
    return ", ".join(out)
