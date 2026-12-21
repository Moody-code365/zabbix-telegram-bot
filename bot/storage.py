"""SQLite: какое сообщение в Telegram соответствует какому событию Zabbix."""
import json
import aiosqlite


class Storage:
    def __init__(self, path: str):
        self.path = path

    async def init(self):
        async with aiosqlite.connect(self.path) as db:
            await db.execute(
                """CREATE TABLE IF NOT EXISTS events (
                    eventid TEXT PRIMARY KEY,
                    chat_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL,
                    data TEXT NOT NULL,
                    created INTEGER NOT NULL
                )"""
            )
            await db.commit()

    async def get(self, eventid: str):
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute(
                "SELECT chat_id, message_id, data FROM events WHERE eventid = ?", (str(eventid),)
            )
            row = await cur.fetchone()
        if not row:
            return None
        return {"chat_id": row[0], "message_id": row[1], "data": json.loads(row[2])}

    async def save(self, eventid: str, chat_id: int, message_id: int, data: dict, created: int):
        async with aiosqlite.connect(self.path) as db:
            await db.execute(
                "INSERT OR REPLACE INTO events (eventid, chat_id, message_id, data, created) VALUES (?, ?, ?, ?, ?)",
                (str(eventid), chat_id, message_id, json.dumps(data, ensure_ascii=False), created),
            )
            await db.commit()

    async def cleanup(self, older_than: int):
        async with aiosqlite.connect(self.path) as db:
            await db.execute("DELETE FROM events WHERE created < ?", (older_than,))
            await db.commit()
