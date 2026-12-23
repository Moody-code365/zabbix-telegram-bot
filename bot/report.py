"""Отчёт по расписанию (по умолчанию неделя): проблемы, провайдеры, связь, график загрузки."""
import asyncio
import bisect
import html
import io
import time
from datetime import datetime, timedelta

import peers
from config import (KEY_INET_LOSS, KEY_INET_RTT, KEY_ISP1_UTIL, KEY_ISP2_UTIL, KEY_ISP_ACTIVE,
                    NETS, PING_LABEL, SITES, VOIP_LABEL, VOIP_TOTAL)


SEV_EMOJI = {2: "🟡", 3: "🟠", 4: "🔴", 5: "⛔"}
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


def _ping_blocked(up: list[tuple[int, float]], link: list[tuple[int, float]], step: int = 90):
    """Проверка «в момент t пинг не проходил, но связь была». Измерения идут раз в минуту, но не секунда в секунду."""
    down = [t for t, v in up if v == 0.0]
    alive = [t for t, v in link if v == 1.0]

    def near(ts, t):
        i = bisect.bisect_left(ts, t - step)
        return i < len(ts) and ts[i] <= t + step

    return lambda t: near(down, t) and near(alive, t)


async def build_report(zbx, tz, hours: int = 24):
    until = int(time.time())
    since = until - hours * 3600
    problems_text, issues = [], []

    # --- проблемы за период ---
    evs = await zbx.call("event.get", {"source": 0, "object": 0, "value": 1, "time_from": since,
                                       "severities": [2, 3, 4, 5],
                                       "output": ["eventid", "name", "severity", "clock", "r_eventid"],
                                       "sortfield": ["clock"], "sortorder": "ASC"})
    # проблемы, начавшиеся раньше периода: ещё открытые или закрывшиеся уже внутри периода
    older = await zbx.call("event.get", {"source": 0, "object": 0, "value": 1, "time_from": since - 30 * 86400,
                                         "time_till": since - 1, "severities": [2, 3, 4, 5],
                                         "output": ["eventid", "name", "severity", "clock", "r_eventid"]})
    rids = [e["r_eventid"] for e in evs + older if e["r_eventid"] != "0"]
    rec = {}
    if rids:
        for r in await zbx.call("event.get", {"eventids": rids, "output": ["eventid", "clock"]}):
            rec[r["eventid"]] = int(r["clock"])
    rows = []
    for e in older:
        end = rec.get(e["r_eventid"], until) if e["r_eventid"] != "0" else until
        if end >= since:
            evs.append(e)
    for e in evs:
        start = max(int(e["clock"]), since)  # длительность считаем только внутри периода
        end = rec.get(e["r_eventid"], until)
        rows.append({"name": e["name"], "sev": int(e["severity"]), "dur": end - start,
                     "open": e["r_eventid"] == "0", "start": start, "before": int(e["clock"]) < since})
    worst = max((r["sev"] for r in rows), default=0)
    if rows:
        top = sorted(rows, key=lambda r: (-r["sev"], -r["dur"]))[:5]
        for r in top:
            st = datetime.fromtimestamp(r["start"], tz).strftime("%H:%M" if hours <= 24 else "%d.%m %H:%M")
            st = "начала периода" if r["before"] else st
            tail = "ещё не решено" if r["open"] else fmt_dur(r["dur"])
            problems_text.append(f"{SEV_EMOJI.get(r['sev'], '⚪')} {html.escape(r['name'])} — с {st}, {tail}")
        if len(rows) > 5:
            problems_text.append(f"…и ещё {len(rows) - 5}")

    # --- провайдеры ---
    site_lines, chart, per_day_isp2 = [], [], {}
    clocks = []  # когда вообще были данные (для «нет данных»)
    for s in SITES:
        its = await _items(zbx, s["hosts"][0], [KEY_ISP_ACTIVE, KEY_ISP1_UTIL, KEY_ISP2_UTIL])
        act = await _hist(zbx, its.get(KEY_ISP_ACTIVE), since)
        # запасные хосты (тот же роутер через другой адрес) — заполняют дырки, когда основной путь молчит
        for extra in s["hosts"][1:]:
            ex = await _items(zbx, extra, [KEY_ISP_ACTIVE])
            act = _merge(act, await _hist(zbx, ex.get(KEY_ISP_ACTIVE), since))
        u1 = await _hist(zbx, its.get(KEY_ISP1_UTIL), since)
        u2 = await _hist(zbx, its.get(KEY_ISP2_UTIL), since)
        on2 = _time_on(act, 2.0, until)
        unk = _time_on(act, 0.0, until)
        nodata = _no_data(act, since, until)
        clocks += [t for t, _ in act + u1 + u2]
        for (t, v), nxt in zip(act, act[1:] + [(until, None)]):
            if v == 2.0:
                d = datetime.fromtimestamp(t, tz).date()
                per_day_isp2.setdefault(d, {}).setdefault(s["title"], 0)
                per_day_isp2[d][s["title"]] += min(nxt[0] - t, 600)
        p1 = max((v for _, v in u1), default=None)
        p2 = max((v for _, v in u2), default=None)
        line = f"<b>{html.escape(s['title'])}</b>: "
        if not act:
            line += "нет данных о провайдере"
        else:
            parts = [f"на резерве ISP2 {fmt_dur(on2)}" if on2 >= 300 else ("всё время на ISP1" if unk < 300 and nodata < 600 else "на ISP1")]
            if unk >= 300:
                parts.append(f"непонятно {fmt_dur(unk)}")
            if nodata >= 600:
                parts.append(f"нет данных {fmt_dur(nodata)}")
            line += ", ".join(parts)
        if p1 is not None:
            line += f"; пик загрузки ISP1 {p1:.0f}%"
        if p2 is not None:
            line += f", ISP2 {p2:.0f}%"
        site_lines.append(line)
        if on2 >= 300:
            issues.append(f"{html.escape(s['title'])} сидел на резерве {fmt_dur(on2)}")
        if p1 is not None and p1 >= 95:
            issues.append(f"{html.escape(s['title'])}: ISP1 упирался в тариф ({p1:.0f}%)")
        chart.append((s["title"], u1, u2))

    # --- интернет и телефония, по каждой площадке ---
    net_lines = []
    for net in NETS:
        keys = [k for k in (net["rtt"], net["loss"], net["vup"], net["vrtt"], KEY_INET_RTT, KEY_INET_LOSS) if k]
        items = await _items(zbx, net["host"], keys) if keys else {}
        g = await _hist(zbx, items.get(net["rtt"]), since)
        gl = await _hist(zbx, items.get(net["loss"]), since)
        # пинг через текущего провайдера точнее; обычный — только там, где его ещё не было
        cur = await _hist(zbx, items.get(KEY_INET_RTT), since)
        g = _merge(cur, g)
        gl = _merge(await _hist(zbx, items.get(KEY_INET_LOSS), since), gl)
        rc = await _hist(zbx, items.get(net["vup"]), since)
        rr = await _hist(zbx, items.get(net["vrtt"]), since)
        clocks += [t for t, _ in g + rc]
        src = f" из {html.escape(net['from'])}" if net["from"] else ""
        net_lines += ["", f"🌐 <b>Связь{src}</b> (через текущего провайдера)"]
        if not (g or rc):
            net_lines.append("   нет данных")
        okg = [v for _, v in g if v > 0]
        if okg:
            txt = f"   {'Интернет' if cur else PING_LABEL}: в среднем {sum(okg) / len(okg) * 1000:.0f} мс"
            if gl:
                txt += f", худшие потери {max(v for _, v in gl):.0f}%"
            net_lines.append(txt)
        if rc:
            txt = f"   ☎️ {VOIP_LABEL}: минимум отвечало {min(v for _, v in rc):.0f}" + (f" из {VOIP_TOTAL}" if VOIP_TOTAL else "")
            okr = [v for _, v in rr if v > 0]
            if okr:
                txt += f", средний пинг {sum(okr) / len(okr) * 1000:.0f} мс"
            net_lines.append(txt)
    peer_lines = []
    for f in await peers.find_items(zbx):
        rtt = await _hist(zbx, f["rtt"], since)
        loss = await _hist(zbx, f["loss"], since)
        up = await _hist(zbx, f["up"], since)
        link = await _hist(zbx, f["link"], since)
        if link:  # пинг закрыт, а связь есть — это не потери и не падение
            blocked = _ping_blocked(up, link)
            loss = [(t, v) for t, v in loss if not blocked(t)]
            up = _merge(link, up)  # link.up точнее; пинг — только там, где link.up ещё не было
        parts = []
        okr = [v for _, v in rtt if v > 0]
        if okr:
            parts.append(f"в среднем {sum(okr) / len(okr) * 1000:.0f} мс, пик {max(okr) * 1000:.0f} мс")
        if loss:
            parts.append(f"средние потери {sum(v for _, v in loss) / len(loss):.1f}%")
        down = _time_on(up, 0.0, until) if up else 0
        if down >= 120:
            parts.append(f"не отвечал {fmt_dur(down)}")
            issues.append(f"{html.escape(f['label'])} не отвечал {fmt_dur(down)}")
        peer_lines.append(f"• {html.escape(f['label'])}: " + ("; ".join(parts) if parts else "нет данных"))
    first = min(clocks) if clocks else None
    data_days = {datetime.fromtimestamp(t, tz).date() for t in clocks}
    covered = (until - first) if first else 0
    partial = first is None or covered < (until - since) * 0.9
    # --- вердикт ---
    big = [r for r in rows if r["sev"] >= 4]
    word = "День" if hours <= 24 else "Неделя" if hours == 168 else "Период"
    if partial:
        word = "За это время"
    if first is None and not rows:
        verdict = "🤷 Данных за этот период нет"
    elif big:
        verdict = f"😬 {word} не очень: " + "; ".join(dict.fromkeys(html.escape(r["name"]) for r in big[:3]))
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
        while d <= d1:
            cnt = [r for r in rows if datetime.fromtimestamp(r["start"], tz).date() == d]
            big_d = sum(1 for r in cnt if r["sev"] >= 4)
            res = {k: v for k, v in per_day_isp2.get(d, {}).items() if v >= 300}
            parts = []
            if cnt:
                parts.append(f"алертов {len(cnt)}" + (f" (серьёзных {big_d})" if big_d else ""))
            for k, v in res.items():
                parts.append(f"{html.escape(k)} на резерве {fmt_dur(v)}")
            if d not in data_days and not cnt:
                text.append(f"⚪ {WD[d.weekday()]} {d:%d.%m}: нет данных")
            else:
                mark = "🔴" if big_d else ("🟡" if parts else "✅")
                text.append(f"{mark} {WD[d.weekday()]} {d:%d.%m}: " + ("; ".join(parts) if parts else "тихо"))
            d += timedelta(days=1)
    text += net_lines
    if peer_lines:
        text += ["", peers.title()] + peer_lines
    text += ["", f"🚨 Алертов за период: {len(rows)}"]
    text += problems_text
    png = await asyncio.to_thread(_chart, chart, tz, hours)  # matplotlib не держит бота
    full = "\n".join(text)
    return cut_lines(full, 1020), png, full


def cut_lines(text: str, limit: int) -> str:
    """Обрезает по целым строкам, чтобы не разрезать HTML-тег."""
    if len(text) <= limit:
        return text
    out, size = [], 0
    for line in text.split("\n"):
        if size + len(line) + 1 > limit - 2:
            break
        out.append(line)
        size += len(line) + 1
    return "\n".join(out + ["…"])


def _merge(a: list[tuple[int, float]], b: list[tuple[int, float]]) -> list[tuple[int, float]]:
    """Объединяет две истории одного показателя: точки b добавляются только туда, где у a дырка (> 3 мин)."""
    if not b:
        return a
    if not a:
        return b
    out = list(a)
    times = [t for t, _ in a]
    import bisect
    for t, v in b:
        i = bisect.bisect_left(times, t)
        near = [abs(times[j] - t) for j in (i - 1, i) if 0 <= j < len(times)]
        if not near or min(near) > 180:
            out.append((t, v))
    return sorted(out)


def _no_data(values: list[tuple[int, float]], since: int, until: int, gap: int = 600) -> int:
    """Сколько секунд не было данных: дырки длиннее gap после первых данных и хвост до конца периода.
    Время до начала мониторинга не считаем — про него говорит шапка отчёта."""
    if not values:
        return until - since
    total, prev = 0, values[0][0]
    for t, _ in values + [(until, None)]:
        if t - prev > gap:
            total += t - prev
        prev = t
    return total


HOURLY_AFTER_H = 48  # отчёты длиннее 48 ч рисуем по часам (среднее + пик), короче — поминутно


def _with_gaps(points: list[tuple[int, float]], max_gap: int):
    """Разрывает линию (NaN) там, где между точками дырка больше max_gap секунд."""
    xs, ys = [], []
    prev = None
    for t, v in points:
        if prev is not None and t - prev > max_gap:
            xs.append(prev + 1)
            ys.append(float("nan"))
        xs.append(t)
        ys.append(v)
        prev = t
    return xs, ys


def _hourly(points: list[tuple[int, float]]):
    """Среднее и максимум за каждый час: [(начало часа, среднее, пик)]."""
    buckets: dict[int, list[float]] = {}
    for t, v in points:
        buckets.setdefault(t - t % 3600, []).append(v)
    return [(h, sum(vs) / len(vs), max(vs)) for h, vs in sorted(buckets.items())]


def _chart(chart, tz, hours: int = 24) -> bytes | None:
    if not any(u1 or u2 for _, u1, u2 in chart):
        return None
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt

    hourly = hours > HOURLY_AFTER_H
    colors = {"ISP1": "#2a6fdb", "ISP2": "#e8590c"}
    fig, axes = plt.subplots(len(chart), 1, figsize=(12, 3.4 * len(chart)), squeeze=False)
    for ax, (title, u1, u2) in zip(axes[:, 0], chart):
        for data, label in ((u1, "ISP1"), (u2, "ISP2")):
            if not data:
                continue
            c = colors[label]
            if hourly:
                hv = _hourly(data)
                xs, avg = _with_gaps([(h, a) for h, a, _ in hv], 2 * 3600)
                _, peak = _with_gaps([(h, p) for h, _, p in hv], 2 * 3600)
                dx = [datetime.fromtimestamp(x + 1800, tz) for x in xs]  # точка в середине часа
                ax.fill_between(dx, avg, peak, color=c, alpha=0.18, linewidth=0)
                ax.plot(dx, peak, color=c, linewidth=0.8, alpha=0.7, label=f"{label}: пик за час")
                ax.plot(dx, avg, color=c, linewidth=1.8, label=f"{label}: среднее за час")
            else:
                xs, ys = _with_gaps(data, 5 * 60)
                ax.plot([datetime.fromtimestamp(x, tz) for x in xs], ys, color=c, linewidth=1.4, label=label)
        ax.axhline(95, linestyle="--", linewidth=1, alpha=0.5, color="#888")
        ax.set_ylim(0, 105)
        ax.set_title(f"{title}: загрузка от тарифа, %", fontsize=11)
        ax.grid(alpha=0.3)
        ax.legend(loc="upper left", fontsize=8, ncol=2 if hourly else 1)
        if hourly:
            ax.xaxis.set_major_locator(mdates.DayLocator(tz=tz))
            ax.xaxis.set_minor_locator(mdates.HourLocator(byhour=[6, 12, 18], tz=tz))
            ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m", tz=tz))
        else:
            ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=tz))
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110)
    plt.close(fig)
    return buf.getvalue()
