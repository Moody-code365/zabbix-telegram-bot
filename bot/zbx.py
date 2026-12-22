"""Минимальный асинхронный клиент Zabbix API (токен в заголовке Authorization)."""
import asyncio
import json

import aiohttp


class ZabbixError(Exception):
    pass


class Zabbix:
    def __init__(self, url: str, token: str, retries: int = 2):
        self.url = url
        self.token = token
        self.retries = retries
        self._session: aiohttp.ClientSession | None = None
        self._id = 0

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        return self._session

    async def call(self, method: str, params: dict | list):
        """Вызов API. Сетевые сбои и 5xx повторяются (retries раз), ошибки API — сразу ZabbixError."""
        self._id += 1
        headers = {"Content-Type": "application/json-rpc", "Authorization": f"Bearer {self.token}"}
        body = {"jsonrpc": "2.0", "method": method, "params": params, "id": self._id}
        last = None
        for attempt in range(self.retries + 1):
            try:
                session = await self._get_session()
                async with session.post(self.url, json=body, headers=headers) as resp:
                    text = await resp.text()
                    if resp.status >= 500:
                        raise ZabbixError(f"{method}: HTTP {resp.status}")
                    if resp.status != 200:
                        raise ZabbixError(f"{method}: HTTP {resp.status}: {text[:200]}")
                try:
                    data = json.loads(text)
                except ValueError:
                    raise ZabbixError(f"{method}: ответ не JSON: {text[:200]}") from None
                if "error" in data:
                    err = data["error"]
                    raise ZabbixError(f"{method}: {err.get('message')} {err.get('data')}")
                return data["result"]
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                last = ZabbixError(f"{method}: нет связи с Zabbix ({type(e).__name__})")
            except ZabbixError as e:
                if "HTTP 5" not in str(e):
                    raise
                last = e
            if attempt < self.retries:
                await asyncio.sleep(1 + attempt * 2)
        raise last

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()
