"""Минимальный асинхронный клиент Zabbix API (токен в заголовке Authorization)."""
import aiohttp


class ZabbixError(Exception):
    pass


class Zabbix:
    def __init__(self, url: str, token: str):
        self.url = url
        self.token = token
        self._session: aiohttp.ClientSession | None = None
        self._id = 0

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        return self._session

    async def call(self, method: str, params: dict | list):
        self._id += 1
        session = await self._get_session()
        headers = {"Content-Type": "application/json-rpc", "Authorization": f"Bearer {self.token}"}
        body = {"jsonrpc": "2.0", "method": method, "params": params, "id": self._id}
        async with session.post(self.url, json=body, headers=headers) as resp:
            data = await resp.json(content_type=None)
        if "error" in data:
            err = data["error"]
            raise ZabbixError(f"{method}: {err.get('message')} {err.get('data')}")
        return data["result"]

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()
