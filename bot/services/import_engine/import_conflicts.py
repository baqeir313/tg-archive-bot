import logging
import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from config import config

try:
    from database.connections import get_db
except ImportError:
    try:
        from database.db import get_db
    except ImportError:
        from database import get_db

logger = logging.getLogger(__name__)


@dataclass
class ConflictItem:
    id: int
    job_id: str
    admin_id: int
    department_id: int
    academic_year: int
    course: int
    subject_name: str
    subject_id: int
    content_kind: str
    item_number: int
    proposed_number: int
    candidate_url: str
    candidate_title: str
    candidate_file_id: str
    candidate_file_unique_id: str
    candidate_channel_id: str
    candidate_message_id: int
    existing_lecture_id: int
    existing_url: str
    existing_title: str
    existing_message_id: int
    status: str
    resolution_action: Optional[str]
    created_at: str
    resolved_at: Optional[str]


@dataclass
class ConflictPagination:
    items: List[ConflictItem]
    current_page: int
    total_pages: int
    total_count: int


@dataclass
class ConflictNavigation:
    current_item: ConflictItem
    current_index: int
    total_count: int
    prev_conflict_id: Optional[int]
    next_conflict_id: Optional[int]


@dataclass
class JobConflictSummary:
    job_id: str
    admin_id: int
    department_id: int
    department_name: str
    total_conflicts: int
    pending_count: int
    resolved_count: int
    created_at: str


async def ensure_conflicts_table() -> None:
    """
    إنشاء جدول التعارضات والتأكد التلقائي من وجود كافة الأعمدة والفهارس
    لمنع أخطاء OperationalError الناتجة عن اختلاف نسخ قواعد البيانات.
    """
    async with get_db(config.database_path) as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS import_conflicts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL DEFAULT 'default_job',
                admin_id INTEGER NOT NULL DEFAULT 0,
                department_id INTEGER NOT NULL DEFAULT 0,
                academic_year INTEGER NOT NULL DEFAULT 1,
                course INTEGER NOT NULL DEFAULT 1,
                subject_name TEXT NOT NULL DEFAULT '',
                subject_id INTEGER DEFAULT 0,
                content_kind TEXT NOT NULL DEFAULT 'lecture',
                item_number INTEGER NOT NULL DEFAULT 1,
                proposed_number INTEGER DEFAULT 0,
                candidate_url TEXT NOT NULL DEFAULT '',
                candidate_title TEXT DEFAULT '',
                candidate_file_id TEXT DEFAULT '',
                candidate_file_unique_id TEXT DEFAULT '',
                candidate_channel_id TEXT DEFAULT '',
                candidate_message_id INTEGER DEFAULT 0,
                existing_lecture_id INTEGER DEFAULT 0,
                existing_url TEXT DEFAULT '',
                existing_title TEXT DEFAULT '',
                existing_message_id INTEGER DEFAULT 0,
                status TEXT DEFAULT 'pending',
                resolution_action TEXT DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                resolved_at TIMESTAMP DEFAULT NULL
            );
            """
        )

        # التحقق من الأعمدة وترقيتها ديناميكياً لتفادي تضارب المخططات القديمة والجديدة
        async with conn.execute("PRAGMA table_info(import_conflicts);") as cur:
            rows = await cur.fetchall()
            existing_cols = {r[1] if isinstance(r, tuple) else r["name"] for r in rows}

        required_columns = {
            "job_id": "TEXT NOT NULL DEFAULT 'default_job'",
            "department_id": "INTEGER NOT NULL DEFAULT 0",
            "academic_year": "INTEGER NOT NULL DEFAULT 1",
            "course": "INTEGER NOT NULL DEFAULT 1",
            "subject_name": "TEXT NOT NULL DEFAULT ''",
            "subject_id": "INTEGER DEFAULT 0",
            "content_kind": "TEXT NOT NULL DEFAULT 'lecture'",
            "item_number": "INTEGER NOT NULL DEFAULT 1",
            "proposed_number": "INTEGER DEFAULT 0",
            "candidate_url": "TEXT NOT NULL DEFAULT ''",
            "candidate_title": "TEXT DEFAULT ''",
            "candidate_file_id": "TEXT DEFAULT ''",
            "candidate_file_unique_id": "TEXT DEFAULT ''",
            "candidate_channel_id": "TEXT DEFAULT ''",
            "candidate_message_id": "INTEGER DEFAULT 0",
            "existing_lecture_id": "INTEGER DEFAULT 0",
            "existing_url": "TEXT DEFAULT ''",
            "existing_title": "TEXT DEFAULT ''",
            "existing_message_id": "INTEGER DEFAULT 0",
            "status": "TEXT DEFAULT 'pending'",
            "resolution_action": "TEXT DEFAULT NULL",
            "resolved_at": "TIMESTAMP DEFAULT NULL",
            # أسماء بديلة للتوافق مع ملف database/import_conflicts.py
            "lecture_number": "INTEGER DEFAULT 1",
            "old_post_url": "TEXT DEFAULT ''",
            "new_post_url": "TEXT DEFAULT ''",
            "title": "TEXT DEFAULT ''",
        }

        for col_name, col_def in required_columns.items():
            if col_name not in existing_cols:
                try:
                    await conn.execute(f"ALTER TABLE import_conflicts ADD COLUMN {col_name} {col_def};")
                except Exception:
                    pass

        await conn.execute("CREATE INDEX IF NOT EXISTS idx_conflicts_job ON import_conflicts(job_id, status);")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_conflicts_admin ON import_conflicts(admin_id, status);")
        await conn.commit()


def _get_val(row: Any, key: str, fallback: Any = None) -> Any:
    """استخراج قيمة الحقل بأمان سواء كان السطر كائن dict أو aiosqlite.Row."""
    try:
        if isinstance(row, dict):
            val = row.get(key)
        elif hasattr(row, "keys") and key in row.keys():
            val = row[key]
        else:
            val = None
        return fallback if val is None else val
    except Exception:
        return fallback


def _row_to_conflict(row: Any) -> ConflictItem:
    """تحويل السجل إلى كائن ConflictItem مع معالجة الأسماء البديلة للحقول."""
    item_num = _get_val(row, "item_number")
    if item_num is None or item_num == 0:
        item_num = _get_val(row, "lecture_number", 1)

    candidate_url = _get_val(row, "candidate_url") or _get_val(row, "new_post_url", "")
    existing_url = _get_val(row, "existing_url") or _get_val(row, "old_post_url", "")
    title = _get_val(row, "candidate_title") or _get_val(row, "title", "")

    return ConflictItem(
        id=_get_val(row, "id", 0),
        job_id=str(_get_val(row, "job_id", "default_job")),
        admin_id=_get_val(row, "admin_id", 0),
        department_id=_get_val(row, "department_id", 0),
        academic_year=_get_val(row, "academic_year", 1),
        course=_get_val(row, "course", 1),
        subject_name=str(_get_val(row, "subject_name", "")),
        subject_id=_get_val(row, "subject_id", 0),
        content_kind=str(_get_val(row, "content_kind", "lecture")),
        item_number=int(item_num),
        proposed_number=int(_get_val(row, "proposed_number", 0)),
        candidate_url=str(candidate_url),
        candidate_title=str(title),
        candidate_file_id=str(_get_val(row, "candidate_file_id", "")),
        candidate_file_unique_id=str(_get_val(row, "candidate_file_unique_id", "")),
        candidate_channel_id=str(_get_val(row, "candidate_channel_id", "")),
        candidate_message_id=int(_get_val(row, "candidate_message_id", 0)),
        existing_lecture_id=int(_get_val(row, "existing_lecture_id", 0)),
        existing_url=str(existing_url),
        existing_title=str(_get_val(row, "existing_title", "")),
        existing_message_id=int(_get_val(row, "existing_message_id", 0)),
        status=str(_get_val(row, "status", "pending")),
        resolution_action=_get_val(row, "resolution_action"),
        created_at=str(_get_val(row, "created_at", "")),
        resolved_at=str(_get_val(row, "resolved_at")) if _get_val(row, "resolved_at") else None,
    )


async def get_conflict(conflict_id: int) -> Optional[ConflictItem]:
    await ensure_conflicts_table()
    async with get_db(config.database_path) as conn:
        async with conn.execute(
            "SELECT * FROM import_conflicts WHERE id = ? LIMIT 1;",
            (conflict_id,),
        ) as cur:
            row = await cur.fetchone()
            return _row_to_conflict(row) if row else None


async def count_pending_conflicts(
    admin_id: Optional[int] = None,
    job_id: Optional[str] = None,
) -> int:
    await ensure_conflicts_table()
    conditions = ["status = 'pending'"]
    params: List[Any] = []

    if admin_id is not None:
        conditions.append("admin_id = ?")
        params.append(admin_id)

    if job_id is not None:
        conditions.append("job_id = ?")
        params.append(job_id)

    query = f"SELECT COUNT(*) as count FROM import_conflicts WHERE {' AND '.join(conditions)};"

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, tuple(params)) as cur:
            row = await cur.fetchone()
            return int(row["count"]) if row and row["count"] is not None else 0


async def get_conflicts_queue(
    admin_id: Optional[int] = None,
    job_id: Optional[str] = None,
    status: str = "pending",
    page: int = 1,
    page_size: int = 8,
) -> ConflictPagination:
    await ensure_conflicts_table()
    page = max(1, page)

    conditions = ["status = ?"]
    params: List[Any] = [status]

    if admin_id is not None:
        conditions.append("admin_id = ?")
        params.append(admin_id)

    if job_id is not None:
        conditions.append("job_id = ?")
        params.append(job_id)

    where_clause = f"WHERE {' AND '.join(conditions)}"

    async with get_db(config.database_path) as conn:
        count_query = f"SELECT COUNT(*) FROM import_conflicts {where_clause};"
        async with conn.execute(count_query, tuple(params)) as cur:
            row = await cur.fetchone()
            total_count = int(row[0]) if row and row[0] is not None else 0

        total_pages = max(1, math.ceil(total_count / page_size))
        page = min(page, total_pages)
        offset = (page - 1) * page_size

        select_query = f"""
        SELECT * FROM import_conflicts
        {where_clause}
        ORDER BY id ASC
        LIMIT ? OFFSET ?;
        """
        select_params = list(params) + [page_size, offset]

        async with conn.execute(select_query, tuple(select_params)) as cur:
            rows = await cur.fetchall()
            items = [_row_to_conflict(r) for r in rows]

    return ConflictPagination(
        items=items,
        current_page=page,
        total_pages=total_pages,
        total_count=total_count,
    )


async def get_conflict_navigation(
    conflict_id: int,
    admin_id: Optional[int] = None,
    job_id: Optional[str] = None,
) -> Optional[ConflictNavigation]:
    await ensure_conflicts_table()
    current_item = await get_conflict(conflict_id)
    if not current_item:
        return None

    conditions = ["status = 'pending'"]
    params: List[Any] = []

    if admin_id is not None:
        conditions.append("admin_id = ?")
        params.append(admin_id)

    if job_id is not None:
        conditions.append("job_id = ?")
        params.append(job_id)

    query = f"SELECT id FROM import_conflicts WHERE {' AND '.join(conditions)} ORDER BY id ASC;"

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, tuple(params)) as cur:
            rows = await cur.fetchall()
            ids = [int(r["id"]) for r in rows]

    if conflict_id not in ids:
        ids.append(conflict_id)
        ids.sort()

    idx = ids.index(conflict_id)
    prev_id = ids[idx - 1] if idx > 0 else None
    next_id = ids[idx + 1] if idx < len(ids) - 1 else None

    return ConflictNavigation(
        current_item=current_item,
        current_index=idx + 1,
        total_count=len(ids),
        prev_conflict_id=prev_id,
        next_conflict_id=next_id,
    )


async def get_next_pending_conflict(
    admin_id: Optional[int] = None,
    job_id: Optional[str] = None,
    exclude_id: Optional[int] = None,
) -> Optional[ConflictItem]:
    await ensure_conflicts_table()
    conditions = ["status = 'pending'"]
    params: List[Any] = []

    if admin_id is not None:
        conditions.append("admin_id = ?")
        params.append(admin_id)

    if job_id is not None:
        conditions.append("job_id = ?")
        params.append(job_id)

    if exclude_id is not None:
        conditions.append("id != ?")
        params.append(exclude_id)

    query = f"SELECT * FROM import_conflicts WHERE {' AND '.join(conditions)} ORDER BY id ASC LIMIT 1;"

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, tuple(params)) as cur:
            row = await cur.fetchone()
            return _row_to_conflict(row) if row else None


async def get_active_jobs_summary(
    admin_id: Optional[int] = None,
) -> List[JobConflictSummary]:
    await ensure_conflicts_table()
    params: List[Any] = []
    admin_filter = ""
    if admin_id is not None:
        admin_filter = "WHERE c.admin_id = ?"
        params.append(admin_id)

    query = f"""
    SELECT 
        c.job_id,
        c.admin_id,
        c.department_id,
        COALESCE(d.name, 'غير محدد') as department_name,
        COUNT(c.id) as total_conflicts,
        SUM(CASE WHEN c.status = 'pending' THEN 1 ELSE 0 END) as pending_count,
        SUM(CASE WHEN c.status = 'resolved' THEN 1 ELSE 0 END) as resolved_count,
        MIN(c.created_at) as created_at
    FROM import_conflicts c
    LEFT JOIN departments d ON d.id = c.department_id
    {admin_filter}
    GROUP BY c.job_id
    ORDER BY MAX(c.id) DESC;
    """

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, tuple(params)) as cur:
            rows = await cur.fetchall()
            summaries = []
            for r in rows:
                s = JobConflictSummary(
                    job_id=str(r["job_id"]),
                    admin_id=int(r["admin_id"]),
                    department_id=int(r["department_id"]),
                    department_name=str(r["department_name"]),
                    total_conflicts=int(r["total_conflicts"]),
                    pending_count=int(r["pending_count"] or 0),
                    resolved_count=int(r["resolved_count"] or 0),
                    created_at=str(r["created_at"]),
                )
                summaries.append(s)
            return summaries


async def get_conflicts_by_subject(
    subject_id: int,
    status: str = "pending",
) -> List[ConflictItem]:
    await ensure_conflicts_table()
    async with get_db(config.database_path) as conn:
        async with conn.execute(
            """
            SELECT * FROM import_conflicts
            WHERE subject_id = ? AND status = ?
            ORDER BY item_number ASC;
            """,
            (subject_id, status),
        ) as cur:
            rows = await cur.fetchall()
            return [_row_to_conflict(r) for r in rows]


async def resolve_conflict(
    conflict_id: int,
    resolution_action: str,
    status: str = "resolved",
) -> bool:
    """تحديث حالة التعارض عند فضه وتسجيل توقيت الفض."""
    await ensure_conflicts_table()
    try:
        async with get_db(config.database_path) as conn:
            cur = await conn.execute(
                """
                UPDATE import_conflicts 
                SET status = ?, resolution_action = ?, resolved_at = CURRENT_TIMESTAMP 
                WHERE id = ?;
                """,
                (status, resolution_action, conflict_id),
            )
            await conn.commit()
            return cur.rowcount > 0
    except Exception as e:
        logger.error("Failed to resolve conflict %s in import_engine: %s", conflict_id, e)
        return False


async def purge_resolved_conflicts(days_old: int = 7) -> int:
    await ensure_conflicts_table()
    query = """
    DELETE FROM import_conflicts
    WHERE status = 'resolved'
    AND resolved_at <= datetime('now', '-' || ? || ' days');
    """
    try:
        async with get_db(config.database_path) as conn:
            cur = await conn.execute(query, (days_old,))
            await conn.commit()
            return cur.rowcount
    except Exception as e:
        logger.error("Failed to purge resolved conflicts: %s", e)
        return 0


async def delete_job_conflicts(job_id: str) -> int:
    await ensure_conflicts_table()
    query = "DELETE FROM import_conflicts WHERE job_id = ?;"
    try:
        async with get_db(config.database_path) as conn:
            cur = await conn.execute(query, (job_id,))
            await conn.commit()
            return cur.rowcount
    except Exception as e:
        logger.error("Failed to delete conflicts for job %s: %s", job_id, e)
        return 0