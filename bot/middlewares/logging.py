import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Dict, Optional
from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject, User

from config import config

try:
    from bot.services import tracking_services
except ImportError:
    tracking_services = None

logger = logging.getLogger("bot.middlewares.logging")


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

        if isinstance(event, Message):
            content = event.text or event.caption or f"[{event.content_type}]"
            action_desc = f"Message: {content[:40]}"
            activity_text = f"رسالة: {content[:60]}"
        elif isinstance(event, CallbackQuery):
            action_desc = f"Callback: {event.data}"
            activity_text = f"زر: {event.data[:60]}"

        if user and tracking_services and activity_text:
            asyncio.create_task(
                tracking_services.log_bot_activity(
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