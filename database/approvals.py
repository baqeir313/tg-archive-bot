import asyncio
import json
from typing import Any

from .connections import get_db, schema_cache_key

_schema_lock = asyncio.Lock()
_ready: set[Any] = set()


async def ensure_approval_schema(db_path: str, *, force: bool = False) -> None:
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
                CREATE TABLE IF NOT EXISTS approval_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_type TEXT NOT NULL,
                    target_id INTEGER NOT NULL,
                    target_label TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    requested_by INTEGER NOT NULL,
                    requested_name TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'processing', 'approved', 'rejected', 'failed')),
                    owner_message_id INTEGER NOT NULL DEFAULT 0,
                    review_reason TEXT NOT NULL DEFAULT '',
                    reviewed_by INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    reviewed_at TIMESTAMP DEFAULT NULL,
                    error_text TEXT NOT NULL DEFAULT ''
                );
                """
            )
            await conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_approval_pending_target
                ON approval_requests(request_type, target_id)
                WHERE status IN ('pending', 'processing');
                """
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_approval_status ON approval_requests(status, created_at);"
            )
            await conn.commit()

        final_key = schema_cache_key(db_path)
        if final_key is not None:
            _ready.add(final_key)


def _decode(row: Any) -> dict | None:
    if not row:
        return None
    result = dict(row)
    try:
        result["payload"] = json.loads(result.get("payload_json") or "{}")
    except (TypeError, ValueError):
        result["payload"] = {}
    return result


async def get_request(db_path: str, request_id: int) -> dict | None:
    await ensure_approval_schema(db_path)
    async with get_db(db_path) as conn:
        async with conn.execute(
            "SELECT * FROM approval_requests WHERE id = ?;",
            (int(request_id),),
        ) as cursor:
            return _decode(await cursor.fetchone())


async def create_request(
    db_path: str,
    request_type: str,
    target_id: int,
    target_label: str,
    requested_by: int,
    requested_name: str,
    payload: dict | None = None,
) -> tuple[dict, bool]:
    await ensure_approval_schema(db_path)
    async with get_db(db_path) as conn:
        await conn.execute("BEGIN IMMEDIATE;")
        async with conn.execute(
            """
            SELECT * FROM approval_requests
            WHERE request_type = ? AND target_id = ?
              AND status IN ('pending', 'processing')
            ORDER BY id DESC LIMIT 1;
            """,
            (request_type, int(target_id)),
        ) as cursor:
            existing = await cursor.fetchone()
        if existing:
            await conn.rollback()
            return _decode(existing), False

        cursor = await conn.execute(
            """
            INSERT INTO approval_requests (
                request_type, target_id, target_label, payload_json,
                requested_by, requested_name
            ) VALUES (?, ?, ?, ?, ?, ?);
            """,
            (
                request_type,
                int(target_id),
                str(target_label or "").strip(),
                json.dumps(payload or {}, ensure_ascii=False),
                int(requested_by),
                str(requested_name or "").strip(),
            ),
        )
        request_id = int(cursor.lastrowid)
        await conn.commit()
    request = await get_request(db_path, request_id)
    if not request:
        raise RuntimeError("تعذر إنشاء طلب الموافقة.")
    return request, True


async def set_owner_message(db_path: str, request_id: int, message_id: int) -> None:
    await ensure_approval_schema(db_path)
    async with get_db(db_path) as conn:
        await conn.execute(
            "UPDATE approval_requests SET owner_message_id = ? WHERE id = ?;",
            (int(message_id), int(request_id)),
        )
        await conn.commit()


async def claim_request(db_path: str, request_id: int, owner_id: int) -> dict | None:
    await ensure_approval_schema(db_path)
    async with get_db(db_path) as conn:
        await conn.execute("BEGIN IMMEDIATE;")
        cursor = await conn.execute(
            """
            UPDATE approval_requests
            SET status = 'processing', reviewed_by = ?
            WHERE id = ? AND status = 'pending';
            """,
            (int(owner_id), int(request_id)),
        )
        if cursor.rowcount != 1:
            await conn.rollback()
            return None
        await conn.commit()
    return await get_request(db_path, request_id)


async def finish_request(
    db_path: str,
    request_id: int,
    status: str,
    owner_id: int,
    reason: str = "",
    error_text: str = "",
) -> dict | None:
    if status not in {"approved", "rejected", "failed"}:
        raise ValueError("حالة الطلب غير صالحة.")
    await ensure_approval_schema(db_path)
    async with get_db(db_path) as conn:
        cursor = await conn.execute(
            """
            UPDATE approval_requests
            SET status = ?, reviewed_by = ?, review_reason = ?, error_text = ?,
                reviewed_at = CURRENT_TIMESTAMP
            WHERE id = ? AND status IN ('pending', 'processing');
            """,
            (status, int(owner_id), str(reason or ""), str(error_text or "")[:1500], int(request_id)),
        )
        if cursor.rowcount != 1:
            await conn.rollback()
            return None
        await conn.commit()
    return await get_request(db_path, request_id)


__all__ = [
    "claim_request",
    "create_request",
    "ensure_approval_schema",
    "finish_request",
    "get_request",
    "set_owner_message",
]
