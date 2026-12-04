import json
import logging
from typing import Any, Dict, List, Optional, Union
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter

from config import config
from database.db import get_db

logger = logging.getLogger(__name__)


def _resolve_channel_id(channel_id: Union[str, int]) -> str:
    if not channel_id:
        return ""
    return str(channel_id).strip()


async def ensure_registry_tables() -> None:
    async with get_db(config.database_path) as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS message_registry (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel_id TEXT NOT NULL,
                message_id INTEGER NOT NULL,
                message_type TEXT NOT NULL,
                entity_type TEXT DEFAULT NULL,
                entity_id INTEGER DEFAULT 0,
                file_unique_id TEXT DEFAULT NULL,
                post_url TEXT DEFAULT NULL,
                is_pinned INTEGER DEFAULT 0,
                is_deleted INTEGER DEFAULT 0,
                meta_json TEXT DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(channel_id, message_id)
            );
            """
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_msg_reg_lookup ON message_registry(entity_type, entity_id);"
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_msg_reg_channel ON message_registry(channel_id, message_type);"
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_msg_reg_file ON message_registry(file_unique_id);"
        )
        await conn.commit()


async def register_message(
    channel_id: Union[str, int],
    message_id: int,
    message_type: str,
    entity_type: Optional[str] = None,
    entity_id: int = 0,
    file_unique_id: Optional[str] = None,
    post_url: Optional[str] = None,
    is_pinned: bool = False,
    meta: Optional[Dict[str, Any]] = None,
) -> bool:
    await ensure_registry_tables()
    ch_id = _resolve_channel_id(channel_id)
    meta_str = json.dumps(meta, ensure_ascii=False) if meta else None

    query = """
    INSERT INTO message_registry (
        channel_id, message_id, message_type, entity_type,
        entity_id, file_unique_id, post_url, is_pinned,
        is_deleted, meta_json, updated_at
    )
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, CURRENT_TIMESTAMP)
    ON CONFLICT(channel_id, message_id) DO UPDATE SET
        message_type = excluded.message_type,
        entity_type = excluded.entity_type,
        entity_id = excluded.entity_id,
        file_unique_id = COALESCE(excluded.file_unique_id, message_registry.file_unique_id),
        post_url = COALESCE(excluded.post_url, message_registry.post_url),
        is_pinned = excluded.is_pinned,
        is_deleted = 0,
        meta_json = COALESCE(excluded.meta_json, message_registry.meta_json),
        updated_at = CURRENT_TIMESTAMP;
    """

    try:
        async with get_db(config.database_path) as conn:
            await conn.execute(
                query,
                (
                    ch_id,
                    message_id,
                    message_type,
                    entity_type,
                    entity_id,
                    file_unique_id,
                    post_url,
                    1 if is_pinned else 0,
                    meta_str,
                ),
            )
            await conn.commit()
        return True
    except Exception as e:
        logger.error("Failed to register message in registry: %s", e)
        return False


async def get_message_record(
    channel_id: Union[str, int],
    message_id: int,
) -> Optional[Dict[str, Any]]:
    await ensure_registry_tables()
    ch_id = _resolve_channel_id(channel_id)

    query = "SELECT * FROM message_registry WHERE channel_id = ? AND message_id = ? LIMIT 1;"
    async with get_db(config.database_path) as conn:
        async with conn.execute(query, (ch_id, message_id)) as cur:
            row = await cur.fetchone()
            if not row:
                return None
            data = dict(row)
            if data.get("meta_json"):
                try:
                    data["meta"] = json.loads(data["meta_json"])
                except Exception:
                    data["meta"] = {}
            else:
                data["meta"] = {}
            return data


async def get_entity_message(
    entity_type: str,
    entity_id: int,
    channel_id: Optional[Union[str, int]] = None,
    message_type: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    await ensure_registry_tables()
    params: List[Any] = [entity_type, entity_id]
    conditions = ["entity_type = ?", "entity_id = ?", "is_deleted = 0"]

    if channel_id is not None:
        conditions.append("channel_id = ?")
        params.append(_resolve_channel_id(channel_id))

    if message_type is not None:
        conditions.append("message_type = ?")
        params.append(message_type)

    query = f"SELECT * FROM message_registry WHERE {' AND '.join(conditions)} ORDER BY id DESC LIMIT 1;"

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, tuple(params)) as cur:
            row = await cur.fetchone()
            if not row:
                return None
            data = dict(row)
            if data.get("meta_json"):
                try:
                    data["meta"] = json.loads(data["meta_json"])
                except Exception:
                    data["meta"] = {}
            else:
                data["meta"] = {}
            return data


async def get_message_by_file_unique_id(
    file_unique_id: str,
    channel_id: Optional[Union[str, int]] = None,
) -> Optional[Dict[str, Any]]:
    await ensure_registry_tables()
    conditions = ["file_unique_id = ?", "is_deleted = 0"]
    params: List[Any] = [file_unique_id]

    if channel_id is not None:
        conditions.append("channel_id = ?")
        params.append(_resolve_channel_id(channel_id))

    query = f"SELECT * FROM message_registry WHERE {' AND '.join(conditions)} ORDER BY id DESC LIMIT 1;"

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, tuple(params)) as cur:
            row = await cur.fetchone()
            if not row:
                return None
            data = dict(row)
            if data.get("meta_json"):
                try:
                    data["meta"] = json.loads(data["meta_json"])
                except Exception:
                    data["meta"] = {}
            else:
                data["meta"] = {}
            return data


async def update_message_pin_state(
    channel_id: Union[str, int],
    message_id: int,
    is_pinned: bool,
) -> bool:
    await ensure_registry_tables()
    ch_id = _resolve_channel_id(channel_id)

    query = """
    UPDATE message_registry
    SET is_pinned = ?, updated_at = CURRENT_TIMESTAMP
    WHERE channel_id = ? AND message_id = ?;
    """

    try:
        async with get_db(config.database_path) as conn:
            await conn.execute(query, (1 if is_pinned else 0, ch_id, message_id))
            await conn.commit()
        return True
    except Exception as e:
        logger.error("Failed to update pin state in registry: %s", e)
        return False


async def mark_message_deleted(
    channel_id: Union[str, int],
    message_id: int,
) -> bool:
    await ensure_registry_tables()
    ch_id = _resolve_channel_id(channel_id)

    query = """
    UPDATE message_registry
    SET is_deleted = 1, is_pinned = 0, updated_at = CURRENT_TIMESTAMP
    WHERE channel_id = ? AND message_id = ?;
    """

    try:
        async with get_db(config.database_path) as conn:
            await conn.execute(query, (ch_id, message_id))
            await conn.commit()
        return True
    except Exception as e:
        logger.error("Failed to mark message as deleted in registry: %s", e)
        return False


async def verify_message_alive(
    bot: Bot,
    channel_id: Union[str, int],
    message_id: int,
) -> bool:
    ch_id = _resolve_channel_id(channel_id)
    try:
        await bot.edit_message_reply_markup(
            chat_id=ch_id,
            message_id=message_id,
            reply_markup=None,
        )
        return True
    except TelegramBadRequest as e:
        err = str(e).lower()
        if "message is not modified" in err:
            return True
        if any(term in err for term in ["message to edit not found", "message not found", "message can't be edited", "message_id_invalid"]):
            await mark_message_deleted(channel_id=ch_id, message_id=message_id)
            return False
        return True
    except Exception:
        return False


async def get_channel_active_messages(
    channel_id: Union[str, int],
    message_type: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
) -> List[Dict[str, Any]]:
    await ensure_registry_tables()
    ch_id = _resolve_channel_id(channel_id)
    conditions = ["channel_id = ?", "is_deleted = 0"]
    params: List[Any] = [ch_id]

    if message_type is not None:
        conditions.append("message_type = ?")
        params.append(message_type)

    query = f"""
    SELECT * FROM message_registry
    WHERE {' AND '.join(conditions)}
    ORDER BY message_id DESC
    LIMIT ? OFFSET ?;
    """
    params.extend([limit, offset])

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, tuple(params)) as cur:
            rows = await cur.fetchall()
            results = []
            for row in rows:
                item = dict(row)
                if item.get("meta_json"):
                    try:
                        item["meta"] = json.loads(item["meta_json"])
                    except Exception:
                        item["meta"] = {}
                else:
                    item["meta"] = {}
                results.append(item)
            return results


async def get_registry_stats(channel_id: Optional[Union[str, int]] = None) -> Dict[str, Any]:
    await ensure_registry_tables()
    conditions = ["is_deleted = 0"]
    params: List[Any] = []

    if channel_id is not None:
        conditions.append("channel_id = ?")
        params.append(_resolve_channel_id(channel_id))

    where_clause = f"WHERE {' AND '.join(conditions)}"

    query = f"""
    SELECT
        COUNT(*) as total_active,
        SUM(CASE WHEN is_pinned = 1 THEN 1 ELSE 0 END) as total_pinned,
        SUM(CASE WHEN message_type = 'lecture' THEN 1 ELSE 0 END) as total_lectures,
        SUM(CASE WHEN message_type = 'subject_index' THEN 1 ELSE 0 END) as total_subject_indexes,
        SUM(CASE WHEN message_type = 'department_index' THEN 1 ELSE 0 END) as total_dept_indexes,
        SUM(CASE WHEN message_type = 'main_index' THEN 1 ELSE 0 END) as total_main_indexes
    FROM message_registry
    {where_clause};
    """

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, tuple(params)) as cur:
            row = await cur.fetchone()
            if not row:
                return {}
            return {
                "total_active": row["total_active"] or 0,
                "total_pinned": row["total_pinned"] or 0,
                "total_lectures": row["total_lectures"] or 0,
                "total_subject_indexes": row["total_subject_indexes"] or 0,
                "total_dept_indexes": row["total_dept_indexes"] or 0,
                "total_main_indexes": row["total_main_indexes"] or 0,
            }


async def purge_deleted_records(days_old: int = 30) -> int:
    await ensure_registry_tables()
    query = """
    DELETE FROM message_registry
    WHERE is_deleted = 1
    AND updated_at <= datetime('now', '-' || ? || ' days');
    """
    try:
        async with get_db(config.database_path) as conn:
            cursor = await conn.execute(query, (days_old,))
            await conn.commit()
            return cursor.rowcount
    except Exception as e:
        logger.error("Failed to purge deleted message records: %s", e)
        return 0