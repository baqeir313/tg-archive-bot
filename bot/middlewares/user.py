import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, Optional, Set, Tuple
from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject, User

from config import config
from database.db import get_db

try:
    from bot.services import tracking_services
except ImportError:
    tracking_services = None

logger = logging.getLogger("bot.middlewares.user")


async def ensure_users_table() -> None:
    async with get_db(config.database_path) as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_users (
                user_id INTEGER PRIMARY KEY,
                username TEXT DEFAULT '',
                full_name TEXT NOT NULL,
                is_admin INTEGER DEFAULT 0,
                is_banned INTEGER DEFAULT 0,
                first_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        await conn.commit()


def get_configured_admin_ids() -> Set[int]:
    raw_admins = getattr(config, "admin_ids", [])
    if isinstance(raw_admins, int):
        return {raw_admins}
    if isinstance(raw_admins, (list, set, tuple)):
        return {int(a) for a in raw_admins if str(a).isdigit()}
    return set()


async def sync_user_record(user: User, is_admin: bool) -> Tuple[bool, bool]:
    await ensure_users_table()
    clean_username = f"@{user.username.lstrip('@')}" if user.username else ""
    clean_fullname = user.full_name or "Anonymous"

    is_new_user = False
    is_banned = False

    async with get_db(config.database_path) as conn:
        async with conn.execute(
            "SELECT user_id, is_banned FROM bot_users WHERE user_id = ? LIMIT 1;",
            (user.id,),
        ) as cur:
            row = await cur.fetchone()

        if row:
            is_banned = bool(row["is_banned"])
            await conn.execute(
                """
                UPDATE bot_users
                SET username = ?, full_name = ?, is_admin = ?, last_seen = CURRENT_TIMESTAMP
                WHERE user_id = ?;
                """,
                (clean_username, clean_fullname, 1 if is_admin else 0, user.id),
            )
        else:
            is_new_user = True
            await conn.execute(
                """
                INSERT INTO bot_users (user_id, username, full_name, is_admin, is_banned)
                VALUES (?, ?, ?, ?, 0);
                """,
                (user.id, clean_username, clean_fullname, 1 if is_admin else 0),
            )
        await conn.commit()

    return is_new_user, is_banned


class UserMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        user: Optional[User] = data.get("event_from_user")
        if not user or user.is_bot:
            return await handler(event, data)

        admin_ids = get_configured_admin_ids()
        is_admin = user.id in admin_ids

        super_admin_id = getattr(config, "super_admin_id", None)
        if not super_admin_id and admin_ids:
            super_admin_id = next(iter(admin_ids))
        is_super_admin = bool(super_admin_id and user.id == int(super_admin_id))

        data["is_admin"] = is_admin
        data["is_super_admin"] = is_super_admin
        data["admin_ids"] = admin_ids

        try:
            is_new, is_banned = await sync_user_record(user=user, is_admin=is_admin)

            if is_banned:
                if isinstance(event, CallbackQuery):
                    await event.answer("⛔ حسابك محظور من استخدام هذا البوت.", show_alert=True)
                elif isinstance(event, Message):
                    await event.answer("⛔ تم حظر وصولك إلى خدمات هذا البوت الأكاديمي.")
                return None

            if is_new and not is_admin and tracking_services:
                bot_instance = data.get("bot")
                if bot_instance:
                    asyncio.create_task(
                        tracking_services.notify_super_admin_entry(
                            bot=bot_instance,
                            user_id=user.id,
                            user_name=user.full_name,
                            username=user.username,
                        )
                    )

        except Exception as e:
            logger.warning("UserMiddleware database sync warning: %s", e)

        return await handler(event, data)