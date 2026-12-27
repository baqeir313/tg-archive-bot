import asyncio
import logging
from typing import Any, Dict, List, Optional

try:
    from .connections import get_db, schema_cache_key
except ImportError:
    try:
        from database.connections import get_db, schema_cache_key
    except ImportError:
        from database.db import get_db
        schema_cache_key = lambda _p: None

logger = logging.getLogger(__name__)
_schema_lock = asyncio.Lock()
_ready: set[Any] = set()

__all__ = [
    "ensure_conflicts_table",
    "add_conflict",
    "get_pending_conflicts",
    "get_conflict_by_id",
    "get_next_pending_conflict",
    "count_pending_conflicts",
    "resolve_conflict",
    "clear_admin_conflicts",
    "get_all_resolved_conflicts",
]


def _normalize_conflict_row(row: Any) -> Dict[str, Any]:
    """
    توحيد ومطابقة أسماء الحقول بين النظام القديم ونظام محرك الاستيراد الحديث:
    - يضمن وجود (lecture_number و item_number) معاً.
    - يضمن وجود (old_post_url و existing_url) معاً.
    - يضمن وجود (new_post_url و candidate_url) معاً.
    - يضمن وجود (title و candidate_title) معاً.
    """
    if not row:
        return {}

    d = dict(row)

    # توحيد رقم العنصر / المحاضرة
    num = d.get("lecture_number") or d.get("item_number") or 1
    d["lecture_number"] = int(num)
    d["item_number"] = int(num)

    # توحيد الرابط القديم
    old_url = str(d.get("old_post_url") or d.get("existing_url") or "").strip()
    d["old_post_url"] = old_url
    d["existing_url"] = old_url

    # توحيد الرابط الجديد المستورد
    new_url = str(d.get("new_post_url") or d.get("candidate_url") or "").strip()
    d["new_post_url"] = new_url
    d["candidate_url"] = new_url

    # توحيد العنوان
    title = str(d.get("title") or d.get("candidate_title") or "").strip()
    d["title"] = title
    d["candidate_title"] = title

    # ضمان الحقول التوضيحية
    if not d.get("subject_name"):
        d["subject_name"] = "مادة غير محددة"
    if not d.get("department_name"):
        d["department_name"] = "قسم غير محدد"

    return d


async def ensure_conflicts_table(db_path: str, *, force: bool = False) -> None:
    """
    إنشاء وتحديث جدول التعارضات والتأكد التلقائي من توافق كافة الأعمدة
    بين واجهات لوحة التحكم ومحرك import_engine لمنع أخطاء OperationalError.
    """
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
                CREATE TABLE IF NOT EXISTS import_conflicts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL DEFAULT 'legacy_job',
                    admin_id INTEGER NOT NULL DEFAULT 0,
                    department_id INTEGER NOT NULL DEFAULT 0,
                    academic_year INTEGER NOT NULL DEFAULT 1,
                    course INTEGER NOT NULL DEFAULT 1,
                    subject_name TEXT NOT NULL DEFAULT '',
                    subject_id INTEGER NOT NULL DEFAULT 0,
                    content_kind TEXT NOT NULL DEFAULT 'lecture',
                    lecture_number INTEGER NOT NULL DEFAULT 1,
                    item_number INTEGER NOT NULL DEFAULT 1,
                    proposed_number INTEGER DEFAULT 0,
                    old_post_url TEXT NOT NULL DEFAULT '',
                    existing_url TEXT NOT NULL DEFAULT '',
                    new_post_url TEXT NOT NULL DEFAULT '',
                    candidate_url TEXT NOT NULL DEFAULT '',
                    title TEXT DEFAULT '',
                    candidate_title TEXT DEFAULT '',
                    candidate_file_id TEXT DEFAULT '',
                    candidate_file_unique_id TEXT DEFAULT '',
                    candidate_channel_id TEXT DEFAULT '',
                    candidate_message_id INTEGER DEFAULT 0,
                    existing_lecture_id INTEGER DEFAULT 0,
                    existing_title TEXT DEFAULT '',
                    existing_message_id INTEGER DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'pending',
                    resolution_action TEXT DEFAULT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    resolved_at TIMESTAMP DEFAULT NULL
                );
                """
            )

            # فحص وترقية الأعمدة ديناميكياً لأي قاعدة بيانات قديمة
            async with conn.execute("PRAGMA table_info(import_conflicts);") as cur:
                rows = await cur.fetchall()
                existing_cols = {r[1] if isinstance(r, tuple) else r["name"] for r in rows}

            schema_extensions = {
                "job_id": "TEXT NOT NULL DEFAULT 'legacy_job'",
                "department_id": "INTEGER NOT NULL DEFAULT 0",
                "academic_year": "INTEGER NOT NULL DEFAULT 1",
                "course": "INTEGER NOT NULL DEFAULT 1",
                "subject_name": "TEXT NOT NULL DEFAULT ''",
                "item_number": "INTEGER NOT NULL DEFAULT 1",
                "lecture_number": "INTEGER NOT NULL DEFAULT 1",
                "proposed_number": "INTEGER DEFAULT 0",
                "existing_url": "TEXT NOT NULL DEFAULT ''",
                "candidate_url": "TEXT NOT NULL DEFAULT ''",
                "old_post_url": "TEXT NOT NULL DEFAULT ''",
                "new_post_url": "TEXT NOT NULL DEFAULT ''",
                "title": "TEXT DEFAULT ''",
                "candidate_title": "TEXT DEFAULT ''",
                "candidate_file_id": "TEXT DEFAULT ''",
                "candidate_file_unique_id": "TEXT DEFAULT ''",
                "candidate_channel_id": "TEXT DEFAULT ''",
                "candidate_message_id": "INTEGER DEFAULT 0",
                "existing_lecture_id": "INTEGER DEFAULT 0",
                "existing_title": "TEXT DEFAULT ''",
                "existing_message_id": "INTEGER DEFAULT 0",
                "content_kind": "TEXT NOT NULL DEFAULT 'lecture'",
                "resolution_action": "TEXT DEFAULT NULL",
                "resolved_at": "TIMESTAMP DEFAULT NULL",
            }

            for col, col_def in schema_extensions.items():
                if col not in existing_cols:
                    try:
                        await conn.execute(f"ALTER TABLE import_conflicts ADD COLUMN {col} {col_def};")
                    except Exception:
                        pass

            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_import_conflicts_pending ON import_conflicts(admin_id, status);"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_import_conflicts_subj ON import_conflicts(subject_id, status);"
            )
            await conn.commit()

        final_key = schema_cache_key(db_path)
        if final_key is not None:
            _ready.add(final_key)


async def add_conflict(
    db_path: str,
    admin_id: int,
    subject_id: int,
    lecture_number: int,
    content_kind: str = "lecture",
    old_post_url: str = "",
    new_post_url: str = "",
    title: str = "",
) -> Optional[int]:
    """
    إضافة تعارض جديد مع المعالجة الذكية:
    1. إذا كان الرابطان متطابقين، يتم تجاهل التعارض فوراً واعتباره تحديثاً عادياً.
    2. إذا كان هناك تعارض معلق لنفس المحاضرة مسبقاً، يُحدّث التعارض القائم بدلاً من مضاعفة البطاقات.
    3. يملأ كلا حقلي المسميات (القديمة والحديثة) لضمان توافق كافة الدوال.
    """
    clean_old = (old_post_url or "").strip()
    clean_new = (new_post_url or "").strip()
    clean_title = (title or "").strip()

    # إذا تطابق الرابطان تماماً، لا حاجة لإثارة تعارض
    if clean_old and clean_new and clean_old == clean_new:
        return None

    await ensure_conflicts_table(db_path)

    async with get_db(db_path) as conn:
        try:
            # التحقق هل يوجد تعارض قيد الانتظار لنفس المشرف والمادة والمحاضرة
            async with conn.execute(
                """
                SELECT id FROM import_conflicts
                WHERE admin_id = ? AND subject_id = ? 
                  AND (lecture_number = ? OR item_number = ?)
                  AND content_kind = ? AND status = 'pending' 
                LIMIT 1;
                """,
                (admin_id, subject_id, lecture_number, lecture_number, content_kind),
            ) as cur:
                existing_row = await cur.fetchone()

            if existing_row:
                conflict_id = existing_row["id"]
                await conn.execute(
                    """
                    UPDATE import_conflicts
                    SET old_post_url = ?, existing_url = ?,
                        new_post_url = ?, candidate_url = ?,
                        title = ?, candidate_title = ?,
                        created_at = CURRENT_TIMESTAMP
                    WHERE id = ?;
                    """,
                    (
                        clean_old, clean_old,
                        clean_new, clean_new,
                        clean_title, clean_title,
                        conflict_id,
                    ),
                )
                await conn.commit()
                return conflict_id

            # إدراج تعارض جديد مع تعبئة المسميات المتطابقة
            cur = await conn.execute(
                """
                INSERT INTO import_conflicts (
                    admin_id, subject_id, lecture_number, item_number, content_kind,
                    old_post_url, existing_url, new_post_url, candidate_url,
                    title, candidate_title, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending');
                """,
                (
                    admin_id,
                    subject_id,
                    lecture_number,
                    lecture_number,
                    content_kind,
                    clean_old,
                    clean_old,
                    clean_new,
                    clean_new,
                    clean_title,
                    clean_title,
                ),
            )
            await conn.commit()
            return cur.lastrowid
        except Exception as e:
            logger.error("Error in database.import_conflicts.add_conflict: %s", e)
            return None


async def get_pending_conflicts(
    db_path: str, admin_id: int
) -> List[Dict[str, Any]]:
    """استرجاع قائمة التعارضات المعلقة لمشرف محدد مع دمج أسماء المواد والأقسام."""
    await ensure_conflicts_table(db_path)
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                """
                SELECT c.*, 
                       COALESCE(s.name, c.subject_name, 'مادة غير محددة') AS subject_name, 
                       COALESCE(s.academic_year, c.academic_year, 1) AS academic_year, 
                       COALESCE(s.course, c.course, 1) AS course, 
                       COALESCE(d.name, 'قسم غير محدد') AS department_name
                FROM import_conflicts c
                LEFT JOIN subjects s ON c.subject_id = s.id
                LEFT JOIN departments d ON s.department_id = d.id
                WHERE c.admin_id = ? AND c.status = 'pending'
                ORDER BY c.id ASC;
                """,
                (admin_id,),
            ) as cur:
                rows = await cur.fetchall()
                return [_normalize_conflict_row(r) for r in rows]
        except Exception as e:
            logger.error("Error in get_pending_conflicts: %s", e)
            return []


async def get_conflict_by_id(
    db_path: str, conflict_id: int
) -> Optional[Dict[str, Any]]:
    """جلب بيانات تعارض محدد بمعرفه."""
    await ensure_conflicts_table(db_path)
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                """
                SELECT c.*, 
                       COALESCE(s.name, c.subject_name, 'مادة غير محددة') AS subject_name, 
                       COALESCE(s.academic_year, c.academic_year, 1) AS academic_year, 
                       COALESCE(s.course, c.course, 1) AS course, 
                       COALESCE(d.name, 'قسم غير محدد') AS department_name
                FROM import_conflicts c
                LEFT JOIN subjects s ON c.subject_id = s.id
                LEFT JOIN departments d ON s.department_id = d.id
                WHERE c.id = ?;
                """,
                (conflict_id,),
            ) as cur:
                row = await cur.fetchone()
                return _normalize_conflict_row(row) if row else None
        except Exception as e:
            logger.error("Error in get_conflict_by_id: %s", e)
            return None


async def get_next_pending_conflict(
    db_path: str, admin_id: int
) -> Optional[Dict[str, Any]]:
    """جلب التعارض المعلق التالي في طابور المراجعة الفردية."""
    await ensure_conflicts_table(db_path)
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                """
                SELECT c.*, 
                       COALESCE(s.name, c.subject_name, 'مادة غير محددة') AS subject_name, 
                       COALESCE(s.academic_year, c.academic_year, 1) AS academic_year, 
                       COALESCE(s.course, c.course, 1) AS course, 
                       COALESCE(d.name, 'قسم غير محدد') AS department_name
                FROM import_conflicts c
                LEFT JOIN subjects s ON c.subject_id = s.id
                LEFT JOIN departments d ON s.department_id = d.id
                WHERE c.admin_id = ? AND c.status = 'pending'
                ORDER BY c.id ASC LIMIT 1;
                """,
                (admin_id,),
            ) as cur:
                row = await cur.fetchone()
                return _normalize_conflict_row(row) if row else None
        except Exception as e:
            logger.error("Error in get_next_pending_conflict: %s", e)
            return None


async def count_pending_conflicts(db_path: str, admin_id: int) -> int:
    """حساب عدد التعارضات المعلقة لمشرف محدد لتحديث أرقام لوحة التحكم."""
    await ensure_conflicts_table(db_path)
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                "SELECT COUNT(*) AS total FROM import_conflicts WHERE admin_id = ? AND status = 'pending';",
                (admin_id,),
            ) as cur:
                row = await cur.fetchone()
                return int(row["total"]) if row and row["total"] is not None else 0
        except Exception as e:
            logger.error("Error in count_pending_conflicts: %s", e)
            return 0


async def resolve_conflict(
    db_path: str, conflict_id: int, resolution_status: str
) -> bool:
    """
    تحديث حالة التعارض عند تسويته، مع تسجيل نوع الإجراء والتوقيت الزمني بدقة.
    """
    await ensure_conflicts_table(db_path)
    async with get_db(db_path) as conn:
        try:
            cur = await conn.execute(
                """
                UPDATE import_conflicts 
                SET status = ?, 
                    resolution_action = ?, 
                    resolved_at = CURRENT_TIMESTAMP 
                WHERE id = ?;
                """,
                (resolution_status, resolution_status, conflict_id),
            )
            await conn.commit()
            return cur.rowcount > 0
        except Exception as e:
            logger.error("Error in resolve_conflict: %s", e)
            return False


async def clear_admin_conflicts(db_path: str, admin_id: int) -> bool:
    """تفريغ وحذف كافة تعارضات المشرف بعد اكتمال المعالجة أو عند التراجع."""
    await ensure_conflicts_table(db_path)
    async with get_db(db_path) as conn:
        try:
            await conn.execute(
                "DELETE FROM import_conflicts WHERE admin_id = ?;",
                (admin_id,),
            )
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Error in clear_admin_conflicts: %s", e)
            return False


async def get_all_resolved_conflicts(
    db_path: str, admin_id: int
) -> List[Dict[str, Any]]:
    """جلب سجل التعارضات التي تمت تسويتها للمراجعة وإعداد التقارير."""
    await ensure_conflicts_table(db_path)
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                """
                SELECT c.*,
                       COALESCE(s.name, c.subject_name, 'مادة غير محددة') AS subject_name,
                       COALESCE(d.name, 'قسم غير محدد') AS department_name
                FROM import_conflicts c
                LEFT JOIN subjects s ON c.subject_id = s.id
                LEFT JOIN departments d ON s.department_id = d.id
                WHERE c.admin_id = ? AND c.status != 'pending'
                ORDER BY c.id ASC;
                """,
                (admin_id,),
            ) as cur:
                rows = await cur.fetchall()
                return [_normalize_conflict_row(r) for r in rows]
        except Exception as e:
            logger.error("Error in get_all_resolved_conflicts: %s", e)
            return []