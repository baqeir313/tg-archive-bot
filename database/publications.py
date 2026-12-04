from typing import Any
from datetime import datetime

try:
    from database.connections import get_db
except ImportError:
    from database.db import get_db

__all__ = [
    "ensure_publications_tables",
    "get_next_item_number",
    "check_duplicate_item",
    "record_publication",
    "replace_lecture_file",
    "get_lecture_by_id",
    "get_lectures_by_subject",
    "update_lecture_details",
    "delete_lecture_record",
    "get_recent_publications",
    "get_subject_lectures_summary",
]


async def ensure_publications_tables(db_path: str) -> None:
    async with get_db(db_path) as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lectures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subject_id INTEGER NOT NULL,
                content_kind TEXT NOT NULL DEFAULT 'lecture',
                item_number INTEGER NOT NULL DEFAULT 1,
                title TEXT DEFAULT '',
                file_id TEXT NOT NULL,
                file_unique_id TEXT DEFAULT '',
                file_name TEXT DEFAULT '',
                file_size INTEGER DEFAULT 0,
                mime_type TEXT DEFAULT '',
                channel_id TEXT DEFAULT '',
                message_id INTEGER DEFAULT 0,
                post_url TEXT DEFAULT '',
                custom_symbol TEXT DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE CASCADE
            );
            """
        )
        await conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_lectures_subj_kind_num 
            ON lectures (subject_id, content_kind, item_number);
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS publications_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lecture_id INTEGER,
                admin_id INTEGER NOT NULL,
                admin_name TEXT DEFAULT '',
                action_type TEXT NOT NULL,
                channel_id TEXT DEFAULT '',
                message_id INTEGER DEFAULT 0,
                published_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        await conn.commit()


async def get_next_item_number(db_path: str, subject_id: int, content_kind: str = "lecture") -> int:
    await ensure_publications_tables(db_path)
    async with get_db(db_path) as conn:
        async with conn.execute(
            """
            SELECT MAX(item_number) AS max_num 
            FROM lectures 
            WHERE subject_id = ? AND content_kind = ?;
            """,
            (subject_id, content_kind),
        ) as cur:
            row = await cur.fetchone()
            if row and row["max_num"] is not None:
                return int(row["max_num"]) + 1
            return 1


async def check_duplicate_item(
    db_path: str,
    subject_id: int,
    content_kind: str,
    item_number: int,
) -> dict[str, Any] | None:
    await ensure_publications_tables(db_path)
    async with get_db(db_path) as conn:
        async with conn.execute(
            """
            SELECT * FROM lectures 
            WHERE subject_id = ? AND content_kind = ? AND item_number = ?;
            """,
            (subject_id, content_kind, item_number),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def record_publication(
    db_path: str,
    subject_id: int,
    content_kind: str,
    item_number: int,
    file_id: str,
    file_unique_id: str = "",
    file_name: str = "",
    file_size: int = 0,
    mime_type: str = "",
    title: str = "",
    channel_id: str = "",
    message_id: int = 0,
    post_url: str = "",
    custom_symbol: str = "",
    admin_id: int = 0,
    admin_name: str = "",
) -> int:
    await ensure_publications_tables(db_path)
    async with get_db(db_path) as conn:
        async with conn.execute(
            """
            INSERT INTO lectures (
                subject_id, content_kind, item_number, title, file_id,
                file_unique_id, file_name, file_size, mime_type,
                channel_id, message_id, post_url, custom_symbol
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                subject_id,
                content_kind,
                item_number,
                title,
                file_id,
                file_unique_id,
                file_name,
                file_size,
                mime_type,
                str(channel_id),
                message_id,
                post_url,
                custom_symbol,
            ),
        ) as cur:
            lecture_id = cur.lastrowid or 0

        if lecture_id and admin_id:
            await conn.execute(
                """
                INSERT INTO publications_history (
                    lecture_id, admin_id, admin_name, action_type, channel_id, message_id
                ) VALUES (?, ?, ?, 'publish', ?, ?);
                """,
                (lecture_id, admin_id, admin_name, str(channel_id), message_id),
            )

        await conn.commit()
        return lecture_id


async def replace_lecture_file(
    db_path: str,
    lecture_id: int,
    file_id: str,
    file_unique_id: str = "",
    file_name: str = "",
    file_size: int = 0,
    mime_type: str = "",
    post_url: str = "",
    message_id: int = 0,
    admin_id: int = 0,
    admin_name: str = "",
) -> bool:
    await ensure_publications_tables(db_path)
    async with get_db(db_path) as conn:
        updates = [
            "file_id = ?",
            "updated_at = CURRENT_TIMESTAMP",
        ]
        params: list[Any] = [file_id]

        if file_unique_id:
            updates.append("file_unique_id = ?")
            params.append(file_unique_id)
        if file_name:
            updates.append("file_name = ?")
            params.append(file_name)
        if file_size > 0:
            updates.append("file_size = ?")
            params.append(file_size)
        if mime_type:
            updates.append("mime_type = ?")
            params.append(mime_type)
        if post_url:
            updates.append("post_url = ?")
            params.append(post_url)
        if message_id > 0:
            updates.append("message_id = ?")
            params.append(message_id)

        params.append(lecture_id)
        query = f"UPDATE lectures SET {', '.join(updates)} WHERE id = ?;"

        async with conn.execute(query, params) as cur:
            success = cur.rowcount > 0

        if success and admin_id:
            await conn.execute(
                """
                INSERT INTO publications_history (
                    lecture_id, admin_id, admin_name, action_type, message_id
                ) VALUES (?, ?, ?, 'replace', ?);
                """,
                (lecture_id, admin_id, admin_name, message_id),
            )

        await conn.commit()
        return success


async def get_lecture_by_id(db_path: str, lecture_id: int) -> dict[str, Any] | None:
    await ensure_publications_tables(db_path)
    async with get_db(db_path) as conn:
        async with conn.execute(
            """
            SELECT l.*, s.name AS subject_name, s.department_id, d.name AS dept_name
            FROM lectures l
            JOIN subjects s ON l.subject_id = s.id
            LEFT JOIN departments d ON s.department_id = d.id
            WHERE l.id = ?;
            """,
            (lecture_id,),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_lectures_by_subject(
    db_path: str,
    subject_id: int,
    content_kind: str | None = None,
) -> list[dict[str, Any]]:
    await ensure_publications_tables(db_path)
    async with get_db(db_path) as conn:
        if content_kind:
            async with conn.execute(
                """
                SELECT * FROM lectures 
                WHERE subject_id = ? AND content_kind = ? 
                ORDER BY item_number ASC;
                """,
                (subject_id, content_kind),
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]
        async with conn.execute(
            """
            SELECT * FROM lectures 
            WHERE subject_id = ? 
            ORDER BY content_kind ASC, item_number ASC;
            """,
            (subject_id,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def update_lecture_details(db_path: str, lecture_id: int, **kwargs: Any) -> bool:
    await ensure_publications_tables(db_path)
    allowed_keys = {
        "item_number",
        "title",
        "custom_symbol",
        "post_url",
        "message_id",
        "channel_id",
        "content_kind",
    }
    filtered = {k: v for k, v in kwargs.items() if k in allowed_keys}
    if not filtered:
        return False

    set_clauses = [f"{k} = ?" for k in filtered.keys()]
    set_clauses.append("updated_at = CURRENT_TIMESTAMP")
    values = list(filtered.values())
    values.append(lecture_id)

    query = f"UPDATE lectures SET {', '.join(set_clauses)} WHERE id = ?;"

    async with get_db(db_path) as conn:
        async with conn.execute(query, values) as cur:
            await conn.commit()
            return cur.rowcount > 0


async def delete_lecture_record(db_path: str, lecture_id: int) -> bool:
    await ensure_publications_tables(db_path)
    async with get_db(db_path) as conn:
        async with conn.execute("DELETE FROM lectures WHERE id = ?;", (lecture_id,)) as cur:
            await conn.commit()
            return cur.rowcount > 0


async def get_recent_publications(db_path: str, limit: int = 10) -> list[dict[str, Any]]:
    await ensure_publications_tables(db_path)
    async with get_db(db_path) as conn:
        async with conn.execute(
            """
            SELECT l.*, s.name AS subject_name, d.name AS dept_name
            FROM lectures l
            JOIN subjects s ON l.subject_id = s.id
            LEFT JOIN departments d ON s.department_id = d.id
            ORDER BY l.id DESC
            LIMIT ?;
            """,
            (limit,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def get_subject_lectures_summary(db_path: str, subject_id: int) -> dict[str, int]:
    await ensure_publications_tables(db_path)
    async with get_db(db_path) as conn:
        async with conn.execute(
            """
            SELECT content_kind, COUNT(*) AS total
            FROM lectures
            WHERE subject_id = ?
            GROUP BY content_kind;
            """,
            (subject_id,),
        ) as cur:
            rows = await cur.fetchall()
            summary = {"lecture": 0, "lab": 0, "summary": 0, "lab_summary": 0, "guide": 0}
            for r in rows:
                k = r["content_kind"]
                if k in summary:
                    summary[k] = r["total"]
            return summary