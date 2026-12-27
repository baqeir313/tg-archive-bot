"""Read-only queries for student browsing, including older archive schemas."""

from database import db, exam_hub as hub_db

PAGE_SIZE = 12


def page_bounds(total: int, page: int) -> tuple[int, int]:
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    return max(1, min(page, pages)), pages


async def get_subjects_page(
    db_path: str, dept_id: int, stage: int, course: int, page: int = 1,
) -> tuple[list[dict], int, int]:
    args = (dept_id, stage, course)
    where = "department_id = ? AND academic_year = ? AND course = ?"
    async with db.get_db(db_path) as conn:
        async with conn.execute(f"SELECT COUNT(*) AS total FROM subjects WHERE {where}", args) as cur:
            total = (await cur.fetchone())["total"]
        page, pages = page_bounds(total, page)
        async with conn.execute(
            f"SELECT * FROM subjects WHERE {where} ORDER BY name COLLATE NOCASE, id LIMIT ? OFFSET ?",
            (*args, PAGE_SIZE, (page - 1) * PAGE_SIZE),
        ) as cur:
            return [dict(row) for row in await cur.fetchall()], page, pages


async def get_subject(db_path: str, subject_id: int) -> dict | None:
    async with db.get_db(db_path) as conn:
        async with conn.execute("""
            SELECT s.*, d.name AS department_name
            FROM subjects s JOIN departments d ON d.id = s.department_id
            WHERE s.id = ?
        """, (subject_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_lectures_page(
    db_path: str, subject_id: int, page: int = 1,
) -> tuple[list[dict], int, int]:
    async with db.get_db(db_path) as conn:
        # Older databases acquire part_number only after their first admin import.
        # Reading the catalogue must never trigger that migration or rewrite it.
        async with conn.execute("PRAGMA table_info(lectures)") as cur:
            columns = {row["name"] for row in await cur.fetchall()}
        part_sort = "COALESCE(part_number, 0)," if "part_number" in columns else ""
        async with conn.execute("SELECT COUNT(*) AS total FROM lectures WHERE subject_id = ?", (subject_id,)) as cur:
            total = (await cur.fetchone())["total"]
        page, pages = page_bounds(total, page)
        async with conn.execute(f"""
            SELECT * FROM lectures WHERE subject_id = ?
            ORDER BY CASE content_kind
                WHEN 'guide' THEN 0 WHEN 'lecture' THEN 1 WHEN 'summary' THEN 2
                WHEN 'lab' THEN 3 WHEN 'lab_summary' THEN 4 ELSE 5 END,
                (COALESCE(item_number, 0) = 0), item_number, {part_sort} id
            LIMIT ? OFFSET ?
        """, (subject_id, PAGE_SIZE, (page - 1) * PAGE_SIZE)) as cur:
            return [dict(row) for row in await cur.fetchall()], page, pages


async def get_lecture(db_path: str, lecture_id: int) -> dict | None:
    async with db.get_db(db_path) as conn:
        async with conn.execute("""
            SELECT l.*, s.name AS subject_name, s.department_id, s.academic_year, s.course
            FROM lectures l JOIN subjects s ON s.id = l.subject_id
            JOIN departments d ON d.id = s.department_id WHERE l.id = ?
        """, (lecture_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_subject_index_record(db_path: str, subject_id: int) -> dict | None:
    async with db.get_db(db_path) as conn:
        async with conn.execute(
            "SELECT channel_id, message_id FROM index_messages WHERE index_tag = ?",
            (f"subject_{subject_id}_page_1",),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


# ------------------------------------------------------------------
# Zero-Empty-State Exam Summaries Queries (Read-Only Safe)
# ------------------------------------------------------------------
async def _has_exam_hub_tables(db_path: str) -> bool:
    """Strictly read-only check so minimal legacy schemas are never migrated."""
    async with db.get_db(db_path) as conn:
        async with conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('exam_bundles', 'exam_summaries')"
        ) as cur:
            names = {row["name"] for row in await cur.fetchall()}
            return {"exam_bundles", "exam_summaries"}.issubset(names)


async def _has_table(db_path: str, table_name: str) -> bool:
    async with db.get_db(db_path) as conn:
        async with conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        ) as cur:
            return (await cur.fetchone()) is not None


async def get_student_college_scope(db_path: str, dept_id: int) -> str | None:
    if int(dept_id or 0) <= 0:
        return None
    async with db.get_db(db_path) as conn:
        async with conn.execute("SELECT name FROM departments WHERE id = ?", (int(dept_id),)) as cur:
            row = await cur.fetchone()
            if not row:
                return None
            return hub_db.get_college_for_department(str(row["name"]))


async def has_published_exam_summaries(
    db_path: str, dept_id: int, stage: int, course: int | None = None,
) -> bool:
    if not await _has_exam_hub_tables(db_path):
        return False
    college_scope = await get_student_college_scope(db_path, dept_id)
    if not college_scope or int(stage or 0) <= 0:
        return False
    rows = await hub_db.list_published_summaries(
        db_path,
        college_scope=college_scope,
        department_id=int(dept_id),
        academic_year=int(stage),
        course=course,
    )
    return bool(rows)


async def get_exam_colleges(db_path: str) -> list[dict]:
    if not await _has_exam_hub_tables(db_path):
        return []
    return await hub_db.get_colleges_with_published_summaries(db_path)


async def get_exam_departments(db_path: str, college_scope: str) -> list[dict]:
    if not await _has_exam_hub_tables(db_path):
        return []
    return await hub_db.get_departments_with_published_summaries(db_path, college_scope)


async def get_exam_years(
    db_path: str, college_scope: str, dept_id: int | None = None,
) -> list[int]:
    if not await _has_exam_hub_tables(db_path):
        return []
    return await hub_db.get_years_with_published_summaries(
        db_path, college_scope, department_id=dept_id or None,
    )


async def get_exam_types(
    db_path: str,
    college_scope: str,
    stage: int,
    dept_id: int | None = None,
    course: int | None = None,
) -> list[str]:
    if not await _has_exam_hub_tables(db_path):
        return []
    return await hub_db.get_exam_types_with_published_summaries(
        db_path, college_scope, int(stage), department_id=dept_id or None, course=course,
    )


async def get_published_exam_summaries(
    db_path: str,
    college_scope: str | None = None,
    dept_id: int | None = None,
    stage: int | None = None,
    course: int | None = None,
    exam_type: str | None = None,
    subject_id: int | None = None,
) -> list[dict]:
    if not await _has_exam_hub_tables(db_path):
        return []
    return await hub_db.list_published_summaries(
        db_path,
        college_scope=college_scope,
        department_id=dept_id or None,
        academic_year=stage or None,
        course=course or None,
        exam_type=exam_type,
        subject_id=subject_id or None,
    )


async def get_published_exam_summaries_page(
    db_path: str,
    college_scope: str,
    stage: int,
    exam_type: str,
    dept_id: int | None = None,
    course: int | None = None,
    page: int = 1,
) -> tuple[list[dict], int, int]:
    rows = await get_published_exam_summaries(
        db_path,
        college_scope=college_scope,
        dept_id=dept_id or None,
        stage=int(stage),
        course=course or None,
        exam_type=exam_type,
    )
    page, pages = page_bounds(len(rows), page)
    start = (page - 1) * PAGE_SIZE
    return rows[start:start + PAGE_SIZE], page, pages


async def get_exam_summary_by_id(db_path: str, summary_id: int) -> dict | None:
    if not await _has_exam_hub_tables(db_path):
        return None
    if int(summary_id or 0) <= 0:
        return None
    rows = await hub_db.list_published_summaries(db_path)
    sid = int(summary_id)
    for row in rows:
        if int(row.get("id") or 0) == sid:
            return row
    return None


async def get_exam_summary_files(db_path: str, summary_id: int) -> list[dict]:
    if not await _has_exam_hub_tables(db_path):
        return []
    if not await _has_table(db_path, "exam_summary_files"):
        return []
    return await hub_db.get_summary_files(db_path, int(summary_id))
