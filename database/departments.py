import logging
import aiosqlite

try:
    from .connections import get_db
except ImportError:
    from database.connections import get_db

logger = logging.getLogger(__name__)

__all__ = [
    "add_department",
    "get_departments",
    "get_department_by_id",
    "rename_department",
    "delete_department",
    "update_department_visuals",
    "count_departments",
]


async def add_department(
    db_path: str,
    name: str,
    custom_symbol: str | None = None,
    custom_separator: str | None = None,
) -> int | None:
    cleaned_name = name.strip()
    if not cleaned_name:
        return None

    try:
        async with get_db(db_path) as conn:
            async with conn.execute(
                "SELECT id FROM departments WHERE name = ? COLLATE NOCASE;",
                (cleaned_name,),
            ) as cur:
                if await cur.fetchone():
                    return None

            cursor = await conn.execute(
                """
                INSERT INTO departments (name, custom_symbol, custom_separator)
                VALUES (?, ?, ?);
                """,
                (cleaned_name, custom_symbol, custom_separator),
            )
            await conn.commit()
            return cursor.lastrowid
    except Exception:
        return None


async def get_departments(db_path: str) -> list[dict]:
    async with get_db(db_path) as conn:
        async with conn.execute(
            "SELECT id, name, custom_symbol, custom_separator, created_at FROM departments ORDER BY name COLLATE NOCASE ASC;"
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(row) for row in rows]


async def get_department_by_id(db_path: str, dept_id: int) -> dict | None:
    async with get_db(db_path) as conn:
        async with conn.execute(
            "SELECT id, name, custom_symbol, custom_separator, created_at FROM departments WHERE id = ?;",
            (dept_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def count_departments(db_path: str) -> int:
    try:
        async with get_db(db_path) as conn:
            async with conn.execute("SELECT COUNT(*) AS total FROM departments;") as cur:
                row = await cur.fetchone()
                return row["total"] if row else 0
    except Exception:
        return 0


async def rename_department(db_path: str, dept_id: int, new_name: str) -> bool:
    clean_name = new_name.strip()
    if not clean_name:
        return False

    try:
        async with get_db(db_path) as conn:
            async with conn.execute(
                "SELECT id FROM departments WHERE id = ?;",
                (dept_id,),
            ) as cur:
                if not await cur.fetchone():
                    return False

            async with conn.execute(
                "SELECT id FROM departments WHERE name = ? COLLATE NOCASE AND id != ?;",
                (clean_name, dept_id),
            ) as cur:
                if await cur.fetchone():
                    return False

            cursor = await conn.execute(
                "UPDATE departments SET name = ? WHERE id = ?;",
                (clean_name, dept_id),
            )
            await conn.commit()
            return cursor.rowcount > 0
    except Exception:
        return False


async def update_department_visuals(
    db_path: str,
    dept_id: int,
    custom_symbol: str | None = None,
    custom_separator: str | None = None,
) -> bool:
    fields, values = [], []
    if custom_symbol is not None:
        fields.append("custom_symbol = ?")
        values.append(custom_symbol.strip() if custom_symbol else None)
    if custom_separator is not None:
        fields.append("custom_separator = ?")
        values.append(custom_separator.strip() if custom_separator else None)

    if not fields:
        return False

    values.append(dept_id)
    try:
        async with get_db(db_path) as conn:
            cur = await conn.execute(
                f"UPDATE departments SET {', '.join(fields)} WHERE id = ?;",
                tuple(values),
            )
            await conn.commit()
            return cur.rowcount > 0
    except Exception:
        return False


async def delete_department(db_path: str, dept_id: int) -> bool:
    try:
        async with get_db(db_path) as conn:
            async with conn.execute(
                "SELECT id FROM subjects WHERE department_id = ?;",
                (dept_id,),
            ) as cur:
                subj_rows = await cur.fetchall()
                subj_ids = [r["id"] for r in subj_rows]

            lect_ids = []
            if subj_ids:
                placeholders = ",".join("?" * len(subj_ids))
                async with conn.execute(
                    f"SELECT id FROM lectures WHERE subject_id IN ({placeholders});",
                    tuple(subj_ids),
                ) as cur:
                    lect_rows = await cur.fetchall()
                    lect_ids = [r["id"] for r in lect_rows]

            if lect_ids:
                l_placeholders = ",".join("?" * len(lect_ids))
                await conn.execute(
                    f"DELETE FROM message_registry WHERE entity_type = 'lecture' AND entity_id IN ({l_placeholders});",
                    tuple(lect_ids),
                )

            if subj_ids:
                s_placeholders = ",".join("?" * len(subj_ids))
                await conn.execute(
                    f"DELETE FROM message_registry WHERE entity_type = 'subject' AND entity_id IN ({s_placeholders});",
                    tuple(subj_ids),
                )
                await conn.execute(
                    f"DELETE FROM pinned_messages WHERE target_type = 'subject' AND target_id IN ({s_placeholders});",
                    tuple(subj_ids),
                )
                await conn.execute(
                    f"DELETE FROM import_conflicts WHERE subject_id IN ({s_placeholders});",
                    tuple(subj_ids),
                )
                await conn.execute(
                    f"DELETE FROM lectures WHERE subject_id IN ({s_placeholders});",
                    tuple(subj_ids),
                )
                await conn.execute(
                    f"DELETE FROM subjects WHERE id IN ({s_placeholders});",
                    tuple(subj_ids),
                )

            await conn.execute(
                "DELETE FROM message_registry WHERE entity_type = 'department' AND entity_id = ?;",
                (dept_id,),
            )
            await conn.execute(
                "DELETE FROM pinned_messages WHERE target_type = 'department' AND target_id = ?;",
                (dept_id,),
            )
            await conn.execute(
                "DELETE FROM format_templates WHERE target_type IN ('department', 'caption_department') AND target_id = ?;",
                (dept_id,),
            )
            await conn.execute(
                "DELETE FROM index_messages WHERE index_tag LIKE ?;",
                (f"stage_{dept_id}_%",),
            )
            await conn.execute(
                "DELETE FROM index_messages WHERE index_tag = ?;",
                (f"dept_{dept_id}",),
            )

            cursor = await conn.execute(
                "DELETE FROM departments WHERE id = ?;",
                (dept_id,),
            )
            await conn.commit()
            return cursor.rowcount > 0
    except Exception:
        return False