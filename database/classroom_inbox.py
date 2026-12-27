import asyncio
import logging
from pathlib import Path
from typing import Any, Iterable

from .connections import get_db, schema_cache_key

logger = logging.getLogger(__name__)
_schema_lock = asyncio.Lock()
_ready: set[Any] = set()

VALID_STATUSES = frozenset({"pending", "processing", "approved", "rejected", "failed"})
CLAIM_TARGET_STATUSES = frozenset({"processing", "approved", "rejected"})
FINAL_STATUSES = frozenset({"approved", "rejected", "failed"})

_REQUIRED_COLUMNS: dict[str, str] = {
    "subject_id": "INTEGER DEFAULT NULL",
    "branch": "TEXT DEFAULT NULL",
    "lecture_num": "INTEGER DEFAULT NULL",
    "status": "TEXT NOT NULL DEFAULT 'pending'",
    "handled_by": "INTEGER DEFAULT NULL",
    "handled_by_name": "TEXT DEFAULT NULL",
    "message_id": "INTEGER DEFAULT NULL",
    "created_at": "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP",
    "updated_at": "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP",
}

_UNSET = object()


def _normalize_db_path(db_path: str | Path) -> Path:
    return Path(db_path)


def _normalize_hash(file_hash: str) -> str:
    return str(file_hash or "").strip()


async def init_classroom_inbox_schema(db_path: str | Path, *, force: bool = False) -> None:
    """Safely create/migrate the classroom_inbox table and indexes on startup."""
    path = _normalize_db_path(db_path)
    cache_key = schema_cache_key(str(path))
    if not force and cache_key is not None and cache_key in _ready:
        return

    async with _schema_lock:
        cache_key = schema_cache_key(str(path))
        if not force and cache_key is not None and cache_key in _ready:
            return

        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)

        async with get_db(str(path)) as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS classroom_inbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_hash TEXT NOT NULL UNIQUE,
                    subject_id INTEGER DEFAULT NULL,
                    branch TEXT DEFAULT NULL,
                    lecture_num INTEGER DEFAULT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'processing', 'approved', 'rejected', 'failed')),
                    handled_by INTEGER DEFAULT NULL,
                    handled_by_name TEXT DEFAULT NULL,
                    message_id INTEGER DEFAULT NULL,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE SET NULL
                );
                """
            )

            async with conn.execute("PRAGMA table_info(classroom_inbox);") as cursor:
                rows = await cursor.fetchall()
                existing_columns = {
                    row[1] if isinstance(row, tuple) else row["name"]
                    for row in rows
                }

            for col_name, col_def in _REQUIRED_COLUMNS.items():
                if col_name not in existing_columns:
                    await conn.execute(
                        f"ALTER TABLE classroom_inbox ADD COLUMN {col_name} {col_def};"
                    )
                    logger.info(
                        "Table 'classroom_inbox' migrated: added column '%s'",
                        col_name,
                    )

            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_classroom_inbox_status "
                "ON classroom_inbox(status, created_at);"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_classroom_inbox_message "
                "ON classroom_inbox(message_id);"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_classroom_inbox_subject "
                "ON classroom_inbox(subject_id, branch, lecture_num);"
            )
            await conn.commit()

        final_key = schema_cache_key(str(path))
        if final_key is not None:
            _ready.add(final_key)


async def get_item_by_hash(db_path: str | Path, file_hash: str) -> dict | None:
    cleaned_hash = _normalize_hash(file_hash)
    if not cleaned_hash:
        return None
    async with get_db(str(_normalize_db_path(db_path))) as conn:
        async with conn.execute(
            "SELECT * FROM classroom_inbox WHERE file_hash = ? LIMIT 1;",
            (cleaned_hash,),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def get_item_by_id(db_path: str | Path, item_id: int) -> dict | None:
    async with get_db(str(_normalize_db_path(db_path))) as conn:
        async with conn.execute(
            "SELECT * FROM classroom_inbox WHERE id = ? LIMIT 1;",
            (int(item_id),),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def get_item_by_message_id(db_path: str | Path, message_id: int) -> dict | None:
    async with get_db(str(_normalize_db_path(db_path))) as conn:
        async with conn.execute(
            "SELECT * FROM classroom_inbox WHERE message_id = ? LIMIT 1;",
            (int(message_id),),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def create_inbox_item(
    db_path: str | Path,
    file_hash: str,
    subject_id: int | None = None,
    branch: str | None = None,
    lecture_num: int | None = None,
    message_id: int | None = None,
) -> tuple[dict | None, bool]:
    """Atomically insert a pending classroom_inbox item if file_hash does not exist.

    Returns ``(item_dict, created)``.
    """
    cleaned_hash = _normalize_hash(file_hash)
    if not cleaned_hash:
        raise ValueError("file_hash must not be empty.")

    clean_branch = str(branch).strip() if branch is not None and str(branch).strip() else None
    clean_subject_id = int(subject_id) if subject_id is not None else None
    clean_lecture_num = int(lecture_num) if lecture_num is not None else None
    clean_message_id = int(message_id) if message_id is not None else None

    async with get_db(str(_normalize_db_path(db_path))) as conn:
        await conn.execute("BEGIN IMMEDIATE;")
        cursor = await conn.execute(
            """
            INSERT OR IGNORE INTO classroom_inbox (
                file_hash, subject_id, branch, lecture_num, status, message_id
            ) VALUES (?, ?, ?, ?, 'pending', ?);
            """,
            (
                cleaned_hash,
                clean_subject_id,
                clean_branch,
                clean_lecture_num,
                clean_message_id,
            ),
        )
        created = cursor.rowcount == 1
        async with conn.execute(
            "SELECT * FROM classroom_inbox WHERE file_hash = ? LIMIT 1;",
            (cleaned_hash,),
        ) as sel_cursor:
            row = await sel_cursor.fetchone()
        await conn.commit()
        return (dict(row) if row else None), created


async def update_item_message_id(
    db_path: str | Path,
    file_hash: str,
    message_id: int,
) -> bool:
    cleaned_hash = _normalize_hash(file_hash)
    if not cleaned_hash:
        return False
    async with get_db(str(_normalize_db_path(db_path))) as conn:
        cursor = await conn.execute(
            """
            UPDATE classroom_inbox
            SET message_id = ?, updated_at = CURRENT_TIMESTAMP
            WHERE file_hash = ?;
            """,
            (int(message_id), cleaned_hash),
        )
        await conn.commit()
        return cursor.rowcount == 1


async def update_item_metadata(
    db_path: str | Path,
    file_hash: str,
    *,
    subject_id: int | None | object = _UNSET,
    branch: str | None | object = _UNSET,
    lecture_num: int | None | object = _UNSET,
    allowed_statuses: Iterable[str] = ("pending",),
) -> dict | None:
    """Update editable metadata fields on a classroom_inbox item if status matches."""
    cleaned_hash = _normalize_hash(file_hash)
    if not cleaned_hash:
        return None

    allowed = tuple(allowed_statuses)
    if not allowed or any(st not in VALID_STATUSES for st in allowed):
        raise ValueError(f"Invalid allowed_statuses: {allowed_statuses!r}")

    assignments: list[str] = []
    params: list[object] = []

    if subject_id is not _UNSET:
        assignments.append("subject_id = ?")
        params.append(int(subject_id) if subject_id is not None else None)
    if branch is not _UNSET:
        assignments.append("branch = ?")
        params.append(str(branch).strip() if branch is not None and str(branch).strip() else None)
    if lecture_num is not _UNSET:
        assignments.append("lecture_num = ?")
        params.append(int(lecture_num) if lecture_num is not None else None)

    if not assignments:
        return await get_item_by_hash(db_path, cleaned_hash)

    assignments.append("updated_at = CURRENT_TIMESTAMP")
    placeholders = ", ".join("?" for _ in allowed)
    params.append(cleaned_hash)
    params.extend(allowed)

    async with get_db(str(_normalize_db_path(db_path))) as conn:
        await conn.execute("BEGIN IMMEDIATE;")
        cursor = await conn.execute(
            f"""
            UPDATE classroom_inbox
            SET {", ".join(assignments)}
            WHERE file_hash = ? AND status IN ({placeholders});
            """,
            tuple(params),
        )
        if cursor.rowcount != 1:
            await conn.rollback()
            return None
        async with conn.execute(
            "SELECT * FROM classroom_inbox WHERE file_hash = ? LIMIT 1;",
            (cleaned_hash,),
        ) as sel_cursor:
            row = await sel_cursor.fetchone()
        await conn.commit()
        return dict(row) if row else None


async def try_transition_status(
    db_path: str | Path,
    file_hash: str,
    expected_statuses: str | Iterable[str],
    new_status: str,
    handled_by: int | None = None,
    handled_by_name: str | None = None,
    message_id: int | None = None,
) -> dict | None:
    """Atomically transition an item's status in a single SQL UPDATE.

    Verifies ``cursor.rowcount == 1`` inside ``BEGIN IMMEDIATE`` to prevent
    concurrent double-processing or double-publishing when multiple admins
    click at the exact same moment.
    """
    cleaned_hash = _normalize_hash(file_hash)
    if not cleaned_hash:
        return None

    if new_status not in VALID_STATUSES:
        raise ValueError(f"Invalid target status: {new_status!r}")

    if isinstance(expected_statuses, str):
        allowed = (expected_statuses,)
    else:
        allowed = tuple(expected_statuses)

    if not allowed or any(st not in VALID_STATUSES for st in allowed):
        raise ValueError(f"Invalid expected_statuses: {expected_statuses!r}")

    clean_handler_id = int(handled_by) if handled_by is not None else None
    clean_handler_name = (
        str(handled_by_name).strip() if handled_by_name is not None else None
    )
    clean_message_id = int(message_id) if message_id is not None else None

    placeholders = ", ".join("?" for _ in allowed)

    async with get_db(str(_normalize_db_path(db_path))) as conn:
        await conn.execute("BEGIN IMMEDIATE;")
        cursor = await conn.execute(
            f"""
            UPDATE classroom_inbox
            SET status = ?,
                handled_by = COALESCE(?, handled_by),
                handled_by_name = COALESCE(?, handled_by_name),
                message_id = COALESCE(?, message_id),
                updated_at = CURRENT_TIMESTAMP
            WHERE file_hash = ?
              AND status IN ({placeholders});
            """,
            (
                new_status,
                clean_handler_id,
                clean_handler_name,
                clean_message_id,
                cleaned_hash,
                *allowed,
            ),
        )
        if cursor.rowcount != 1:
            await conn.rollback()
            return None

        async with conn.execute(
            "SELECT * FROM classroom_inbox WHERE file_hash = ? LIMIT 1;",
            (cleaned_hash,),
        ) as sel_cursor:
            row = await sel_cursor.fetchone()
        await conn.commit()
        return dict(row) if row else None


async def try_claim_item(
    db_path: str | Path,
    file_hash: str,
    handled_by: int,
    handled_by_name: str = "",
    target_status: str = "processing",
) -> dict | None:
    """Atomically claim a pending item (pending -> processing / approved / rejected).

    Returns the updated row dict only for the single winning admin; concurrent
    callers receive ``None``.
    """
    if target_status not in CLAIM_TARGET_STATUSES:
        raise ValueError(
            f"target_status must be one of {sorted(CLAIM_TARGET_STATUSES)}, got {target_status!r}"
        )
    return await try_transition_status(
        db_path=db_path,
        file_hash=file_hash,
        expected_statuses=("pending",),
        new_status=target_status,
        handled_by=handled_by,
        handled_by_name=handled_by_name,
    )


async def finalize_item(
    db_path: str | Path,
    file_hash: str,
    status: str,
    handled_by: int,
    handled_by_name: str = "",
) -> dict | None:
    """Atomically finalize a pending/processing item to approved/rejected/failed."""
    if status not in FINAL_STATUSES:
        raise ValueError(
            f"Final status must be one of {sorted(FINAL_STATUSES)}, got {status!r}"
        )
    return await try_transition_status(
        db_path=db_path,
        file_hash=file_hash,
        expected_statuses=("pending", "processing"),
        new_status=status,
        handled_by=handled_by,
        handled_by_name=handled_by_name,
    )


async def release_claimed_item(
    db_path: str | Path,
    file_hash: str,
    handled_by: int | None = None,
) -> dict | None:
    """Atomically release a 'processing' item back to 'pending' (e.g. on transient publish error)."""
    cleaned_hash = _normalize_hash(file_hash)
    if not cleaned_hash:
        return None

    where_extra = " AND handled_by = ?" if handled_by is not None else ""
    params: list[object] = [cleaned_hash]
    if handled_by is not None:
        params.append(int(handled_by))

    async with get_db(str(_normalize_db_path(db_path))) as conn:
        await conn.execute("BEGIN IMMEDIATE;")
        cursor = await conn.execute(
            f"""
            UPDATE classroom_inbox
            SET status = 'pending',
                handled_by = NULL,
                handled_by_name = NULL,
                updated_at = CURRENT_TIMESTAMP
            WHERE file_hash = ?
              AND status = 'processing'{where_extra};
            """,
            tuple(params),
        )
        if cursor.rowcount != 1:
            await conn.rollback()
            return None

        async with conn.execute(
            "SELECT * FROM classroom_inbox WHERE file_hash = ? LIMIT 1;",
            (cleaned_hash,),
        ) as sel_cursor:
            row = await sel_cursor.fetchone()
        await conn.commit()
        return dict(row) if row else None


__all__ = [
    "CLAIM_TARGET_STATUSES",
    "FINAL_STATUSES",
    "VALID_STATUSES",
    "create_inbox_item",
    "finalize_item",
    "get_item_by_hash",
    "get_item_by_id",
    "get_item_by_message_id",
    "init_classroom_inbox_schema",
    "release_claimed_item",
    "try_claim_item",
    "try_transition_status",
    "update_item_message_id",
    "update_item_metadata",
]
