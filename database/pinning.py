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
    "ensure_pinned_table",
    "set_message_pinned",
    "get_pinned_message",
    "is_message_pinned",
    "toggle_pinned_status",
    "delete_pinned_record",
    "get_all_pinned_by_type",
    "set_bulk_pinned_status",
    "get_pinned_messages_for_department",
]


async def ensure_pinned_table(db_path: str, *, force: bool = False) -> None:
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
                CREATE TABLE IF NOT EXISTS pinned_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    target_type TEXT NOT NULL,
                    target_id INTEGER NOT NULL,
                    channel_id TEXT NOT NULL,
                    message_id INTEGER NOT NULL,
                    is_pinned INTEGER NOT NULL DEFAULT 1,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (target_type, target_id, channel_id)
                );
                """
            )
            await conn.commit()

        final_key = schema_cache_key(db_path)
        if final_key is not None:
            _ready.add(final_key)


async def set_message_pinned(
    db_path: str,
    target_type: str,
    target_id: int,
    channel_id: str | int,
    message_id: int,
    is_pinned: int = 1,
) -> bool:
    await ensure_pinned_table(db_path)
    async with get_db(db_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO pinned_messages (
                    target_type, target_id, channel_id, message_id, is_pinned, updated_at
                ) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(target_type, target_id, channel_id) DO UPDATE SET
                    message_id = excluded.message_id,
                    is_pinned = excluded.is_pinned,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (target_type, target_id, str(channel_id), message_id, int(is_pinned)),
            )
            await conn.commit()
            return True
        except Exception:
            return False


async def get_pinned_message(
    db_path: str,
    target_type: str,
    target_id: int,
    channel_id: str | int,
) -> dict[str, Any] | None:
    await ensure_pinned_table(db_path)
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                """
                SELECT * FROM pinned_messages
                WHERE target_type = ? AND target_id = ? AND channel_id = ?
                LIMIT 1;
                """,
                (target_type, target_id, str(channel_id)),
            ) as cur:
                row = await cur.fetchone()
                return dict(row) if row else None
        except Exception:
            return None


async def is_message_pinned(
    db_path: str,
    target_type: str,
    target_id: int,
    channel_id: str | int,
) -> bool:
    rec = await get_pinned_message(db_path, target_type, target_id, channel_id)
    return bool(rec and rec.get("is_pinned") == 1)


async def toggle_pinned_status(
    db_path: str,
    target_type: str,
    target_id: int,
    channel_id: str | int,
) -> bool:
    await ensure_pinned_table(db_path)
    async with get_db(db_path) as conn:
        try:
            cur = await conn.execute(
                """
                UPDATE pinned_messages
                SET is_pinned = CASE WHEN is_pinned = 1 THEN 0 ELSE 1 END,
                    updated_at = CURRENT_TIMESTAMP
                WHERE target_type = ? AND target_id = ? AND channel_id = ?;
                """,
                (target_type, target_id, str(channel_id)),
            )
            await conn.commit()
            return cur.rowcount > 0
        except Exception:
            return False


async def delete_pinned_record(
    db_path: str,
    target_type: str,
    target_id: int,
    channel_id: str | int,
) -> bool:
    await ensure_pinned_table(db_path)
    async with get_db(db_path) as conn:
        try:
            cur = await conn.execute(
                """
                DELETE FROM pinned_messages
                WHERE target_type = ? AND target_id = ? AND channel_id = ?;
                """,
                (target_type, target_id, str(channel_id)),
            )
            await conn.commit()
            return cur.rowcount > 0
        except Exception:
            return False


async def get_all_pinned_by_type(
    db_path: str,
    target_type: str,
    channel_id: str | int | None = None,
) -> list[dict[str, Any]]:
    await ensure_pinned_table(db_path)
    async with get_db(db_path) as conn:
        try:
            if channel_id:
                query = """
                SELECT * FROM pinned_messages
                WHERE target_type = ? AND channel_id = ? AND is_pinned = 1
                ORDER BY updated_at DESC;
                """
                params = (target_type, str(channel_id))
            else:
                query = """
                SELECT * FROM pinned_messages
                WHERE target_type = ? AND is_pinned = 1
                ORDER BY updated_at DESC;
                """
                params = (target_type,)

            async with conn.execute(query, params) as cur:
                rows = await cur.fetchall()
                return [dict(r) for r in rows]
        except Exception:
            return []


async def set_bulk_pinned_status(
    db_path: str,
    target_type: str,
    target_ids: list[int],
    channel_id: str | int,
    is_pinned: int = 1,
) -> int:
    if not target_ids:
        return 0

    await ensure_pinned_table(db_path)
    updated_count = 0
    async with get_db(db_path) as conn:
        try:
            for tid in target_ids:
                cur = await conn.execute(
                    """
                    UPDATE pinned_messages
                    SET is_pinned = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE target_type = ? AND target_id = ? AND channel_id = ?;
                    """,
                    (int(is_pinned), target_type, tid, str(channel_id)),
                )
                if cur.rowcount > 0:
                    updated_count += 1
            await conn.commit()
            return updated_count
        except Exception:
            return updated_count


async def get_pinned_messages_for_department(
    db_path: str,
    department_id: int,
) -> list[dict[str, Any]]:
    await ensure_pinned_table(db_path)
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                """
                SELECT p.*, 'department' AS entity_level, d.name AS entity_name
                FROM pinned_messages p
                JOIN departments d ON p.target_id = d.id
                WHERE p.target_type = 'department' AND p.target_id = ?
                
                UNION ALL
                
                SELECT p.*, 'subject' AS entity_level, s.name AS entity_name
                FROM pinned_messages p
                JOIN subjects s ON p.target_id = s.id
                WHERE p.target_type = 'subject' AND s.department_id = ?
                ORDER BY updated_at DESC;
                """,
                (department_id, department_id),
            ) as cur:
                rows = await cur.fetchall()
                return [dict(r) for r in rows]
        except Exception:
            return []