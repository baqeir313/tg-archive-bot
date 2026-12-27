import asyncio
from typing import Any

try:
    from database.connections import get_db, schema_cache_key
except ImportError:
    from database.db import get_db
    schema_cache_key = lambda _p: None

_schema_lock = asyncio.Lock()
_ready: set[Any] = set()

__all__ = [
    "ensure_audit_tables",
    "log_action",
    "log_admin_action",
    "log_user_activity",
    "get_audit_logs",
    "get_audit_logs_count",
    "get_bot_usage_logs",
    "get_bot_usage_count",
    "clear_old_logs",
    "get_audit_summary",
]


async def _table_columns(conn: Any, table_name: str) -> set[str]:
    async with conn.execute(f"PRAGMA table_info({table_name});") as cur:
        rows = await cur.fetchall()
        return {r[1] if isinstance(r, tuple) else r["name"] for r in rows}


async def ensure_audit_tables(db_path: str, *, force: bool = False) -> None:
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
                CREATE TABLE IF NOT EXISTS admin_actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    admin_id INTEGER NOT NULL,
                    admin_name TEXT NOT NULL,
                    action_type TEXT NOT NULL,
                    details TEXT NOT NULL,
                    target TEXT DEFAULT '',
                    target_type TEXT DEFAULT '',
                    target_id INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
            aa_cols = await _table_columns(conn, "admin_actions")
            if "target" not in aa_cols:
                await conn.execute("ALTER TABLE admin_actions ADD COLUMN target TEXT DEFAULT '';")
            if "target_type" not in aa_cols:
                await conn.execute("ALTER TABLE admin_actions ADD COLUMN target_type TEXT DEFAULT '';")
            if "target_id" not in aa_cols:
                await conn.execute("ALTER TABLE admin_actions ADD COLUMN target_id INTEGER DEFAULT 0;")

            await conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_admin_actions_admin_id
                ON admin_actions (admin_id);
                """
            )
            await conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_admin_actions_action_type
                ON admin_actions (action_type);
                """
            )
            await conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_admin_actions_created_at
                ON admin_actions (created_at);
                """
            )

            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bot_usage_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL DEFAULT '',
                    username TEXT DEFAULT '',
                    activity TEXT NOT NULL DEFAULT '',
                    details TEXT DEFAULT '',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
            usage_cols = await _table_columns(conn, "bot_usage_log")
            if "user_name" not in usage_cols:
                await conn.execute("ALTER TABLE bot_usage_log ADD COLUMN user_name TEXT NOT NULL DEFAULT '';")
            if "username" not in usage_cols:
                await conn.execute("ALTER TABLE bot_usage_log ADD COLUMN username TEXT DEFAULT '';")
            if "activity" not in usage_cols:
                await conn.execute("ALTER TABLE bot_usage_log ADD COLUMN activity TEXT NOT NULL DEFAULT '';")
            if "details" not in usage_cols:
                await conn.execute("ALTER TABLE bot_usage_log ADD COLUMN details TEXT DEFAULT '';")

            await conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_bot_usage_user_id
                ON bot_usage_log (user_id);
                """
            )
            await conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_bot_usage_created_at
                ON bot_usage_log (created_at);
                """
            )

            await conn.commit()

        final_key = schema_cache_key(db_path)
        if final_key is not None:
            _ready.add(final_key)


async def log_action(
    db_path: str,
    admin_id: int,
    admin_name: str,
    action_type: str,
    details: str,
    target_type: str = "",
    target_id: int = 0,
) -> int:
    await ensure_audit_tables(db_path)
    async with get_db(db_path) as conn:
        async with conn.execute(
            """
            INSERT INTO admin_actions (
                admin_id, admin_name, action_type, details, target_type, target_id
            ) VALUES (?, ?, ?, ?, ?, ?);
            """,
            (admin_id, admin_name, action_type, details, target_type, target_id),
        ) as cur:
            await conn.commit()
            return cur.lastrowid or 0


async def log_admin_action(
    db_path: str,
    admin_id: int,
    admin_name: str,
    action_type: str,
    details: str,
    target_type: str = "",
    target_id: int = 0,
) -> int:
    return await log_action(
        db_path=db_path,
        admin_id=admin_id,
        admin_name=admin_name,
        action_type=action_type,
        details=details,
        target_type=target_type,
        target_id=target_id,
    )


async def log_user_activity(
    db_path: str,
    user_id: int,
    full_name: str = "",
    username: str = "",
    action: str = "",
    details: str = "",
) -> int:
    await ensure_audit_tables(db_path)
    user_name = (full_name or "").strip() or "مستخدم"
    clean_username = f"@{username.lstrip('@')}" if username else ""
    clean_action = (action or "").strip()
    clean_details = (details or "").strip()
    if clean_action and clean_details:
        activity_val = f"{clean_action} | {clean_details}"
    else:
        activity_val = clean_action or clean_details

    async with get_db(db_path) as conn:
        async with conn.execute(
            """
            INSERT INTO bot_usage_log (
                user_id, user_name, username, activity, details
            ) VALUES (?, ?, ?, ?, ?);
            """,
            (user_id, user_name, clean_username, activity_val, clean_details),
        ) as cur:
            await conn.commit()
            return cur.lastrowid or 0


async def get_audit_logs(
    db_path: str,
    limit: int = 10,
    offset: int = 0,
    admin_id: int | None = None,
    action_type: str | None = None,
) -> list[dict[str, Any]]:
    await ensure_audit_tables(db_path)
    conditions = []
    params: list[Any] = []

    if admin_id is not None:
        conditions.append("admin_id = ?")
        params.append(admin_id)
    if action_type:
        conditions.append("action_type = ?")
        params.append(action_type)

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    query = f"""
        SELECT * FROM admin_actions 
        {where_clause}
        ORDER BY id DESC 
        LIMIT ? OFFSET ?;
    """
    params.extend([limit, offset])

    async with get_db(db_path) as conn:
        async with conn.execute(query, params) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def get_audit_logs_count(
    db_path: str,
    admin_id: int | None = None,
    action_type: str | None = None,
) -> int:
    await ensure_audit_tables(db_path)
    conditions = []
    params: list[Any] = []

    if admin_id is not None:
        conditions.append("admin_id = ?")
        params.append(admin_id)
    if action_type:
        conditions.append("action_type = ?")
        params.append(action_type)

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    query = f"SELECT COUNT(*) AS total FROM admin_actions {where_clause};"

    async with get_db(db_path) as conn:
        async with conn.execute(query, params) as cur:
            row = await cur.fetchone()
            return row["total"] if row else 0


async def get_bot_usage_logs(
    db_path: str,
    limit: int = 10,
    offset: int = 0,
    user_id: int | None = None,
) -> list[dict[str, Any]]:
    await ensure_audit_tables(db_path)
    conditions = []
    params: list[Any] = []

    if user_id is not None:
        conditions.append("user_id = ?")
        params.append(user_id)

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    query = f"""
        SELECT * FROM bot_usage_log 
        {where_clause}
        ORDER BY id DESC 
        LIMIT ? OFFSET ?;
    """
    params.extend([limit, offset])

    async with get_db(db_path) as conn:
        async with conn.execute(query, params) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def get_bot_usage_count(
    db_path: str,
    user_id: int | None = None,
) -> int:
    await ensure_audit_tables(db_path)
    conditions = []
    params: list[Any] = []

    if user_id is not None:
        conditions.append("user_id = ?")
        params.append(user_id)

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    query = f"SELECT COUNT(*) AS total FROM bot_usage_log {where_clause};"

    async with get_db(db_path) as conn:
        async with conn.execute(query, params) as cur:
            row = await cur.fetchone()
            return row["total"] if row else 0


async def clear_old_logs(db_path: str, days: int = 30) -> tuple[int, int]:
    await ensure_audit_tables(db_path)
    async with get_db(db_path) as conn:
        async with conn.execute(
            """
            DELETE FROM admin_actions 
            WHERE created_at < datetime('now', '-' || ? || ' days');
            """,
            (days,),
        ) as cur:
            deleted_admin = cur.rowcount

        async with conn.execute(
            """
            DELETE FROM bot_usage_log 
            WHERE created_at < datetime('now', '-' || ? || ' days');
            """,
            (days,),
        ) as cur:
            deleted_usage = cur.rowcount

        await conn.commit()
        return deleted_admin, deleted_usage


async def get_audit_summary(db_path: str) -> dict[str, Any]:
    await ensure_audit_tables(db_path)
    async with get_db(db_path) as conn:
        async with conn.execute("SELECT COUNT(*) AS total FROM admin_actions;") as cur:
            row = await cur.fetchone()
            total_actions = row["total"] if row else 0

        async with conn.execute(
            """
            SELECT COUNT(*) AS today_total 
            FROM admin_actions 
            WHERE date(created_at) = date('now');
            """
        ) as cur:
            row = await cur.fetchone()
            today_actions = row["today_total"] if row else 0

        async with conn.execute(
            """
            SELECT COUNT(DISTINCT admin_id) AS total_admins 
            FROM admin_actions;
            """
        ) as cur:
            row = await cur.fetchone()
            active_admins = row["total_admins"] if row else 0

        async with conn.execute("SELECT COUNT(*) AS total FROM bot_usage_log;") as cur:
            row = await cur.fetchone()
            total_usage = row["total"] if row else 0

        async with conn.execute(
            """
            SELECT COUNT(DISTINCT user_id) AS total_users 
            FROM bot_usage_log;
            """
        ) as cur:
            row = await cur.fetchone()
            unique_users = row["total_users"] if row else 0

    return {
        "total_admin_actions": total_actions,
        "today_admin_actions": today_actions,
        "active_admins_count": active_admins,
        "total_bot_usage": total_usage,
        "unique_users_count": unique_users,
    }