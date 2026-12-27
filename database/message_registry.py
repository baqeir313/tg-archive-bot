import asyncio
import logging
from typing import Any

try:
    from .connections import get_db, schema_cache_key
except ImportError:
    from database.connections import get_db, schema_cache_key

logger = logging.getLogger(__name__)
_schema_lock = asyncio.Lock()
_ready: set[Any] = set()

__all__ = [
    "ensure_registry_table",
    "register_message",
    "get_registered_messages",
    "get_message_record",
    "get_subject_lecture_messages",
    "update_registered_message_id",
    "delete_registered_message",
    "delete_entity_messages",
]


async def ensure_registry_table(db_path: str, *, force: bool = False) -> None:
    cache_key = schema_cache_key(db_path)
    if not force and cache_key is not None and cache_key in _ready:
        return

    async with _schema_lock:
        cache_key = schema_cache_key(db_path)
        if not force and cache_key is not None and cache_key in _ready:
            return

        async with get_db(db_path) as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS message_registry (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    entity_type TEXT NOT NULL,
                    entity_id INTEGER NOT NULL,
                    channel_id TEXT NOT NULL,
                    message_id INTEGER NOT NULL,
                    message_type TEXT NOT NULL DEFAULT 'file',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (entity_type, entity_id, channel_id, message_id)
                );
                """
            )
            await conn.commit()

        final_key = schema_cache_key(db_path)
        if final_key is not None:
            _ready.add(final_key)


async def register_message(
    db_path: str,
    entity_type: str,
    entity_id: int,
    channel_id: str | int,
    message_id: int,
    message_type: str = "file",
) -> bool:
    await ensure_registry_table(db_path)
    async with get_db(db_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO message_registry (entity_type, entity_id, channel_id, message_id, message_type)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(entity_type, entity_id, channel_id, message_id) DO UPDATE SET
                    message_type = excluded.message_type;
                """,
                (entity_type, entity_id, str(channel_id), message_id, message_type),
            )
            await conn.commit()
            return True
        except Exception:
            return False


async def get_registered_messages(
    db_path: str, entity_type: str, entity_id: int
) -> list[dict[str, Any]]:
    await ensure_registry_table(db_path)
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                """
                SELECT * FROM message_registry
                WHERE entity_type = ? AND entity_id = ?
                ORDER BY id ASC;
                """,
                (entity_type, entity_id),
            ) as cur:
                rows = await cur.fetchall()
                return [dict(r) for r in rows]
        except Exception:
            return []


async def get_message_record(
    db_path: str, entity_type: str, entity_id: int, channel_id: str | int
) -> dict[str, Any] | None:
    await ensure_registry_table(db_path)
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                """
                SELECT * FROM message_registry
                WHERE entity_type = ? AND entity_id = ? AND channel_id = ?
                ORDER BY id DESC LIMIT 1;
                """,
                (entity_type, entity_id, str(channel_id)),
            ) as cur:
                row = await cur.fetchone()
                return dict(row) if row else None
        except Exception:
            return None


async def get_subject_lecture_messages(
    db_path: str, subject_id: int
) -> list[dict[str, Any]]:
    await ensure_registry_table(db_path)
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                """
                SELECT mr.*, l.item_number, l.title, l.content_kind, l.content_type, l.post_url
                FROM message_registry mr
                JOIN lectures l ON mr.entity_id = l.id
                WHERE mr.entity_type = 'lecture' AND l.subject_id = ?
                ORDER BY l.item_number ASC;
                """,
                (subject_id,),
            ) as cur:
                rows = await cur.fetchall()
                return [dict(r) for r in rows]
        except Exception:
            return []


async def update_registered_message_id(
    db_path: str,
    entity_type: str,
    entity_id: int,
    channel_id: str | int,
    new_message_id: int,
) -> bool:
    await ensure_registry_table(db_path)
    async with get_db(db_path) as conn:
        try:
            cur = await conn.execute(
                """
                UPDATE message_registry
                SET message_id = ?
                WHERE entity_type = ? AND entity_id = ? AND channel_id = ?;
                """,
                (new_message_id, entity_type, entity_id, str(channel_id)),
            )
            await conn.commit()
            return cur.rowcount > 0
        except Exception:
            return False


async def delete_registered_message(
    db_path: str,
    entity_type: str,
    entity_id: int,
    channel_id: str | int,
    message_id: int,
) -> bool:
    await ensure_registry_table(db_path)
    async with get_db(db_path) as conn:
        try:
            cur = await conn.execute(
                """
                DELETE FROM message_registry
                WHERE entity_type = ? AND entity_id = ? AND channel_id = ? AND message_id = ?;
                """,
                (entity_type, entity_id, str(channel_id), message_id),
            )
            await conn.commit()
            return cur.rowcount > 0
        except Exception:
            return False


async def delete_entity_messages(
    db_path: str, entity_type: str, entity_id: int
) -> bool:
    await ensure_registry_table(db_path)
    async with get_db(db_path) as conn:
        try:
            cur = await conn.execute(
                "DELETE FROM message_registry WHERE entity_type = ? AND entity_id = ?;",
                (entity_type, entity_id),
            )
            await conn.commit()
            return cur.rowcount > 0
        except Exception:
            return False