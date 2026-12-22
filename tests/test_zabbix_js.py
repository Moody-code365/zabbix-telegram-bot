"""Проверка предобработок Zabbix (zabbix/*.js) через node, если он установлен."""
import os
import shutil
import subprocess
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")


@unittest.skipUnless(shutil.which("node"), "node не установлен")
class ZabbixJs(unittest.TestCase):
    def run_js(self, test, script):
        r = subprocess.run(["node", os.path.join(ROOT, "tests", "js", test), os.path.join(ROOT, "zabbix", script)],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_route_active(self):
        self.run_js("route_test.js", "route-active.js")

    def test_isp_state(self):
        self.run_js("state_test.js", "isp-state.js")
