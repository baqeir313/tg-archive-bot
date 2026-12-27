import asyncio
import logging
import os
import time
from typing import Any, Awaitable, Callable, Dict, Optional, Set, Tuple
from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject, Update, User

from config import config
from database.connections import get_db, schema_cache_key

try:
    from bot.services import tracking_services
except ImportError:
    tracking_services = None

logger = logging.getLogger("bot.middlewares.user")

_schema_lock = asyncio.Lock()
_ready: set[Any] = set()
_bg_tasks: set[asyncio.Task[Any]] = set()

# (db_path, user_id) -> (last_write_monotonic, full_name, username)
_last_write_cache: dict[tuple[str, int], tuple[float, str, str]] = {}
WRITE_THROTTLE_SECONDS = 600.0


def _track_task(coro: Awaitable[Any]) -> asyncio.Task[Any]:
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)

    def _on_done(t: asyncio.Task[Any]) -> None:
        _bg_tasks.discard(t)
        if not t.cancelled():
            exc = t.exception()
            if exc is not None:
                logger.warning("UserMiddleware background task error: %s", exc)

    task.add_done_callback(_on_done)
    return task


async def ensure_users_table(db_path: Optional[str] = None) -> None:
    target_db = db_path or config.database_path
    cache_key = schema_cache_key(target_db)
    if cache_key is not None and cache_key in _ready:
        return

    async with _schema_lock:
        cache_key = schema_cache_key(target_db)
        if cache_key is not None and cache_key in _ready:
            return

        async with get_db(target_db) as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bot_users (
                    user_id INTEGER PRIMARY KEY,
                    full_name TEXT NOT NULL DEFAULT '',
                    username TEXT NOT NULL DEFAULT '',
                    first_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    last_active TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    downloads_count INTEGER NOT NULL DEFAULT 0,
                    is_blocked INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            await conn.commit()

        final_key = schema_cache_key(target_db)
        if final_key is not None:
            _ready.add(final_key)


def get_configured_admin_ids() -> Set[int]:
    raw_admins = getattr(config, "admin_ids", [])
    if isinstance(raw_admins, int):
        return {raw_admins}
    if isinstance(raw_admins, (list, set, tuple)):
        return {int(a) for a in raw_admins if str(a).lstrip("-").isdigit()}
    return set()


async def sync_user_record(
    user: User,
    is_admin: bool,
    db_path: Optional[str] = None,
) -> Tuple[bool, bool]:
    target_db = db_path or config.database_path
    await ensure_users_table(target_db)

    clean_username = (user.username or "").strip().lstrip("@")
    clean_fullname = (user.full_name or "مستخدم").strip()

    now = time.monotonic()
    cache_key = (target_db, int(user.id))
    cached = _last_write_cache.get(cache_key)

    is_new_user = False
    is_blocked = False

    async with get_db(target_db) as conn:
        async with conn.execute(
            "SELECT user_id, full_name, username, is_blocked FROM bot_users WHERE user_id = ? LIMIT 1;",
            (user.id,),
        ) as cur:
            row = await cur.fetchone()

        if row is not None:
            is_blocked = bool(int(row["is_blocked"] or 0))
            db_fullname = str(row["full_name"] or "")
            db_username = str(row["username"] or "")

            name_changed = (db_fullname != clean_fullname) or (db_username != clean_username)
            throttled = (
                cached is not None
                and (now - cached[0]) < WRITE_THROTTLE_SECONDS
                and cached[1] == clean_fullname
                and cached[2] == clean_username
            )

            if name_changed or not throttled:
                await conn.execute(
                    """
                    UPDATE bot_users
                    SET full_name = ?, username = ?, last_active = CURRENT_TIMESTAMP
                    WHERE user_id = ?;
                    """,
                    (clean_fullname, clean_username, user.id),
                )
                await conn.commit()
                _last_write_cache[cache_key] = (now, clean_fullname, clean_username)
            elif cached is None:
                _last_write_cache[cache_key] = (now, clean_fullname, clean_username)
        else:
            is_new_user = True
            await conn.execute(
                """
                INSERT INTO bot_users (user_id, full_name, username, downloads_count, is_blocked)
                VALUES (?, ?, ?, 0, 0)
                ON CONFLICT(user_id) DO UPDATE SET
                    full_name = excluded.full_name,
                    username = excluded.username,
                    last_active = CURRENT_TIMESTAMP;
                """,
                (user.id, clean_fullname, clean_username),
            )
            await conn.commit()
            _last_write_cache[cache_key] = (now, clean_fullname, clean_username)

    return is_new_user, is_blocked


def _unpack_event(event: TelegramObject) -> TelegramObject:
    if isinstance(event, Update):
        return event.callback_query or event.message or event.edited_message or event
    return event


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
            super_admin_id = min(admin_ids)
        is_super_admin = bool(super_admin_id and user.id == int(super_admin_id))

        data["is_admin"] = is_admin
        data["is_super_admin"] = is_super_admin
        data["admin_ids"] = admin_ids

        target_db = str(data.get("db_path") or config.database_path)
        is_new = False
        is_blocked = False
        try:
            is_new, is_blocked = await sync_user_record(
                user=user,
                is_admin=is_admin,
                db_path=target_db,
            )
        except Exception as e:
            # Fail-safe: never falsely block a student on transient DB errors.
            logger.warning("UserMiddleware database sync warning: %s", e)
            is_blocked = False

        if is_blocked:
            inner = _unpack_event(event)
            try:
                if isinstance(inner, CallbackQuery):
                    await inner.answer("⛔ حسابك محظور من استخدام هذا البوت.", show_alert=True)
                elif isinstance(inner, Message) and getattr(inner.chat, "type", None) == "private":
                    await inner.answer("⛔ تم حظر وصولك إلى خدمات هذا البوت الأكاديمي.")
            except Exception as reply_err:
                logger.debug("Blocked user notice failed: %s", reply_err)
            return None

        notify_enabled = os.getenv("NOTIFY_NEW_USERS", "").strip().lower() in ("1", "true", "yes")
        if is_new and not is_admin and notify_enabled and tracking_services:
            bot_instance = data.get("bot")
            if bot_instance:
                _track_task(
                    tracking_services.notify_super_admin_entry(
                        bot=bot_instance,
                        user_id=user.id,
                        user_name=user.full_name,
                        username=user.username,
                    )
                )

        return await handler(event, data)
