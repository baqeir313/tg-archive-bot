import logging
import aiosqlite

try:
    from .connections import get_db
except ImportError:
    from database.connections import get_db

logger = logging.getLogger(__name__)

__all__ = [
    "add_subject",
    "get_subjects_by_hierarchy",
    "get_all_subjects_for_department",
    "get_subjects_by_department",
    "get_subject_by_id",
    "rename_subject",
    "update_subject_name",
    "update_subject_index_message_id",
    "update_subject_visuals",
    "delete_subject",
]


async def add_subject(
    db_path: str,
    department_id: int,
    academic_year: int,
    course: int,
    name: str,
    custom_symbol: str | None = None,
    custom_separator: str | None = None,
    link_style: str | None = None,
    header_text: str | None = None,
) -> int | None:
    cleaned_name = name.strip()
    if not cleaned_name:
        return None

    try:
        async with get_db(db_path) as conn:
            async with conn.execute(
                """
                SELECT id FROM subjects 
                WHERE department_id = ? AND academic_year = ? AND course = ? AND name = ? COLLATE NOCASE;
                """,
                (department_id, academic_year, course, cleaned_name),
            ) as cur:
                if await cur.fetchone():
                    return None

            cursor = await conn.execute(
                """
                INSERT INTO subjects (
                    department_id, academic_year, course, name,
                    custom_symbol, custom_separator, link_style, header_text
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    department_id,
                    academic_year,
                    course,
                    cleaned_name,
                    custom_symbol,
                    custom_separator,
                    link_style,
                    header_text,
                ),
            )
            await conn.commit()
            return cursor.lastrowid
    except Exception:
        return None


async def get_subjects_by_hierarchy(
    db_path: str, department_id: int, academic_year: int, course: int
) -> list[dict]:
    async with get_db(db_path) as conn:
        async with conn.execute(
            """
            SELECT id, department_id, academic_year, course, name, index_message_id,
                   custom_symbol, custom_separator, link_style, header_text, created_at
            FROM subjects
            WHERE department_id = ? AND academic_year = ? AND course = ?
            ORDER BY name COLLATE NOCASE ASC;
            """,
            (department_id, academic_year, course),
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(row) for row in rows]


async def get_all_subjects_for_department(
    db_path: str, department_id: int
) -> list[dict]:
    async with get_db(db_path) as conn:
        async with conn.execute(
            """
            SELECT id, department_id, academic_year, course, name, index_message_id,
                   custom_symbol, custom_separator, link_style, header_text, created_at
            FROM subjects
            WHERE department_id = ?
            ORDER BY academic_year ASC, course ASC, name COLLATE NOCASE ASC;
            """,
            (department_id,),
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(row) for row in rows]


async def get_subjects_by_department(db_path: str, department_id: int) -> list[dict]:
    return await get_all_subjects_for_department(db_path, department_id)


async def get_subject_by_id(db_path: str, subject_id: int) -> dict | None:
    async with get_db(db_path) as conn:
        async with conn.execute(
            """
            SELECT s.id, s.department_id, s.academic_year, s.course, s.name,
                   s.index_message_id, s.custom_symbol, s.custom_separator,
                   s.link_style, s.header_text, s.created_at, d.name AS department_name
            FROM subjects s
            JOIN departments d ON s.department_id = d.id
            WHERE s.id = ?;
            """,
            (subject_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def rename_subject(db_path: str, subject_id: int, new_name: str) -> bool:
    clean_name = new_name.strip()
    if not clean_name:
        return False

    try:
        async with get_db(db_path) as conn:
            async with conn.execute(
                "SELECT department_id, academic_year, course FROM subjects WHERE id = ?;",
                (subject_id,),
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return False
                dept_id = row["department_id"]
                acad_year = row["academic_year"]
                course = row["course"]

            async with conn.execute(
                """
                SELECT id FROM subjects 
                WHERE department_id = ? AND academic_year = ? AND course = ? 
                  AND name = ? COLLATE NOCASE AND id != ?;
                """,
                (dept_id, acad_year, course, clean_name, subject_id),
            ) as cur:
                if await cur.fetchone():
                    return False

            cursor = await conn.execute(
                "UPDATE subjects SET name = ? WHERE id = ?;",
                (clean_name, subject_id),
            )
            await conn.commit()
            return cursor.rowcount > 0
    except Exception:
        return False


update_subject_name = rename_subject


async def update_subject_index_message_id(
    db_path: str, subject_id: int, message_id: int | None
) -> None:
    async with get_db(db_path) as conn:
        await conn.execute(
            "UPDATE subjects SET index_message_id = ? WHERE id = ?;",
            (message_id, subject_id),
        )
        await conn.commit()


async def update_subject_visuals(
    db_path: str,
    subject_id: int,
    custom_symbol: str | None = None,
    custom_separator: str | None = None,
    link_style: str | None = None,
    header_text: str | None = None,
) -> bool:
    fields, values = [], []
    if custom_symbol is not None:
        fields.append("custom_symbol = ?")
        values.append(custom_symbol.strip() if custom_symbol else None)
    if custom_separator is not None:
        fields.append("custom_separator = ?")
        values.append(custom_separator.strip() if custom_separator else None)
    if link_style is not None:
        fields.append("link_style = ?")
        values.append(link_style.strip() if link_style else None)
    if header_text is not None:
        fields.append("header_text = ?")
        values.append(header_text.strip() if header_text else None)

    if not fields:
        return False

    values.append(subject_id)
    try:
        async with get_db(db_path) as conn:
            cur = await conn.execute(
                f"UPDATE subjects SET {', '.join(fields)} WHERE id = ?;",
                tuple(values),
            )
            await conn.commit()
            return cur.rowcount > 0
    except Exception:
        return False


async def delete_subject(db_path: str, subject_id: int) -> dict | None:
    try:
        async with get_db(db_path) as conn:
            async with conn.execute(
                """
                SELECT id, department_id, academic_year, course, name, index_message_id 
                FROM subjects 
                WHERE id = ?;
                """,
                (subject_id,),
            ) as cursor:
                row = await cursor.fetchone()
                if not row:
                    return None
                subj_dict = dict(row)

            async with conn.execute(
                "SELECT id FROM lectures WHERE subject_id = ?;",
                (subject_id,),
            ) as cur:
                lect_rows = await cur.fetchall()
                lect_ids = [r["id"] for r in lect_rows]

            if lect_ids:
                l_placeholders = ",".join("?" * len(lect_ids))
                await conn.execute(
                    f"DELETE FROM message_registry WHERE entity_type = 'lecture' AND entity_id IN ({l_placeholders});",
                    tuple(lect_ids),
                )

            await conn.execute(
                "DELETE FROM message_registry WHERE entity_type = 'subject' AND entity_id = ?;",
                (subject_id,),
            )
            await conn.execute(
                "DELETE FROM pinned_messages WHERE target_type = 'subject' AND target_id = ?;",
                (subject_id,),
            )
            await conn.execute(
                "DELETE FROM import_conflicts WHERE subject_id = ?;",
                (subject_id,),
            )
            await conn.execute(
                "DELETE FROM format_templates WHERE target_type IN ('subject', 'caption_subject') AND target_id = ?;",
                (subject_id,),
            )
            await conn.execute("DELETE FROM lectures WHERE subject_id = ?;", (subject_id,))
            await conn.execute("DELETE FROM subjects WHERE id = ?;", (subject_id,))
            await conn.commit()
            return subj_dict
    except Exception:
        return None