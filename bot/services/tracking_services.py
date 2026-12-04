import html
import logging
import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple, Union

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from config import config

try:
    from database.connections import get_db
except ImportError:
    from database.db import get_db

logger = logging.getLogger(__name__)

DEFAULT_PAGE_SIZE = 8


@dataclass
class AdminActionRecord:
    id: int
    admin_id: int
    admin_name: str
    action_type: str
    target: str
    details: str
    created_at: str

    @property
    def formatted_time(self) -> str:
        if not self.created_at:
            return ""
        return self.created_at.split(".")[0]


@dataclass
class BotUsageRecord:
    id: int
    user_id: int
    user_name: str
    username: str
    activity: str
    created_at: str

    @property
    def formatted_time(self) -> str:
        if not self.created_at:
            return ""
        return self.created_at.split(".")[0]


@dataclass
class PaginationResult:
    items: list
    current_page: int
    total_pages: int
    total_count: int


async def ensure_tracking_tables() -> None:
    async with get_db(config.database_path) as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS admin_actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                admin_id INTEGER NOT NULL,
                admin_name TEXT NOT NULL,
                action_type TEXT NOT NULL,
                target TEXT DEFAULT '',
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
        try:
            await conn.execute("ALTER TABLE admin_actions ADD COLUMN target TEXT DEFAULT '';")
        except Exception:
            pass
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_admin_actions_id ON admin_actions(id DESC);")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_admin_actions_admin ON admin_actions(admin_id);")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_bot_usage_id ON bot_usage_log(id DESC);")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_bot_usage_user ON bot_usage_log(user_id);")
        await conn.commit()


async def log_admin_action(
    admin_id: int,
    action_type: str,
    details: str = "",
    admin_name: Optional[str] = None,
    target: Optional[str] = None,
    **kwargs: Any,
) -> bool:
    try:
        await ensure_tracking_tables()
        name = admin_name or f"مشرف ({admin_id})"
        clean_target = target or ""
        clean_details = details or ""
        async with get_db(config.database_path) as conn:
            await conn.execute(
                """
                INSERT INTO admin_actions (admin_id, admin_name, action_type, target, details)
                VALUES (?, ?, ?, ?, ?);
                """,
                (admin_id, name, action_type, clean_target, clean_details),
            )
            await conn.commit()
        return True
    except Exception as e:
        logger.error("Failed to log admin action: %s", e)
        return False


async def log_bot_activity(
    user_id: int,
    user_name: str,
    username: Optional[str] = None,
    activity: str = "",
    **kwargs: Any,
) -> bool:
    try:
        await ensure_tracking_tables()
        clean_handle = f"@{username.lstrip('@')}" if username else "بدون معرف"
        async with get_db(config.database_path) as conn:
            await conn.execute(
                """
                INSERT INTO bot_usage_log (user_id, user_name, username, activity)
                VALUES (?, ?, ?, ?);
                """,
                (user_id, user_name, clean_handle, activity),
            )
            await conn.commit()
        return True
    except Exception as e:
        logger.error("Failed to log bot activity: %s", e)
        return False


async def notify_super_admin_entry(
    bot: Bot,
    user_id: int,
    user_name: str,
    username: Optional[str] = None,
) -> None:
    try:
        admin_ids = getattr(config, "admin_ids", [])
        if not admin_ids:
            return

        super_admin_id = getattr(config, "super_admin_id", None)
        if not super_admin_id:
            super_admin_id = next(iter(admin_ids)) if isinstance(admin_ids, (list, set, tuple)) else int(admin_ids)

        if user_id != super_admin_id:
            user_handle = f"@{username.lstrip('@')}" if username else "<i>بدون معرّف</i>"
            text = (
                "🚨 <b>تنبيه أمان — تسجيل نشاط جديد:</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━\n"
                f"• الاسم: <b>{html.escape(user_name)}</b>\n"
                f"• المعرّف: {user_handle}\n"
                f"• الآيدي: <code>{user_id}</code>\n"
                "━━━━━━━━━━━━━━━━━━━━━\n"
                "<i>تم تدوين الحركة في سجل النشاط العام.</i>"
            )
            await bot.send_message(
                chat_id=super_admin_id,
                text=text,
                parse_mode="HTML",
            )
    except (TelegramForbiddenError, TelegramBadRequest) as e:
        logger.warning("Could not dispatch entry alert to super admin: %s", e)
    except Exception as e:
        logger.error("Unexpected error in notify_super_admin_entry: %s", e)


async def get_admin_actions(
    page: int = 1,
    per_page: int = DEFAULT_PAGE_SIZE,
    admin_id: Optional[int] = None,
    action_type: Optional[str] = None,
) -> PaginationResult:
    await ensure_tracking_tables()
    page = max(1, page)

    conditions: List[str] = []
    params: List[Any] = []

    if admin_id is not None:
        conditions.append("admin_id = ?")
        params.append(admin_id)

    if action_type is not None:
        conditions.append("action_type = ?")
        params.append(action_type)

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    async with get_db(config.database_path) as conn:
        count_query = f"SELECT COUNT(*) FROM admin_actions {where_clause};"
        async with conn.execute(count_query, tuple(params)) as cur:
            row = await cur.fetchone()
            total_count = row[0] if row else 0

        total_pages = max(1, math.ceil(total_count / per_page))
        page = min(page, total_pages)
        offset = (page - 1) * per_page

        select_query = f"""
        SELECT id, admin_id, admin_name, action_type, target, details, created_at
        FROM admin_actions
        {where_clause}
        ORDER BY id DESC
        LIMIT ? OFFSET ?;
        """
        select_params = list(params) + [per_page, offset]

        async with conn.execute(select_query, tuple(select_params)) as cur:
            rows = await cur.fetchall()

    items = [
        AdminActionRecord(
            id=r["id"],
            admin_id=r["admin_id"],
            admin_name=r["admin_name"],
            action_type=r["action_type"],
            target=r["target"] if "target" in r.keys() and r["target"] else "",
            details=r["details"],
            created_at=r["created_at"],
        )
        for r in rows
    ]

    return PaginationResult(
        items=items,
        current_page=page,
        total_pages=total_pages,
        total_count=total_count,
    )


async def get_bot_usage_log(
    page: int = 1,
    per_page: int = DEFAULT_PAGE_SIZE,
    user_id: Optional[int] = None,
) -> PaginationResult:
    await ensure_tracking_tables()
    page = max(1, page)

    conditions: List[str] = []
    params: List[Any] = []

    if user_id is not None:
        conditions.append("user_id = ?")
        params.append(user_id)

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    async with get_db(config.database_path) as conn:
        count_query = f"SELECT COUNT(*) FROM bot_usage_log {where_clause};"
        async with conn.execute(count_query, tuple(params)) as cur:
            row = await cur.fetchone()
            total_count = row[0] if row else 0

        total_pages = max(1, math.ceil(total_count / per_page))
        page = min(page, total_pages)
        offset = (page - 1) * per_page

        select_query = f"""
        SELECT id, user_id, user_name, username, activity, created_at
        FROM bot_usage_log
        {where_clause}
        ORDER BY id DESC
        LIMIT ? OFFSET ?;
        """
        select_params = list(params) + [per_page, offset]

        async with conn.execute(select_query, tuple(select_params)) as cur:
            rows = await cur.fetchall()

    items = [
        BotUsageRecord(
            id=r["id"],
            user_id=r["user_id"],
            user_name=r["user_name"],
            username=r["username"],
            activity=r["activity"],
            created_at=r["created_at"],
        )
        for r in rows
    ]

    return PaginationResult(
        items=items,
        current_page=page,
        total_pages=total_pages,
        total_count=total_count,
    )


async def get_tracking_stats() -> Dict[str, Any]:
    await ensure_tracking_tables()
    async with get_db(config.database_path) as conn:
        async with conn.execute("SELECT COUNT(*) FROM admin_actions;") as cur:
            row = await cur.fetchone()
            total_actions = row[0] if row else 0

        async with conn.execute("SELECT COUNT(DISTINCT admin_id) FROM admin_actions;") as cur:
            row = await cur.fetchone()
            active_admins = row[0] if row else 0

        async with conn.execute("SELECT COUNT(*) FROM bot_usage_log;") as cur:
            row = await cur.fetchone()
            total_activities = row[0] if row else 0

        async with conn.execute("SELECT COUNT(DISTINCT user_id) FROM bot_usage_log;") as cur:
            row = await cur.fetchone()
            unique_users = row[0] if row else 0

        return {
            "total_admin_actions": total_actions,
            "active_admins_count": active_admins,
            "total_bot_activities": total_activities,
            "unique_users_count": unique_users,
        }


async def purge_old_logs(days: int = 60) -> Tuple[int, int]:
    await ensure_tracking_tables()
    async with get_db(config.database_path) as conn:
        cur1 = await conn.execute(
            "DELETE FROM admin_actions WHERE created_at <= datetime('now', '-' || ? || ' days');",
            (days,),
        )
        purged_actions = cur1.rowcount

        cur2 = await conn.execute(
            "DELETE FROM bot_usage_log WHERE created_at <= datetime('now', '-' || ? || ' days');",
            (days,),
        )
        purged_usage = cur2.rowcount

        await conn.commit()
        return purged_actions, purged_usage


def render_admin_actions_text(result: PaginationResult) -> str:
    if not result.items:
        return (
            "📋 <b>سجل العمليات الإدارية:</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━\n"
            "<i>لا توجد عمليات إدارية مسجلة في النظام حتى الآن.</i>"
        )

    text = (
        f"📋 <b>سجل العمليات الإدارية (صفحة {result.current_page} من {result.total_pages}):</b>\n"
        f"<i>إجمالي العمليات المسجلة: {result.total_count}</i>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n\n"
    )

    for item in result.items:
        admin = html.escape(item.admin_name)
        action = html.escape(item.action_type)
        details = html.escape(item.details)
        target_info = f" [<code>{html.escape(item.target)}</code>]" if item.target else ""
        text += (
            f"👤 <b>{admin}</b>: <code>{action}</code>{target_info}\n"
            f"   └── <i>{details}</i>\n"
            f"   └── 🕒 <code>{item.formatted_time}</code>\n\n"
        )

    return text


def render_bot_usage_text(result: PaginationResult) -> str:
    if not result.items:
        return (
            "👥 <b>تتبع استخدام البوت:</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━\n"
            "<i>لا توجد حركات أو أنشطة مسجلة حالياً.</i>"
        )

    text = (
        f"👥 <b>تتبع استخدام البوت (صفحة {result.current_page} من {result.total_pages}):</b>\n"
        f"<i>إجمالي الحركات المسجلة: {result.total_count}</i>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n\n"
    )

    for item in result.items:
        name = html.escape(item.user_name)
        handle = html.escape(item.username)
        activity = html.escape(item.activity)
        text += (
            f"🔹 <b>{name}</b> ({handle})\n"
            f"   └── النشاط: <b>{activity}</b>\n"
            f"   └── 🕒 <code>{item.formatted_time}</code>\n\n"
        )

    return text