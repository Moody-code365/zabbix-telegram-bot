"""Проверки без сети: Telegram и Zabbix подменены заглушками.

Запуск: pip install -r requirements.txt && python -m unittest discover -s tests
"""
import asyncio
import os
import sys
import tempfile
import time
import unittest

os.environ.update(
    BOT_TOKEN="123456:TEST_TOKEN_for_unit_tests_only_000000", CHAT_ID="-100", ZBX_TOKEN="x",
    ZBX_URL="http://zabbix.test/api_jsonrpc.php", DB_PATH=tempfile.mktemp(suffix=".db"), TZ="UTC",
    SITES="Офис 1=r1;Офис 2=r2,r2b", NET_HOST="net", NET_FROM="Офис 1", PING_RTT_KEY="ping.rtt",
    PING_LOSS_KEY="ping.loss", NET2_HOST="r2", NET2_FROM="Офис 2", PING2_RTT_KEY="probe.rtt",
    PEER_PINGS="Офис 2 ISP1=r2@203.0.113.10", PEER_FROM="Офис 1",
)
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bot"))

import main  # noqa: E402
import report  # noqa: E402

NOW = int(time.time())


class FakeMsg:
    def __init__(self, mid):
        self.message_id = mid


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        main.db.path = tempfile.mktemp(suffix=".db")
        await main.db.init()
        self.sent = []

        self.offline = False  # True — Telegram недоступен

        self.silent = []  # для каждого нового сообщения: пришло ли оно без звука

        async def send_message(chat, text, reply_markup=None, reply_to_message_id=None, disable_notification=False):
            if self.offline:
                raise ConnectionError("telegram offline")
            self.silent.append(disable_notification)
            self.sent.append(("send", text, reply_markup, reply_to_message_id))
            return FakeMsg(len(self.sent))

        async def edit_message_text(text, chat_id=None, message_id=None, reply_markup=None):
            if self.offline:
                raise ConnectionError("telegram offline")
            self.sent.append(("edit", text, reply_markup, None))

        main.bot.send_message = send_message
        main.bot.edit_message_text = edit_message_text

        async def zcall(method, params):
            if method == "trigger.get":
                return [{"manual_close": "0"}]
            return []
        main.zbx.call = zcall


ALERT = dict(event_id="5", event_value="1", event_update_status="0", nseverity="4",
             event_name="Офис 2: упал ISP1", trigger_description="Интернет через ISP2",
             opdata="{EVENT.OPDATA}", trigger_id="1", event_time="10:00")


class AlertFlow(Base):
    async def test_new_problem_and_duplicate(self):
        await main.process_alert(ALERT)
        await main.process_alert(ALERT)  # Zabbix повторил отправку
        self.assertEqual([s[0] for s in self.sent], ["send"])
        self.assertNotIn("{EVENT.OPDATA}", self.sent[0][1])
        self.assertIsNotNone(self.sent[0][2])  # есть кнопки

    async def test_own_update_ignored_and_foreign_shown(self):
        await main.process_alert(ALERT)
        await main.process_alert({**ALERT, "event_update_status": "1", "event_update_user": "Бот (telegram-bot)"})
        upd = {**ALERT, "event_update_status": "1", "event_update_user": "Админ",
               "event_update_action": "acknowledged", "event_update_message": "смотрю"}
        await main.process_alert(upd)
        await main.process_alert(upd)  # повтор — не дублируем строку
        edits = [s for s in self.sent if s[0] == "edit"]
        self.assertEqual(len(edits), 1)
        self.assertIn("Админ", edits[0][1])

    async def test_recovery_once_with_custom_text(self):
        await main.process_alert(ALERT)
        rec = {**ALERT, "event_value": "0", "duration": "5m", "recovery_time": "10:05",
               "recovery_text": "Вернулись на ISP1"}
        await main.process_alert(rec)
        await main.process_alert(rec)  # повтор
        replies = [s for s in self.sent if s[0] == "send" and s[3]]
        self.assertEqual(len(replies), 1)
        self.assertIn("Вернулись на ISP1", replies[0][1])
        self.assertIn("5 мин", replies[0][1])
        self.assertNotIn("5m", replies[0][1])

    async def test_recovery_is_resent_after_telegram_outage(self):
        await main.process_alert(ALERT)
        rec = {**ALERT, "event_value": "0", "duration": "5m", "recovery_time": "10:05"}
        self.offline = True
        with self.assertRaises(ConnectionError):
            await main.process_alert(rec)
        self.offline = False
        await main.process_alert(rec)  # Zabbix повторил
        await main.process_alert(rec)
        self.assertEqual([s[0] for s in self.sent], ["send", "edit", "send"])
        self.assertEqual(self.sent[1][1].count("Решено в"), 1)
        self.assertIsNone(self.sent[1][2])  # кнопок больше нет

    async def test_late_alert_after_recovery_is_not_shown_as_open(self):
        await main.process_alert({**ALERT, "event_value": "0"})
        await main.process_alert(ALERT)
        self.assertEqual(len(self.sent), 1)
        self.assertIsNone(self.sent[0][2])

    async def test_unacknowledge_returns_button(self):
        await main.process_alert(ALERT)
        for action, acked in (("acknowledged", True), ("unacknowledged", False)):
            await main.process_alert({**ALERT, "event_update_status": "1", "event_update_user": "Админ",
                                      "event_update_action": action})
            self.assertEqual((await main.db.get("5"))["data"]["acked"], acked)

    async def test_ack_refused_is_not_hidden(self):
        async def zcall(method, params):
            raise main.ZabbixError("event.acknowledge: You do not have permission to acknowledge problems.")
        main.zbx.call = zcall
        with self.assertRaises(main.ZabbixError):
            await main.zbx_ack("5", 2 | 4, "x")

    async def test_reminder_after_mute_text(self):
        await main.process_alert(ALERT)
        r = await main.db.get("5")
        r["data"]["sent"] -= 3600
        r["data"]["muted_until"] = int(time.time()) - 5
        await main.db.save("5", r["chat_id"], r["message_id"], r["data"], NOW)
        await main.process_alert({**ALERT, "event_age": "4h 2m 1s"})
        self.assertIn("Заглушка закончилась", self.sent[-1][1])
        self.assertIn("4 ч 2 мин", self.sent[-1][1])

    async def test_reminder_not_muted(self):
        await main.process_alert(ALERT)
        r = await main.db.get("5")
        r["data"]["sent"] -= 3600
        await main.db.save("5", r["chat_id"], r["message_id"], r["data"], NOW)
        await main.process_alert({**ALERT, "event_age": "30m"})
        self.assertIn("Никто не принял", self.sent[-1][1])

    async def test_reminder_only_for_red(self):
        for sev, count in (("2", 1), ("3", 1), ("4", 2), ("5", 2)):
            self.sent.clear()
            alert = {**ALERT, "event_id": "9" + sev, "nseverity": sev}
            await main.process_alert(alert)
            r = await main.db.get(alert["event_id"])
            r["data"]["sent"] -= 3600
            await main.db.save(alert["event_id"], r["chat_id"], r["message_id"], r["data"], NOW)
            await main.process_alert({**alert, "event_age": "30m"})
            self.assertEqual(len(self.sent), count, f"важность {sev}")

    async def test_second_step_still_delivers_lost_alert(self):
        # первая отправка до бота не дошла: второй шаг показывает саму тревогу, даже не красную
        await main.process_alert({**ALERT, "nseverity": "3", "event_age": "30m"})
        self.assertIn("упал ISP1", self.sent[0][1])
        self.assertIsNotNone(self.sent[0][2])

    async def test_sound(self):
        for sev, silent in (("2", True), ("3", False), ("4", False), ("5", False)):
            self.silent.clear()
            alert = {**ALERT, "event_id": "8" + sev, "nseverity": sev}
            await main.process_alert(alert)
            await main.process_alert({**alert, "event_value": "0", "duration": "5m"})
            self.assertEqual(self.silent, [silent, True], f"важность {sev}")

    async def test_post_factum_sound(self):
        # об этой аварии раньше ничего не приходило, поэтому красная приходит со звуком
        for sev, silent in (("4", False), ("2", True)):
            self.silent.clear()
            await main.process_alert({"event_id": "7" + sev, "event_value": "0", "nseverity": sev, "subject": "x"})
            self.assertEqual(self.silent, [silent])

    async def test_post_factum_without_original(self):
        await main.process_alert({"event_id": "77", "event_value": "0", "subject": "Офис был без интернета",
                                  "message": "с 03:00 до 03:10"})
        self.assertIn("Офис был без интернета", self.sent[-1][1])

    async def test_concurrent_updates_keep_both_lines(self):
        await main.process_alert(ALERT)
        a = {**ALERT, "event_update_status": "1", "event_update_user": "A", "event_update_action": "commented"}
        b = {**ALERT, "event_update_status": "1", "event_update_user": "B", "event_update_action": "commented"}
        await asyncio.gather(main.process_alert(a), main.process_alert(b))
        data = (await main.db.get("5"))["data"]
        self.assertEqual(len(data["lines"]), 2)


class Helpers(unittest.TestCase):
    def test_hourly_and_gaps(self):
        pts = [(t, 10.0) for t in range(0, 7200, 60)] + [(36000 + t, 50.0) for t in range(0, 3600, 60)]
        hv = report._hourly(pts)
        self.assertEqual(len(hv), 3)
        self.assertEqual(hv[-1][2], 50.0)
        xs, ys = report._with_gaps(pts, 300)
        self.assertTrue(any(y != y for y in ys))  # разрыв (NaN) на дырке

    def test_time_on(self):
        vals = [(0, 1.0), (600, 2.0), (1200, 2.0), (1800, 1.0)]
        self.assertEqual(report._time_on(vals, 2.0, 2400), 1200)

    def test_report_args(self):
        import re
        for text, want in (("/report 1@bot", ["1"]), ("/report@bot 1", ["1"]), ("/report", [])):
            self.assertEqual(re.sub(r"@\w+", " ", text).split()[1:], want)


if __name__ == "__main__":
    unittest.main()


class ReportHelpers(unittest.TestCase):
    def test_merge_fills_gaps_only(self):
        a = [(0, 1.0), (60, 1.0), (3600, 1.0)]
        b = [(30, 2.0), (1800, 2.0)]
        m = report._merge(a, b)
        self.assertIn((1800, 2.0), m)        # дырка у основного — взяли запасной
        self.assertNotIn((30, 2.0), m)       # рядом есть точка основного — не берём

    def test_no_data(self):
        self.assertEqual(report._no_data([], 0, 3600), 3600)
        self.assertEqual(report._no_data([(0, 1), (60, 1), (3000, 1)], 0, 3060), 3000 - 60)
        # мониторинг начался позже периода — время до первых данных не считается
        self.assertEqual(report._no_data([(5000, 1), (5060, 1)], 0, 5100), 0)

    def test_cut_lines_keeps_tags_whole(self):
        text = "\n".join(f"<b>строка {i}</b>" for i in range(500))
        cut = report.cut_lines(text, 1020)
        self.assertLessEqual(len(cut), 1020)
        self.assertEqual(cut.count("<b>"), cut.count("</b>"))


class ReportBuild(unittest.IsolatedAsyncioTestCase):
    async def test_escaping_older_events_and_unknown(self):
        now = int(time.time())

        async def zcall(method, params):
            if method == "event.get" and "eventids" in params:
                return [{"eventid": "91", "clock": str(now - 600)}]
            if method == "event.get" and params.get("time_till"):
                # началась до периода и закрылась внутри
                return [{"eventid": "90", "name": "Старое <падение>", "severity": "4",
                         "clock": str(now - 30 * 3600), "r_eventid": "91"}]
            if method == "event.get":
                return [{"eventid": "5", "name": "Порт <ether1> & ко", "severity": "3",
                         "clock": str(now - 3600), "r_eventid": "0"}]
            if method == "host.get":
                return [{"hostid": h, "host": h} for h in params["filter"]["host"]]
            if method == "item.get":
                if "search" in params:
                    return []
                return [{"itemid": k, "key_": k, "value_type": "0"} for k in params["filter"]["key_"]]
            if method == "history.get":
                if params["itemids"] == "isp.active":
                    # первые 2 часа нет данных, потом час «непонятно», дальше ISP1
                    return [{"clock": str(now - 20 * 3600 + i * 60), "value": "0" if i < 60 else "1"}
                            for i in range(20 * 60)]
                return []
            return []

        class Z:
            call = staticmethod(zcall)

        cap, png, full = await report.build_report(Z(), main.TZ, 24)
        self.assertIn("Порт &lt;ether1&gt; &amp; ко", full)
        self.assertIn("Старое &lt;падение&gt;", full)
        self.assertIn("с начала периода", full)
        self.assertIn("непонятно 1 ч", full)
        self.assertNotIn("нет данных 4 ч", full)  # 4 ч до начала мониторинга — только в шапке
        self.assertNotIn("всё время на ISP1", full)


class PeerPing(unittest.IsolatedAsyncioTestCase):
    """Пинг до площадки закрыт, а связь есть (link.up = 1): это не падение."""

    def _found(self, up, loss, link):
        def it(v):
            return None if v is None else {"lastvalue": v, "lastclock": str(int(time.time()))}
        return [{"label": "Офис 2 ISP1", "rtt": it("0"), "loss": it(loss), "up": it(up), "link": it(link)}]

    def test_status_line(self):
        import peers
        self.assertEqual(peers.status_lines(self._found("0", "100", "1")),
                         ["• Офис 2 ISP1: связь есть, но пинг не проходит"])
        for link in ("0", None):  # связи нет совсем или link.up не настроен — как раньше
            self.assertEqual(peers.status_lines(self._found("0", "100", link)),
                             ["• Офис 2 ISP1: ❌ не отвечает, потери 100%"])
        self.assertEqual(peers.status_lines(self._found("1", "0", "1")), ["• Офис 2 ISP1: потери 0%"])

    async def _report(self, link):
        now = int(time.time())
        hist = {"up": "0", "loss": "100", "link": link}

        async def zcall(method, params):
            if method == "host.get":
                return [{"hostid": h, "host": h} for h in params["filter"]["host"]]
            if method == "item.get" and "search" in params:
                keys = {"icmpping[203.0.113.10,3]": "up", "icmppingloss[203.0.113.10,5]": "loss",
                        "link.up[203.0.113.10]": "link"}
                return [{"itemid": i, "key_": k, "value_type": "3"} for k, i in keys.items() if hist[i] is not None]
            if method == "history.get" and params["itemids"] in hist:
                # последний час из двух: до этого пинг проходил
                shift = {"up": 0, "loss": 3, "link": 30}[params["itemids"]]
                ok = {"up": "1", "loss": "0", "link": "1"}[params["itemids"]]
                return [{"clock": str(now - 7200 + i * 60 + shift), "value": ok if i < 60 else hist[params["itemids"]]}
                        for i in range(119)]
            return []

        class Z:
            call = staticmethod(zcall)

        return (await report.build_report(Z(), main.TZ, 24))[2]

    async def test_report(self):
        blocked = await self._report("1")
        self.assertIn("средние потери 0.0%", blocked)
        self.assertNotIn("не отвечал", blocked)
        for link in ("0", None):  # настоящее падение остаётся в отчёте
            down = await self._report(link)
            self.assertIn("не отвечал", down)
            self.assertNotIn("средние потери 0.0%", down)


class ZabbixClient(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from aiohttp import web
        import zbx as zmod
        self.zmod = zmod
        self.calls = 0

        async def handler(request):
            self.calls += 1
            mode = request.query.get("mode")
            if mode == "html":
                return web.Response(text="<html>nginx</html>")
            if mode == "flaky" and self.calls == 1:
                return web.Response(status=502, text="bad gateway")
            return web.json_response({"jsonrpc": "2.0", "result": ["ok"], "id": 1})

        app = web.Application()
        app.router.add_post("/api", handler)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        await self.runner.cleanup()

    async def test_retry_on_5xx(self):
        z = self.zmod.Zabbix(f"http://127.0.0.1:{self.port}/api?mode=flaky", "t")
        self.assertEqual(await z.call("x", {}), ["ok"])
        self.assertEqual(self.calls, 2)
        await z.close()

    async def test_not_json(self):
        z = self.zmod.Zabbix(f"http://127.0.0.1:{self.port}/api?mode=html", "t")
        with self.assertRaises(self.zmod.ZabbixError):
            await z.call("x", {})
        await z.close()


class StatusText(unittest.TestCase):
    def test_no_reasons_for_known_provider(self):
        from config import STATE_TEXT
        for code in ("1", "11", "21", "31"):
            self.assertEqual(STATE_TEXT[code], "ISP1 (основной)")
        for code in ("2", "12", "22", "32"):
            self.assertEqual(STATE_TEXT[code], "⚠️ ISP2 (резерв)")
        self.assertIn("оба доступны", STATE_TEXT["0"])


class Status(Base):
    """/status: пинг через текущего провайдера и только свежая загрузка."""

    async def _status(self, items):
        async def zcall(method, params):
            if method == "host.get":
                return [{"hostid": h, "host": h} for h in params["filter"]["host"]]
            if method == "item.get" and "filter" in params and "key_" in params["filter"]:
                return [{"hostid": h, "key_": k, "lastvalue": v, "lastclock": str(int(time.time()) - age)}
                        for (h, k), (v, age) in items.items()
                        if h in params["hostids"] and k in params["filter"]["key_"]]
            return []
        main.zbx.call = zcall
        out = []

        class M:
            from_user = type("U", (), {"id": 1})()

            async def answer(self, text):
                out.append(text)
        await main.cmd_status(M())
        return out[0]

    async def test_current_provider_ping(self):
        google = {("net", "ping.rtt"): ("0.086", 30), ("net", "ping.loss"): ("0", 30)}
        text = await self._status(google)
        self.assertIn("86 мс, потери 0%", text)
        text = await self._status({**google, ("net", "inet.rtt"): ("0.016", 30), ("net", "inet.loss"): ("10", 30)})
        self.assertIn("16 мс, потери 10%", text)
        self.assertNotIn("86 мс", text)

    async def test_old_load_is_hidden(self):
        base = {("r1", "isp.active"): ("1", 30)}
        for age, shown in ((60, True), (400, False)):
            text = await self._status({**base, ("r1", "isp1.util"): ("3", age), ("r1", "isp2.util"): ("1", age)})
            self.assertEqual("загрузка" in text, shown, text)


class PlainText(Base):
    def test_durations(self):
        from texts import zbx_dur
        self.assertEqual(zbx_dur("6h 0m 11s"), "6 ч 0 мин")
        self.assertEqual(zbx_dur("1d 2h 3m 4s"), "1 д 2 ч")
        self.assertEqual(zbx_dur("45s"), "меньше минуты")
        self.assertEqual(zbx_dur("12m 5s"), "12 мин")

    def test_opdata_no_codes_or_repeats(self):
        from texts import clean_opdata
        self.assertEqual(clean_opdata("ISP2 (2), ISP2 (2)"), "ISP2")
        self.assertEqual(clean_opdata("Сейчас: ISP2 (2)"), "Сейчас: ISP2")
        self.assertEqual(clean_opdata("82 мс, 0 %"), "82 мс, 0 %")

    async def test_alert_head_russian(self):
        await main.process_alert({**ALERT, "event_id": "77", "opdata": "ISP2 (2), ISP2 (2)"})
        text = self.sent[0][1]
        self.assertIn("высокая важность", text)
        self.assertNotIn("High", text)
        self.assertNotIn("(2)", text)
        self.assertIn("📊 ISP2\n", text)


class ReportGaps(unittest.IsolatedAsyncioTestCase):
    async def test_empty_days_each_own_line(self):
        now = int(time.time())

        async def zcall(method, params):
            if method == "host.get":
                return [{"hostid": h, "host": h} for h in params["filter"]["host"]]
            if method == "item.get":
                if "search" in params:
                    return []
                return [{"itemid": k, "key_": k, "value_type": "0"} for k in params["filter"]["key_"]]
            if method == "history.get" and params["itemids"] == "isp.active":
                return [{"clock": str(now - 20 * 3600 + i * 600), "value": "1"} for i in range(120)]
            return []

        class Z:
            call = staticmethod(zcall)

        cap, png, full = await report.build_report(Z(), main.TZ, 168)
        gap_lines = [l for l in full.splitlines() if l.startswith("⚪") and "нет данных" in l]
        self.assertGreaterEqual(len(gap_lines), 6, full)
        self.assertTrue(all("–" not in l for l in gap_lines))
