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

        async def send_message(chat, text, reply_markup=None, reply_to_message_id=None):
            self.sent.append(("send", text, reply_markup, reply_to_message_id))
            return FakeMsg(len(self.sent))

        async def edit_message_text(text, chat_id=None, message_id=None, reply_markup=None):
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

    async def test_reminder_after_mute_text(self):
        await main.process_alert(ALERT)
        r = await main.db.get("5")
        r["data"]["sent"] -= 3600
        r["data"]["muted_until"] = int(time.time()) - 5
        await main.db.save("5", r["chat_id"], r["message_id"], r["data"], NOW)
        await main.process_alert({**ALERT, "event_age": "4h"})
        self.assertIn("Заглушка закончилась", self.sent[-1][1])

    async def test_reminder_not_muted(self):
        await main.process_alert(ALERT)
        r = await main.db.get("5")
        r["data"]["sent"] -= 3600
        await main.db.save("5", r["chat_id"], r["message_id"], r["data"], NOW)
        await main.process_alert({**ALERT, "event_age": "30m"})
        self.assertIn("Никто не принял", self.sent[-1][1])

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
