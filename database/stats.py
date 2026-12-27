import asyncio
import logging
from typing import Any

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
    "get_system_stats",
    "get_index_message",
    "get_main_index_message_id",
    "save_index_message",
    "get_stage_index_message",
    "save_stage_index_message",
    "get_admin_preferences",
    "save_admin_preferences",
    "get_admin_summary_scope",
    "save_admin_summary_scope",
    "log_admin_action",
    "get_recent_admin_actions",
    "log_bot_activity",
    "get_bot_usage_logs",
    "get_main_index_items",
    "get_main_index_item_by_id",
    "add_main_index_item",
    "delete_main_index_item",
    "update_main_index_item",
]


async def _ensure_all_tables(conn, db_path: str | None = None) -> None:
    cache_key = schema_cache_key(db_path) if db_path else None
    if cache_key is not None and cache_key in _ready:
        return

    async with _schema_lock:
        if cache_key is not None and cache_key in _ready:
            return
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS admin_preferences (
                admin_id INTEGER PRIMARY KEY,
                department_id INTEGER DEFAULT 0,
                selected_stages TEXT DEFAULT '',
                current_course INTEGER DEFAULT 0,
                last_college_scope TEXT NOT NULL DEFAULT '',
                last_summary_dept_id INTEGER NOT NULL DEFAULT 0,
                last_summary_year INTEGER NOT NULL DEFAULT 0,
                last_summary_course INTEGER NOT NULL DEFAULT 0,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        async with conn.execute("PRAGMA table_info(admin_preferences);") as cur:
            ap_rows = await cur.fetchall()
            ap_cols = {r[1] if isinstance(r, tuple) else r["name"] for r in ap_rows}
            for col_name, col_def in (
                ("last_college_scope", "TEXT NOT NULL DEFAULT ''"),
                ("last_summary_dept_id", "INTEGER NOT NULL DEFAULT 0"),
                ("last_summary_year", "INTEGER NOT NULL DEFAULT 0"),
                ("last_summary_course", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if col_name not in ap_cols:
                    try:
                        await conn.execute(
                            f"ALTER TABLE admin_preferences ADD COLUMN {col_name} {col_def};"
                        )
                    except Exception:
                        pass
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS admin_actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                admin_id INTEGER NOT NULL,
                admin_name TEXT NOT NULL,
                action_type TEXT NOT NULL,
                details TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_usage_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                user_name TEXT NOT NULL,
                username TEXT DEFAULT '',
                activity TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS index_messages (
                index_tag TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL,
                message_id INTEGER NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS main_index_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                item_type TEXT DEFAULT 'url',
                section TEXT DEFAULT 'top',
                sort_order INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1,
                text_style TEXT NOT NULL DEFAULT 'normal',
                link_mode TEXT NOT NULL DEFAULT 'hyperlink',
                is_pinned INTEGER NOT NULL DEFAULT 0,
                silent INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        async with conn.execute("PRAGMA table_info(main_index_items);") as cur:
            rows = await cur.fetchall()
            cols = [r[1] if isinstance(r, tuple) else r["name"] for r in rows]
            if "text_style" not in cols:
                try:
                    await conn.execute("ALTER TABLE main_index_items ADD COLUMN text_style TEXT NOT NULL DEFAULT 'normal';")
                except Exception:
                    pass
            if "link_mode" not in cols:
                try:
                    await conn.execute("ALTER TABLE main_index_items ADD COLUMN link_mode TEXT NOT NULL DEFAULT 'hyperlink';")
                except Exception:
                    pass
            if "is_pinned" not in cols:
                try:
                    await conn.execute("ALTER TABLE main_index_items ADD COLUMN is_pinned INTEGER NOT NULL DEFAULT 0;")
                except Exception:
                    pass
            if "silent" not in cols:
                try:
                    await conn.execute("ALTER TABLE main_index_items ADD COLUMN silent INTEGER NOT NULL DEFAULT 0;")
                except Exception:
                    pass
        await conn.commit()
        if db_path:
            final_key = schema_cache_key(db_path)
            if final_key is not None:
                _ready.add(final_key)


async def get_system_stats(db_path: str) -> dict[str, int]:
    async with get_db(db_path) as conn:
        await _ensure_all_tables(conn, db_path)
        depts = 0
        subjs = 0
        lects = 0

        try:
            async with conn.execute("SELECT COUNT(*) AS total FROM departments;") as cur:
                row = await cur.fetchone()
                depts = row["total"] if row else 0
        except Exception:
            pass

        try:
            async with conn.execute("SELECT COUNT(*) AS total FROM subjects;") as cur:
                row = await cur.fetchone()
                subjs = row["total"] if row else 0
        except Exception:
            pass

        try:
            async with conn.execute("SELECT COUNT(*) AS total FROM lectures;") as cur:
                row = await cur.fetchone()
                lects = row["total"] if row else 0
        except Exception:
            pass

        return {
            "departments": depts,
            "subjects": subjs,
            "lectures": lects,
        }


async def _resolve_index_tag_column(conn) -> str:
    try:
        async with conn.execute("PRAGMA table_info(index_messages);") as cur:
            cols = [r[1] for r in await cur.fetchall()]
            if "index_tag" in cols:
                return "index_tag"
            if "index_type" in cols:
                return "index_type"
    except Exception:
        pass
    return "index_tag"


async def get_index_message(db_path: str, index_type: str) -> dict | None:
    async with get_db(db_path) as conn:
        await _ensure_all_tables(conn, db_path)
        col = await _resolve_index_tag_column(conn)
        async with conn.execute(
            f"SELECT * FROM index_messages WHERE {col} = ? LIMIT 1;",
            (index_type,),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def get_main_index_message_id(db_path: str) -> int | None:
    async with get_db(db_path) as conn:
        await _ensure_all_tables(conn, db_path)
        try:
            async with conn.execute("SELECT value FROM bot_settings WHERE key = 'main_index_message_id';") as cur:
                row = await cur.fetchone()
                if row and row["value"]:
                    val = str(row["value"]).strip()
                    if val.isdigit():
                        return int(val)
        except Exception:
            pass

    saved = await get_index_message(db_path, "main")
    if not saved:
        saved = await get_index_message(db_path, "main_index")

    if saved and saved.get("message_id"):
        try:
            return int(saved["message_id"])
        except (ValueError, TypeError):
            return None
    return None


async def save_index_message(
    db_path: str, index_type: str, channel_id: str | int, message_id: int
) -> None:
    async with get_db(db_path) as conn:
        await _ensure_all_tables(conn, db_path)
        col = await _resolve_index_tag_column(conn)
        await conn.execute(
            f"""
            INSERT INTO index_messages ({col}, channel_id, message_id, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT({col}) DO UPDATE SET
                channel_id = excluded.channel_id,
                message_id = excluded.message_id,
                updated_at = CURRENT_TIMESTAMP;
            """,
            (index_type, str(channel_id), message_id),
        )
        if index_type in ("main", "main_index"):
            try:
                await conn.execute(
                    """
                    INSERT INTO bot_settings (key, value) VALUES ('main_index_message_id', ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value;
                    """,
                    (str(message_id),),
                )
            except Exception:
                pass
        await conn.commit()


async def get_stage_index_message(
    db_path: str, department_id: int, academic_year: int
) -> int | None:
    key = f"stage_{department_id}_{academic_year}"
    saved = await get_index_message(db_path, key)
    if saved and saved.get("message_id"):
        try:
            return int(saved["message_id"])
        except (ValueError, TypeError):
            return None
    return None


async def save_stage_index_message(
    db_path: str,
    department_id: int,
    academic_year: int,
    channel_id: str | int,
    message_id: int,
) -> None:
    key = f"stage_{department_id}_{academic_year}"
    await save_index_message(db_path, key, channel_id, message_id)


async def get_admin_preferences(db_path: str, admin_id: int) -> dict:
    async with get_db(db_path) as conn:
        await _ensure_all_tables(conn, db_path)
        async with conn.execute(
            "SELECT department_id, selected_stages, current_course FROM admin_preferences WHERE admin_id = ?;",
            (admin_id,),
        ) as cur:
            row = await cur.fetchone()
            if row:
                raw_stages = row["selected_stages"] or ""
                stages = [int(x) for x in raw_stages.split(",") if x.strip().isdigit()]
                return {
                    "department_id": row["department_id"] or 0,
                    "selected_stages": stages,
                    "current_course": row["current_course"] or 0,
                }
    return {"department_id": 0, "selected_stages": [], "current_course": 0}


async def save_admin_preferences(
    db_path: str,
    admin_id: int,
    department_id: int,
    selected_stages: list[int],
    current_course: int,
) -> None:
    stages_str = ",".join(str(s) for s in sorted(set(selected_stages)))
    async with get_db(db_path) as conn:
        await _ensure_all_tables(conn, db_path)
        await conn.execute(
            """
            INSERT INTO admin_preferences (admin_id, department_id, selected_stages, current_course, updated_at)
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(admin_id) DO UPDATE SET
                department_id = excluded.department_id,
                selected_stages = excluded.selected_stages,
                current_course = excluded.current_course,
                updated_at = CURRENT_TIMESTAMP;
            """,
            (admin_id, department_id, stages_str, current_course),
        )
        await conn.commit()


async def get_admin_summary_scope(db_path: str, admin_id: int) -> dict:
    async with get_db(db_path) as conn:
        await _ensure_all_tables(conn, db_path)
        async with conn.execute(
            """
            SELECT last_college_scope, last_summary_dept_id, last_summary_year, last_summary_course
            FROM admin_preferences
            WHERE admin_id = ?;
            """,
            (int(admin_id),),
        ) as cur:
            row = await cur.fetchone()
            if row:
                return {
                    "college_scope": str(row["last_college_scope"] or "").strip(),
                    "department_id": int(row["last_summary_dept_id"] or 0),
                    "academic_year": int(row["last_summary_year"] or 0),
                    "course": int(row["last_summary_course"] or 0),
                }
    return {
        "college_scope": "",
        "department_id": 0,
        "academic_year": 0,
        "course": 0,
    }


async def save_admin_summary_scope(
    db_path: str,
    admin_id: int,
    college_scope: str,
    department_id: int,
    academic_year: int,
    course: int,
) -> None:
    clean_scope = str(college_scope or "").strip().lower()
    async with get_db(db_path) as conn:
        await _ensure_all_tables(conn, db_path)
        await conn.execute(
            """
            INSERT INTO admin_preferences (
                admin_id,
                last_college_scope,
                last_summary_dept_id,
                last_summary_year,
                last_summary_course,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(admin_id) DO UPDATE SET
                last_college_scope = excluded.last_college_scope,
                last_summary_dept_id = excluded.last_summary_dept_id,
                last_summary_year = excluded.last_summary_year,
                last_summary_course = excluded.last_summary_course,
                updated_at = CURRENT_TIMESTAMP;
            """,
            (
                int(admin_id),
                clean_scope,
                int(department_id or 0),
                int(academic_year or 0),
                int(course or 0),
            ),
        )
        await conn.commit()


async def log_admin_action(db_path: str, admin_id: int, admin_name: str, action_type: str, details: str = '', target: str = '', *args, **kwargs) -> None:
    try:
        async with get_db(db_path) as conn:
            await _ensure_all_tables(conn, db_path)
            await conn.execute(
                """
                INSERT INTO admin_actions (admin_id, admin_name, action_type, details)
                VALUES (?, ?, ?, ?);
                """,
                (admin_id, admin_name, action_type, details),
            )
            await conn.commit()
    except Exception as e:
        logger.error("Failed to log admin action: %s", e)


async def get_recent_admin_actions(db_path: str, limit: int = 15) -> list[dict]:
    async with get_db(db_path) as conn:
        await _ensure_all_tables(conn, db_path)
        async with conn.execute(
            """
            SELECT * FROM admin_actions
            ORDER BY id DESC
            LIMIT ?;
            """,
            (limit,),
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


async def log_bot_activity(
    db_path: str, user_id: int, user_name: str, username: str | None, activity: str
) -> None:
    try:
        clean_handle = f"@{username.lstrip('@')}" if username else "بدون معرف"
        async with get_db(db_path) as conn:
            await _ensure_all_tables(conn, db_path)
            await conn.execute(
                """
                INSERT INTO bot_usage_log (user_id, user_name, username, activity)
                VALUES (?, ?, ?, ?);
                """,
                (user_id, user_name, clean_handle, activity),
            )
            await conn.commit()
    except Exception as e:
        logger.error("Failed to log bot activity: %s", e)


async def get_bot_usage_logs(
    db_path: str, limit: int = 8, offset: int = 0
) -> list[dict]:
    async with get_db(db_path) as conn:
        await _ensure_all_tables(conn, db_path)
        async with conn.execute(
            """
            SELECT * FROM bot_usage_log
            ORDER BY id DESC
            LIMIT ? OFFSET ?;
            """,
            (limit, offset),
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


async def get_main_index_items(db_path: str, only_active: bool = True) -> list[dict]:
    async with get_db(db_path) as conn:
        await _ensure_all_tables(conn, db_path)
        query = "SELECT * FROM main_index_items"
        if only_active:
            query += " WHERE is_active = 1"
        query += " ORDER BY sort_order ASC, id ASC;"
        async with conn.execute(query) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


async def get_main_index_item_by_id(db_path: str, item_id: int) -> dict | None:
    async with get_db(db_path) as conn:
        await _ensure_all_tables(conn, db_path)
        async with conn.execute(
            "SELECT * FROM main_index_items WHERE id = ?;",
            (item_id,),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def add_main_index_item(
    db_path: str,
    title: str,
    url: str,
    section: str = "top",
    sort_order: int = 0,
    item_type: str = "url",
    is_active: int = 1,
    text_style: str = "normal",
    link_mode: str = "hyperlink",
    is_pinned: int = 0,
    silent: int = 0,
) -> int | None:
    t_clean = title.strip()
    u_clean = url.strip()
    if not t_clean:
        return None

    try:
        async with get_db(db_path) as conn:
            await _ensure_all_tables(conn, db_path)
            cursor = await conn.execute(
                """
                INSERT INTO main_index_items (
                    title, url, section, sort_order, item_type, is_active,
                    text_style, link_mode, is_pinned, silent
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (t_clean, u_clean, section, sort_order, item_type, is_active, text_style, link_mode, is_pinned, silent),
            )
            await conn.commit()
            return cursor.lastrowid
    except Exception as e:
        logger.error("Failed to add main index item: %s", e)
        return None


async def delete_main_index_item(db_path: str, item_id: int) -> bool:
    async with get_db(db_path) as conn:
        await _ensure_all_tables(conn, db_path)
        cur = await conn.execute("DELETE FROM main_index_items WHERE id = ?;", (item_id,))
        await conn.commit()
        return cur.rowcount > 0


async def update_main_index_item(
    db_path: str,
    item_id: int,
    title: str | None = None,
    url: str | None = None,
    section: str | None = None,
    sort_order: int | None = None,
    item_type: str | None = None,
    is_active: int | None = None,
    text_style: str | None = None,
    link_mode: str | None = None,
    is_pinned: int | None = None,
    silent: int | None = None,
) -> bool:
    fields = []
    values = []

    if title is not None:
        fields.append("title = ?")
        values.append(title.strip())
    if url is not None:
        fields.append("url = ?")
        values.append(url.strip())
    if section is not None:
        fields.append("section = ?")
        values.append(section)
    if sort_order is not None:
        fields.append("sort_order = ?")
        values.append(sort_order)
    if item_type is not None:
        fields.append("item_type = ?")
        values.append(item_type)
    if is_active is not None:
        fields.append("is_active = ?")
        values.append(int(is_active))
    if text_style is not None:
        fields.append("text_style = ?")
        values.append(text_style)
    if link_mode is not None:
        fields.append("link_mode = ?")
        values.append(link_mode)
    if is_pinned is not None:
        fields.append("is_pinned = ?")
        values.append(int(is_pinned))
    if silent is not None:
        fields.append("silent = ?")
        values.append(int(silent))

    if not fields:
        return False

    values.append(item_id)
    query = f"UPDATE main_index_items SET {', '.join(fields)} WHERE id = ?;"

    async with get_db(db_path) as conn:
        await _ensure_all_tables(conn, db_path)
        cur = await conn.execute(query, tuple(values))
        await conn.commit()
        return cur.rowcount > 0