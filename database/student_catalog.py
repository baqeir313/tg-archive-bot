"""Read-only queries for student browsing, including older archive schemas."""

from database import db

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
