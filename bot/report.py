"""Ежедневный отчёт: что было за последние 24 часа."""
import html
import io
import time
from datetime import datetime

SEV_EMOJI = {2: "🟡", 3: "🟠", 4: "🔴", 5: "⛔"}

from config import (KEY_ISP1_UTIL, KEY_ISP2_UTIL, KEY_ISP_ACTIVE, NET_HOST, PING_LABEL,
                    PING_LOSS_KEY, PING_RTT_KEY, SITES, VOIP_LABEL, VOIP_RTT_KEY, VOIP_TOTAL,
                    VOIP_UP_KEY)


WD = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]


def fmt_dur(sec: int) -> str:
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m = rem // 60
    if h:
        return f"{h} ч {m} мин"
    return f"{max(m, 1)} мин"


async def _items(zbx, host: str, keys: list[str]) -> dict:
    hs = await zbx.call("host.get", {"output": ["hostid"], "filter": {"host": [host]}})
    if not hs:
        return {}
    its = await zbx.call("item.get", {"hostids": hs[0]["hostid"], "output": ["itemid", "key_", "value_type"],
                                      "filter": {"key_": keys}})
    return {i["key_"]: i for i in its}


async def _hist(zbx, item: dict | None, since: int) -> list[tuple[int, float]]:
    if not item:
        return []
    h = await zbx.call("history.get", {"history": int(item["value_type"]), "itemids": item["itemid"],
                                       "time_from": since, "sortfield": "clock", "sortorder": "ASC",
                                       "output": ["clock", "value"]})
    return [(int(x["clock"]), float(x["value"])) for x in h]


def _time_on(values: list[tuple[int, float]], target: float, until: int) -> int:
    """Сколько секунд показатель был равен target (по шагам истории)."""
    total = 0
    for (t, v), nxt in zip(values, values[1:] + [(until, None)]):
        if v == target:
            total += min(nxt[0] - t, 600)  # дырку в данных больше 10 мин не считаем
    return total


async def build_report(zbx, tz, hours: int = 24):
    until = int(time.time())
    since = until - hours * 3600
    problems_text, issues = [], []

    # --- проблемы за период ---
    evs = await zbx.call("event.get", {"source": 0, "object": 0, "value": 1, "time_from": since,
                                       "severities": [2, 3, 4, 5],
                                       "output": ["eventid", "name", "severity", "clock", "r_eventid"],
                                       "sortfield": ["clock"], "sortorder": "ASC"})
    rids = [e["r_eventid"] for e in evs if e["r_eventid"] != "0"]
    rec = {}
    if rids:
        for r in await zbx.call("event.get", {"eventids": rids, "output": ["eventid", "clock"]}):
            rec[r["eventid"]] = int(r["clock"])
    rows = []
    for e in evs:
        start = int(e["clock"])
        end = rec.get(e["r_eventid"], until)
        rows.append({"name": e["name"], "sev": int(e["severity"]), "dur": end - start,
                     "open": e["r_eventid"] == "0", "start": start})
    worst = max((r["sev"] for r in rows), default=0)
    if rows:
        top = sorted(rows, key=lambda r: (-r["sev"], -r["dur"]))[:5]
        for r in top:
            st = datetime.fromtimestamp(r["start"], tz).strftime("%H:%M" if hours <= 24 else "%d.%m %H:%M")
            tail = "ещё не решено" if r["open"] else fmt_dur(r["dur"])
            problems_text.append(f"{SEV_EMOJI.get(r['sev'], '⚪')} {r['name']} — с {st}, {tail}")
        if len(rows) > 5:
            problems_text.append(f"…и ещё {len(rows) - 5}")

    # --- провайдеры ---
    site_lines, chart, per_day_isp2 = [], [], {}
    clocks = []  # когда вообще были данные (для «нет данных»)
    for s in SITES:
        its = await _items(zbx, s["hosts"][0], [KEY_ISP_ACTIVE, KEY_ISP1_UTIL, KEY_ISP2_UTIL])
        act = await _hist(zbx, its.get(KEY_ISP_ACTIVE), since)
        u1 = await _hist(zbx, its.get(KEY_ISP1_UTIL), since)
        u2 = await _hist(zbx, its.get(KEY_ISP2_UTIL), since)
        on2 = _time_on(act, 2.0, until)
        clocks += [t for t, _ in act + u1 + u2]
        for (t, v), nxt in zip(act, act[1:] + [(until, None)]):
            if v == 2.0:
                d = datetime.fromtimestamp(t, tz).date()
                per_day_isp2.setdefault(d, {}).setdefault(s["title"], 0)
                per_day_isp2[d][s["title"]] += min(nxt[0] - t, 600)
        p1 = max((v for _, v in u1), default=None)
        p2 = max((v for _, v in u2), default=None)
        line = f"<b>{html.escape(s['title'])}</b>: "
        if not (act or u1 or u2):
            line += "нет данных"
        else:
            line += f"на резерве ISP2 {fmt_dur(on2)}" if on2 >= 300 else "всё время на ISP1"
        if p1 is not None:
            line += f"; пик загрузки ISP1 {p1:.0f}%"
        if p2 is not None:
            line += f", ISP2 {p2:.0f}%"
        site_lines.append(line)
        if on2 >= 300:
            issues.append(f"{s['title']} сидел на резерве {fmt_dur(on2)}")
        if p1 is not None and p1 >= 95:
            issues.append(f"{s['title']}: ISP1 упирался в тариф ({p1:.0f}%)")
        chart.append((s["title"], u1, u2))

    # --- интернет и телефония ---
    keys = [k for k in (PING_RTT_KEY, PING_LOSS_KEY, VOIP_UP_KEY, VOIP_RTT_KEY) if k]
    net = await _items(zbx, NET_HOST, keys) if NET_HOST and keys else {}
    g = await _hist(zbx, net.get(PING_RTT_KEY), since)
    gl = await _hist(zbx, net.get(PING_LOSS_KEY), since)
    rc = await _hist(zbx, net.get(VOIP_UP_KEY), since)
    rr = await _hist(zbx, net.get(VOIP_RTT_KEY), since)
    clocks += [t for t, _ in g + rc]
    first = min(clocks) if clocks else None
    data_days = {datetime.fromtimestamp(t, tz).date() for t in clocks}
    covered = (until - first) if first else 0
    partial = first is None or covered < (until - since) * 0.9
    net_lines = []
    if g:
        avg = sum(v for _, v in g if v > 0) / max(1, sum(1 for _, v in g if v > 0)) * 1000
        net_lines.append(f"🌐 {PING_LABEL}: в среднем {avg:.0f} мс, худшие потери {max(v for _, v in gl):.0f}%"
                         if gl else f"🌐 {PING_LABEL}: в среднем {avg:.0f} мс")
    if rc:
        mn = min(v for _, v in rc)
        txt = f"☎️ {VOIP_LABEL}: минимум отвечало {mn:.0f}" + (f" из {VOIP_TOTAL}" if VOIP_TOTAL else "")
        if rr:
            txt += f", средний пинг {sum(v for _, v in rr) / len(rr) * 1000:.0f} мс"
        net_lines.append(txt)

    # --- вердикт ---
    big = [r for r in rows if r["sev"] >= 4]
    word = "День" if hours <= 24 else "Неделя" if hours == 168 else "Период"
    if partial:
        word = "За это время"
    if first is None and not rows:
        verdict = "🤷 Данных за этот период нет"
    elif big:
        verdict = f"😬 {word} не очень: " + "; ".join(dict.fromkeys(r["name"] for r in big[:3]))
    elif issues:
        verdict = "🤏 В целом норм, но: " + "; ".join(issues)
    elif rows:
        verdict = f"🙂 {word}: нормально, было {len(rows)} мелких алертов"
    else:
        verdict = f"✅ {word}: спокойно, проблем не было"

    day = datetime.fromtimestamp(since, tz).strftime("%d.%m %H:%M")
    day2 = datetime.fromtimestamp(until, tz).strftime("%d.%m %H:%M")
    period = "неделю" if hours == 168 else (f"{hours // 24} дн" if hours % 24 == 0 and hours > 24 else f"{hours} ч")
    text = [f"📋 <b>Отчёт за {period}</b> ({day} — {day2})"]
    if partial and first:
        text.append(f"⚠️ Данные есть только с {datetime.fromtimestamp(first, tz):%d.%m %H:%M} "
                    f"(за {fmt_dur(covered)}), раньше мониторинга не было")
    text += ["", verdict, ""]
    text += site_lines
    if hours > 48:
        text += ["", "<b>По дням:</b>"]
        d0 = datetime.fromtimestamp(since, tz).date()
        d1 = datetime.fromtimestamp(until, tz).date()
        d = d0
        from datetime import timedelta
        while d <= d1:
            cnt = [r for r in rows if datetime.fromtimestamp(r["start"], tz).date() == d]
            big_d = sum(1 for r in cnt if r["sev"] >= 4)
            res = {k: v for k, v in per_day_isp2.get(d, {}).items() if v >= 300}
            parts = []
            if cnt:
                parts.append(f"алертов {len(cnt)}" + (f" (серьёзных {big_d})" if big_d else ""))
            for k, v in res.items():
                parts.append(f"{k} на резерве {fmt_dur(v)}")
            if d not in data_days and not cnt:
                text.append(f"⚪ {WD[d.weekday()]} {d:%d.%m}: нет данных")
            else:
                mark = "🔴" if big_d else ("🟡" if parts else "✅")
                text.append(f"{mark} {WD[d.weekday()]} {d:%d.%m}: " + ("; ".join(parts) if parts else "тихо"))
            d += timedelta(days=1)
    if net_lines:
        text += [""] + net_lines
    text += ["", f"🚨 Алертов за период: {len(rows)}"]
    text += problems_text
    png = _chart(chart, tz)
    return "\n".join(text)[:1020], png, "\n".join(text)


def _chart(chart, tz) -> bytes | None:
    if not any(u1 or u2 for _, u1, u2 in chart):
        return None
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(len(chart), 1, figsize=(12, 3.2 * len(chart)), squeeze=False)
    for ax, (title, u1, u2) in zip(axes[:, 0], chart):
        for data, label in ((u1, "ISP1"), (u2, "ISP2")):
            if data:
                ax.plot([datetime.fromtimestamp(t, tz) for t, _ in data], [v for _, v in data],
                        linewidth=1.4, label=label)
        ax.axhline(95, linestyle="--", linewidth=1, alpha=0.5)
        ax.set_ylim(0, 105)
        ax.set_title(f"{title}: загрузка от тарифа, %", fontsize=11)
        ax.grid(alpha=0.3)
        ax.legend(loc="upper left")
        span = (data[-1][0] - data[0][0]) if data else 0
        fmt = "%d.%m" if span > 2 * 86400 else "%H:%M"
        ax.xaxis.set_major_formatter(mdates.DateFormatter(fmt, tz=tz))
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110)
    plt.close(fig)
    return buf.getvalue()
