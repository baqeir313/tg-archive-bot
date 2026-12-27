import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional
from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject, Update, User

from config import config

try:
    from database.audit_log import log_user_activity
except ImportError:
    log_user_activity = None

logger = logging.getLogger("bot.middlewares.logging")

_bg_tasks: set[asyncio.Task[Any]] = set()


def _track_task(coro: Awaitable[Any]) -> asyncio.Task[Any]:
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)

    def _on_done(t: asyncio.Task[Any]) -> None:
        _bg_tasks.discard(t)
        if not t.cancelled():
            exc = t.exception()
            if exc is not None:
                logger.warning("LoggingMiddleware background task error: %s", exc)

    task.add_done_callback(_on_done)
    return task


async def _log_activity_bg(
    db_path: str,
    user_id: int,
    user_name: str,
    username: Optional[str],
    activity: str,
) -> None:
    if not log_user_activity:
        return
    if db_path != ":memory:" and not Path(db_path).exists():
        return
    await log_user_activity(
        db_path=db_path,
        user_id=user_id,
        full_name=user_name,
        username=username or "",
        action=activity,
    )


def _unpack_event(event: TelegramObject) -> TelegramObject:
    if isinstance(event, Update):
        return (
            event.message
            or event.callback_query
            or event.edited_message
            or event.channel_post
            or event.my_chat_member
            or event
        )
    return event


class LoggingMiddleware(BaseMiddleware):
    def __init__(self, slow_handler_threshold_ms: float = 1000.0) -> None:
        super().__init__()
        self.slow_threshold = slow_handler_threshold_ms

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        start_time = time.monotonic()
        user: Optional[User] = data.get("event_from_user")
        user_id = user.id if user else 0
        username = f"@{user.username}" if user and user.username else "no_username"
        full_name = user.full_name if user else "Anonymous"

        action_desc = "Unknown"
        activity_text = ""

        inner = _unpack_event(event)
        try:
            if isinstance(inner, Message):
                content = inner.text or inner.caption or f"[{inner.content_type}]"
                action_desc = f"Message: {content[:40]}"
                activity_text = f"رسالة: {content[:60]}"
            elif isinstance(inner, CallbackQuery):
                cb_data = inner.data or ""
                action_desc = f"Callback: {cb_data[:60]}"
                activity_text = f"زر: {cb_data[:60]}"
        except Exception as parse_err:
            logger.debug("Could not extract action_desc: %s", parse_err)

        bg_task: Optional[asyncio.Task[Any]] = None
        if user and not user.is_bot and log_user_activity and activity_text:
            target_db_path = str(data.get("db_path") or config.database_path)
            bg_task = _track_task(
                _log_activity_bg(
                    db_path=target_db_path,
                    user_id=user_id,
                    user_name=full_name,
                    username=user.username,
                    activity=activity_text,
                )
            )

        try:
            result = await handler(event, data)
            elapsed_ms = (time.monotonic() - start_time) * 1000

            if elapsed_ms >= self.slow_threshold:
                logger.warning(
                    "SLOW HANDLER: User [%s] (%s) -> %s took %.2fms",
                    user_id,
                    username,
                    action_desc,
                    elapsed_ms,
                )
            else:
                logger.debug(
                    "User [%s] (%s) -> %s executed in %.2fms",
                    user_id,
                    username,
                    action_desc,
                    elapsed_ms,
                )

            return result

        except Exception as exc:
            elapsed_ms = (time.monotonic() - start_time) * 1000
            logger.exception(
                "UNHANDLED EXCEPTION for User [%s] (%s) -> %s after %.2fms: %s",
                user_id,
                username,
                action_desc,
                elapsed_ms,
                exc,
            )
            raise exc
        finally:
            if bg_task is not None and not bg_task.done():
                await asyncio.wait({bg_task}, timeout=1.0)
