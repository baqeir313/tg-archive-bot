from typing import Any
from datetime import datetime

try:
    from database.connections import get_db
except ImportError:
    from database.db import get_db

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


async def ensure_audit_tables(db_path: str) -> None:
    async with get_db(db_path) as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS admin_actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                admin_id INTEGER NOT NULL,
                admin_name TEXT NOT NULL,
                action_type TEXT NOT NULL,
                details TEXT NOT NULL,
                target_type TEXT DEFAULT '',
                target_id INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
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
                full_name TEXT DEFAULT '',
                username TEXT DEFAULT '',
                action TEXT NOT NULL,
                details TEXT DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        await conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_bot_usage_user_id 
            ON bot_usage_log (user_id);
            """
        )
        await conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_bot_usage_action 
            ON bot_usage_log (action);
            """
        )
        await conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_bot_usage_created_at 
            ON bot_usage_log (created_at);
            """
        )

        await conn.commit()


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
    async with get_db(db_path) as conn:
        async with conn.execute(
            """
            INSERT INTO bot_usage_log (
                user_id, full_name, username, action, details
            ) VALUES (?, ?, ?, ?, ?);
            """,
            (user_id, full_name, username, action, details),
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