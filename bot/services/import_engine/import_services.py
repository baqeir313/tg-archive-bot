import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from aiogram import Bot

from config import config

try:
    from database.connections import get_db
except ImportError:
    try:
        from database.db import get_db
    except ImportError:
        from database import get_db

try:
    from bot.services import index_manager, main_index_manager, message_manager
except ImportError:
    index_manager = None
    main_index_manager = None
    message_manager = None

try:
    from bot.services.tracking_services import log_admin_action
except ImportError:
    try:
        from database.audit_log import log_admin_action
    except ImportError:
        async def log_admin_action(*args, **kwargs):
            pass

try:
    from database.message_registry import register_message
except ImportError:
    register_message = None

logger = logging.getLogger(__name__)


@dataclass
class ImportCandidate:
    subject_name: str
    content_kind: str
    item_number: int
    url: str
    title: str = ""
    file_id: Optional[str] = None
    file_unique_id: Optional[str] = None
    channel_id: Optional[str] = None
    message_id: Optional[int] = None


@dataclass
class ImportStagingResult:
    success: bool
    job_id: str
    total_candidates: int = 0
    clean_imported: int = 0
    conflicts_staged: int = 0
    subjects_count: int = 0
    error_message: Optional[str] = None


# ==========================================
# دالات مساعدة لقاعدة البيانات (Dynamic Schema & Upsert)
# ==========================================

async def get_lectures_columns(conn: Any) -> Set[str]:
    async with conn.execute("PRAGMA table_info(lectures);") as cur:
        rows = await cur.fetchall()
        return {r[1] if isinstance(r, tuple) else r["name"] for r in rows}


async def ensure_import_tables() -> None:
    """إنشاء وتحديث جدول التعارضات والتأكد من توافق الأعمدة والفهارس."""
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

        async with conn.execute("PRAGMA table_info(import_conflicts);") as cur:
            rows = await cur.fetchall()
            existing_cols = {r[1] if isinstance(r, tuple) else r["name"] for r in rows}

        optional_cols = {
            "lecture_number": "INTEGER DEFAULT 1",
            "old_post_url": "TEXT DEFAULT ''",
            "new_post_url": "TEXT DEFAULT ''",
            "title": "TEXT DEFAULT ''",
        }
        for col, col_type in optional_cols.items():
            if col not in existing_cols:
                try:
                    await conn.execute(f"ALTER TABLE import_conflicts ADD COLUMN {col} {col_type};")
                except Exception:
                    pass

        await conn.execute("CREATE INDEX IF NOT EXISTS idx_conflicts_job ON import_conflicts(job_id, status);")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_conflicts_admin ON import_conflicts(admin_id, status);")
        await conn.commit()


async def _get_next_number(conn: Any, subject_id: int, content_kind: str, col_num: str, col_kind: str) -> int:
    async with conn.execute(
        f"SELECT MAX({col_num}) as max_num FROM lectures WHERE subject_id = ? AND {col_kind} = ?;",
        (subject_id, content_kind),
    ) as cur:
        row = await cur.fetchone()
        if row and row["max_num"] is not None:
            return int(row["max_num"]) + 1
    return 1


async def _get_or_create_subject(conn: Any, dept_id: int, stage: int, course: int, subject_name: str) -> int:
    clean_name = subject_name.strip()
    async with conn.execute("PRAGMA table_info(subjects);") as cur:
        s_cols = {r[1] if isinstance(r, tuple) else r["name"] for r in await cur.fetchall()}

    year_col = "academic_year" if "academic_year" in s_cols else "stage"

    async with conn.execute(
        f"""
        SELECT id FROM subjects
        WHERE department_id = ? AND {year_col} = ? AND course = ? AND name = ? COLLATE NOCASE
        LIMIT 1;
        """,
        (dept_id, stage, course, clean_name),
    ) as cur:
        row = await cur.fetchone()
        if row:
            return int(row["id"])

    cur_ins = await conn.execute(
        f"""
        INSERT INTO subjects (department_id, {year_col}, course, name)
        VALUES (?, ?, ?, ?);
        """,
        (dept_id, stage, course, clean_name),
    )
    return int(cur_ins.lastrowid)


# ==========================================
# التنفيذ والحقن المباشر (Direct Staging & Execution)
# ==========================================

async def stage_and_execute_import(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    dept_id: int,
    stage: int,
    course: int,
    candidates: List[ImportCandidate],
    auto_resolve_conflicts: Optional[str] = "replace",
) -> ImportStagingResult:
    """
    تنفيذ واستيراد المحاضرات:
    - اعتماد التحديث المباشر الصامت (replace/overwrite) تلقائياً لمنع إثارة التعارضات.
    - الحفاظ على التسلسل الحرفي والروابط المستوردة كما هي.
    - مزامنة وتحديث فهارس المواد المشمولة بالقنوات تلقائياً.
    """
    if not candidates:
        return ImportStagingResult(success=False, job_id="", error_message="لا توجد عناصر مرشحة للاستيراد.")

    await ensure_import_tables()
    job_id = str(uuid.uuid4())[:8]

    clean_imported = 0
    conflicts_staged = 0
    affected_subjects: Set[int] = set()

    async with get_db(config.database_path) as conn:
        cols = await get_lectures_columns(conn)
        col_kind = "content_kind" if "content_kind" in cols else ("content_type" if "content_type" in cols else "type")
        col_num = "item_number" if "item_number" in cols else ("lecture_number" if "lecture_number" in cols else "number")
        col_url = "post_url" if "post_url" in cols else ("message_url" if "message_url" in cols else "url")

        for c in candidates:
            subject_id = await _get_or_create_subject(conn, dept_id, stage, course, c.subject_name)
            affected_subjects.add(subject_id)

            # البحث عن عنصر موجود مسبقاً بنفس الرقم والتصنيف
            async with conn.execute(
                f"""
                SELECT id, {col_num} AS item_number, {col_url} AS post_url, title
                FROM lectures
                WHERE subject_id = ? AND {col_kind} = ? AND {col_num} = ?
                LIMIT 1;
                """,
                (subject_id, c.content_kind, c.item_number),
            ) as cur:
                existing = await cur.fetchone()

            # فحص إضافي عبر المعرف الفريد للملف إذا كان مرفقاً
            if not existing and "file_unique_id" in cols and c.file_unique_id:
                async with conn.execute(
                    f"""
                    SELECT id, {col_num} AS item_number, {col_url} AS post_url, title
                    FROM lectures
                    WHERE subject_id = ? AND file_unique_id = ?
                    LIMIT 1;
                    """,
                    (subject_id, c.file_unique_id),
                ) as cur_file:
                    existing = await cur_file.fetchone()

            existing_url = (existing["post_url"] or "").strip() if existing else ""
            candidate_url = (c.url or "").strip()

            # الحالة 1: العنصر موجود مسبقاً
            if existing:
                # التحديث المباشر الصامت إذا كان نفس الرابط أو كانت استراتيجية الفض هي الاستبدال
                if auto_resolve_conflicts in ("replace", "overwrite", None) or (existing_url and existing_url == candidate_url):
                    set_clauses = [f"{col_url} = ?", "title = CASE WHEN ? != '' THEN ? ELSE title END"]
                    params = [candidate_url, c.title, c.title]

                    if "file_id" in cols and c.file_id:
                        set_clauses.append("file_id = ?")
                        params.append(c.file_id)

                    if "file_unique_id" in cols and c.file_unique_id:
                        set_clauses.append("file_unique_id = ?")
                        params.append(c.file_unique_id)

                    if "channel_id" in cols and c.channel_id:
                        set_clauses.append("channel_id = ?")
                        params.append(c.channel_id)

                    if "message_id" in cols and (c.message_id or 0) > 0:
                        set_clauses.append("message_id = ?")
                        params.append(c.message_id)

                    if "updated_at" in cols:
                        set_clauses.append("updated_at = CURRENT_TIMESTAMP")

                    params.append(existing["id"])
                    await conn.execute(f"UPDATE lectures SET {', '.join(set_clauses)} WHERE id = ?;", tuple(params))
                    clean_imported += 1

                elif auto_resolve_conflicts == "skip":
                    continue

                elif auto_resolve_conflicts == "both":
                    new_num = await _get_next_number(conn, subject_id, c.content_kind, col_num, col_kind)
                    insert_cols = ["subject_id", col_kind, col_num, col_url, "title"]
                    insert_vals = [subject_id, c.content_kind, new_num, candidate_url, c.title]

                    if "file_id" in cols:
                        insert_cols.append("file_id")
                        insert_vals.append(c.file_id or "")
                    if "file_unique_id" in cols:
                        insert_cols.append("file_unique_id")
                        insert_vals.append(c.file_unique_id or "")
                    if "channel_id" in cols:
                        insert_cols.append("channel_id")
                        insert_vals.append(c.channel_id or "")
                    if "message_id" in cols:
                        insert_cols.append("message_id")
                        insert_vals.append(c.message_id or 0)

                    placeholders = ", ".join(["?"] * len(insert_vals))
                    await conn.execute(f"INSERT INTO lectures ({', '.join(insert_cols)}) VALUES ({placeholders});", tuple(insert_vals))
                    clean_imported += 1

                else:
                    # عزل العنصر كتعارض فقط إذا طُلب وضع التعارضات صراحةً
                    proposed_num = await _get_next_number(conn, subject_id, c.content_kind, col_num, col_kind)
                    await conn.execute(
                        """
                        INSERT INTO import_conflicts (
                            job_id, admin_id, department_id, academic_year, course,
                            subject_name, subject_id, content_kind, item_number, proposed_number,
                            candidate_url, candidate_title, candidate_file_id, candidate_file_unique_id,
                            candidate_channel_id, candidate_message_id, existing_lecture_id,
                            existing_url, existing_title, existing_message_id, status
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending');
                        """,
                        (
                            job_id,
                            admin_id,
                            dept_id,
                            stage,
                            course,
                            c.subject_name,
                            subject_id,
                            c.content_kind,
                            c.item_number,
                            proposed_num,
                            candidate_url,
                            c.title,
                            c.file_id or "",
                            c.file_unique_id or "",
                            c.channel_id or "",
                            c.message_id or 0,
                            existing["id"],
                            existing_url,
                            existing["title"] or "",
                            0,
                        ),
                    )
                    conflicts_staged += 1

            # الحالة 2: عنصر جديد تماماً
            else:
                insert_cols = ["subject_id", col_kind, col_num, col_url, "title"]
                insert_vals = [subject_id, c.content_kind, c.item_number, candidate_url, c.title]

                if "file_id" in cols:
                    insert_cols.append("file_id")
                    insert_vals.append(c.file_id or "")

                if "file_unique_id" in cols:
                    insert_cols.append("file_unique_id")
                    insert_vals.append(c.file_unique_id or "")

                if "channel_id" in cols:
                    insert_cols.append("channel_id")
                    insert_vals.append(c.channel_id or "")

                if "message_id" in cols:
                    insert_cols.append("message_id")
                    insert_vals.append(c.message_id or 0)

                placeholders = ", ".join(["?"] * len(insert_vals))
                cur_ins = await conn.execute(
                    f"INSERT INTO lectures ({', '.join(insert_cols)}) VALUES ({placeholders});",
                    tuple(insert_vals),
                )
                new_lec_id = cur_ins.lastrowid
                clean_imported += 1

                if register_message and c.channel_id and (c.message_id or 0) > 0 and new_lec_id:
                    try:
                        await register_message(
                            channel_id=c.channel_id,
                            message_id=c.message_id,
                            message_type="lecture",
                            entity_type="lecture",
                            entity_id=new_lec_id,
                            post_url=candidate_url,
                        )
                    except Exception:
                        pass

        await conn.commit()

    # تحديث ومزامنة الفهارس الأكاديمية للمواد والقسم
    if index_manager:
        for sid in affected_subjects:
            try:
                if hasattr(index_manager, "update_subject_index"):
                    await index_manager.update_subject_index(bot, sid)
            except Exception as e:
                logger.warning("Failed to update index for subject %s: %s", sid, e)

        if dept_id and hasattr(index_manager, "update_department_combined_index"):
            try:
                await index_manager.update_department_combined_index(bot, dept_id)
            except Exception as e:
                logger.warning("Failed to update combined index for dept %s: %s", dept_id, e)

    if main_index_manager and hasattr(main_index_manager, "sync_main_index"):
        try:
            await main_index_manager.sync_main_index(bot, force_recreate=False)
        except Exception:
            pass

    return ImportStagingResult(
        success=True,
        job_id=job_id,
        total_candidates=len(candidates),
        clean_imported=clean_imported,
        conflicts_staged=conflicts_staged,
        subjects_count=len(affected_subjects),
    )