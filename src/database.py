"""SQLite-хранилище логов сообщений чатов и настроек автосводки.

Используется стандартный модуль ``sqlite3`` (без сторонних зависимостей).
Блокирующие вызовы выполняются в пуле потоков через ``asyncio.to_thread``,
а конкурентный доступ защищён единым ``asyncio.Lock``.

Запись сообщений батчится: ``add_message`` лишь кладёт строку в буфер, а реальные
``INSERT`` уходят пачкой (``executemany``) по таймеру или при заполнении буфера.
Это снимает нагрузку при логировании активных чатов (один commit на пачку
вместо одного на сообщение). Перед чтением буфер сбрасывается (``flush``),
чтобы свежие сообщения попадали в сводку.
"""

import asyncio
import logging
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

# Режимы периодичности автосводки
MODE_DAILY = "daily"      # раз в день в заданное время
MODE_HOURS = "hours"      # каждые N часов
MODE_WEEKLY = "weekly"    # раз в неделю в заданное время

DEFAULT_TIME = "20:00"
DEFAULT_PERIOD_HOURS = 6
WEEKDAY_ANY = -1          # «раз в неделю» без привязки к конкретному дню

# Параметры батч-записи логов
BATCH_MAX = 50            # сбрасываем буфер, когда накопилось столько строк
FLUSH_INTERVAL = 5.0      # ...или не реже, чем раз в столько секунд


@dataclass
class ChatSettings:
    chat_id: int
    enabled: bool = False
    summary_time: str = DEFAULT_TIME      # "HH:MM" (локальное время сервера)
    mode: str = MODE_DAILY
    period_hours: int = DEFAULT_PERIOD_HOURS
    weekday: int = WEEKDAY_ANY            # 0=Пн … 6=Вс, -1 = любой день (для weekly)
    last_summary_ts: float = 0.0
    title: str = ""


@dataclass
class LoggedMessage:
    """Сообщение, прочитанное из лога чата."""
    chat_id: int
    message_id: int
    user_id: int | None
    user_name: str
    text: str
    ts: float
    username: str | None = None


class Database:
    def __init__(self, path: str):
        self.path = path
        self._lock = asyncio.Lock()
        self._conn: sqlite3.Connection | None = None
        # Буфер батч-записи: список кортежей под отдельным замком
        self._buffer: list[tuple] = []
        self._buf_lock = asyncio.Lock()
        self._flusher: asyncio.Task | None = None
        self._closing = False

    # ---- lifecycle -------------------------------------------------------

    async def init(self) -> None:
        await asyncio.to_thread(self._init_sync)
        self._closing = False
        self._flusher = asyncio.create_task(self._flush_loop())
        logger.info("Database ready at %s", self.path)

    def _init_sync(self) -> None:
        parent = Path(self.path).resolve().parent
        os.makedirs(parent, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS messages (
                chat_id    INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                user_id    INTEGER,
                user_name  TEXT NOT NULL DEFAULT '',
                username   TEXT,
                text       TEXT NOT NULL DEFAULT '',
                ts         REAL NOT NULL,
                PRIMARY KEY (chat_id, message_id)
            );
            CREATE INDEX IF NOT EXISTS idx_messages_chat_ts
                ON messages (chat_id, ts);

            CREATE TABLE IF NOT EXISTS chat_settings (
                chat_id         INTEGER PRIMARY KEY,
                enabled         INTEGER NOT NULL DEFAULT 0,
                summary_time    TEXT    NOT NULL DEFAULT '20:00',
                mode            TEXT    NOT NULL DEFAULT 'daily',
                period_hours    INTEGER NOT NULL DEFAULT 6,
                weekday         INTEGER NOT NULL DEFAULT -1,
                last_summary_ts REAL    NOT NULL DEFAULT 0,
                title           TEXT    NOT NULL DEFAULT ''
            );
            """
        )
        # Безопасные миграции для уже существующих БД (ADD COLUMN при отсутствии)
        self._ensure_column("messages", "username", "TEXT")
        self._ensure_column("chat_settings", "weekday", "INTEGER NOT NULL DEFAULT -1")
        self._conn.commit()

    def _ensure_column(self, table: str, column: str, ddl: str) -> None:
        cols = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            logger.info("Migrated: added %s.%s", table, column)

    async def close(self) -> None:
        self._closing = True
        if self._flusher is not None:
            self._flusher.cancel()
            try:
                await self._flusher
            except asyncio.CancelledError:
                pass
            self._flusher = None
        await self.flush()
        if self._conn is not None:
            await asyncio.to_thread(self._conn.close)
            self._conn = None

    # ---- helpers ---------------------------------------------------------

    async def _run(self, fn):
        async with self._lock:
            return await asyncio.to_thread(fn)

    # ---- messages (батч-запись) -----------------------------------------

    async def add_message(
        self,
        chat_id: int,
        message_id: int,
        user_id: int | None,
        user_name: str,
        text: str,
        ts: float,
        username: str | None = None,
    ) -> None:
        """Поставить сообщение в очередь на запись (реальный INSERT — пачкой)."""
        async with self._buf_lock:
            self._buffer.append(
                (chat_id, message_id, user_id, user_name, username, text, ts)
            )
            need_flush = len(self._buffer) >= BATCH_MAX
        if need_flush:
            await self.flush()

    async def flush(self) -> None:
        """Сбросить накопленный буфер сообщений в БД одним ``executemany``."""
        async with self._buf_lock:
            if not self._buffer:
                return
            rows = self._buffer
            self._buffer = []

        def _do():
            self._conn.executemany(
                "INSERT OR IGNORE INTO messages "
                "(chat_id, message_id, user_id, user_name, username, text, ts) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            self._conn.commit()

        try:
            await self._run(_do)
        except Exception:
            logger.exception("Failed to flush %d buffered messages", len(rows))

    async def _flush_loop(self) -> None:
        """Периодически сбрасывает буфер, чтобы сообщения не залёживались."""
        try:
            while not self._closing:
                await asyncio.sleep(FLUSH_INTERVAL)
                await self.flush()
        except asyncio.CancelledError:
            pass

    async def get_messages_since(
        self, chat_id: int, since_ts: float, limit: int = 5000,
    ) -> list[LoggedMessage]:
        await self.flush()  # читаем уже вместе с буферизованными сообщениями

        def _do():
            cur = self._conn.execute(
                "SELECT chat_id, message_id, user_id, user_name, username, text, ts "
                "FROM messages WHERE chat_id = ? AND ts > ? "
                "ORDER BY ts ASC LIMIT ?",
                (chat_id, since_ts, limit),
            )
            return [
                LoggedMessage(
                    chat_id=r["chat_id"],
                    message_id=r["message_id"],
                    user_id=r["user_id"],
                    user_name=r["user_name"],
                    username=r["username"],
                    text=r["text"],
                    ts=r["ts"],
                )
                for r in cur.fetchall()
            ]

        return await self._run(_do)

    async def count_messages_since(self, chat_id: int, since_ts: float) -> int:
        await self.flush()

        def _do():
            cur = self._conn.execute(
                "SELECT COUNT(*) FROM messages WHERE chat_id = ? AND ts > ?",
                (chat_id, since_ts),
            )
            return int(cur.fetchone()[0])

        return await self._run(_do)

    # ---- settings --------------------------------------------------------

    async def get_settings(self, chat_id: int) -> ChatSettings | None:
        def _do():
            cur = self._conn.execute(
                "SELECT * FROM chat_settings WHERE chat_id = ?", (chat_id,)
            )
            row = cur.fetchone()
            return _row_to_settings(row) if row else None

        return await self._run(_do)

    async def ensure_settings(self, chat_id: int, title: str = "") -> ChatSettings:
        """Вернуть настройки чата, создав строку с дефолтами при отсутствии."""
        def _do():
            cur = self._conn.execute(
                "SELECT * FROM chat_settings WHERE chat_id = ?", (chat_id,)
            )
            row = cur.fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO chat_settings (chat_id, title) VALUES (?, ?)",
                    (chat_id, title),
                )
                self._conn.commit()
                cur = self._conn.execute(
                    "SELECT * FROM chat_settings WHERE chat_id = ?", (chat_id,)
                )
                row = cur.fetchone()
            elif title and not row["title"]:
                self._conn.execute(
                    "UPDATE chat_settings SET title = ? WHERE chat_id = ?",
                    (title, chat_id),
                )
                self._conn.commit()
                row = dict(row)
                row["title"] = title
            return _row_to_settings(row)

        return await self._run(_do)

    async def update_settings(self, chat_id: int, **fields) -> None:
        allowed = {
            "enabled", "summary_time", "mode", "period_hours",
            "weekday", "last_summary_ts", "title",
        }
        sets = {k: v for k, v in fields.items() if k in allowed}
        if not sets:
            return

        def _do():
            cols = ", ".join(f"{k} = ?" for k in sets)
            vals = list(sets.values()) + [chat_id]
            self._conn.execute(
                f"UPDATE chat_settings SET {cols} WHERE chat_id = ?", vals
            )
            self._conn.commit()

        await self._run(_do)

    async def get_enabled_chats(self) -> list[ChatSettings]:
        def _do():
            cur = self._conn.execute(
                "SELECT * FROM chat_settings WHERE enabled = 1"
            )
            return [_row_to_settings(r) for r in cur.fetchall()]

        return await self._run(_do)


def _row_to_settings(row) -> ChatSettings:
    keys = row.keys() if hasattr(row, "keys") else row
    weekday = int(row["weekday"]) if "weekday" in keys else WEEKDAY_ANY
    return ChatSettings(
        chat_id=row["chat_id"],
        enabled=bool(row["enabled"]),
        summary_time=row["summary_time"],
        mode=row["mode"],
        period_hours=int(row["period_hours"]),
        weekday=weekday,
        last_summary_ts=float(row["last_summary_ts"]),
        title=row["title"],
    )
