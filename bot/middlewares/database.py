import logging
from typing import Any, Awaitable, Callable, Dict, Optional
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from config import config

logger = logging.getLogger("bot.middlewares.database")


class DatabaseMiddleware(BaseMiddleware):
    def __init__(self, db_path: Optional[str] = None) -> None:
        super().__init__()
        self._explicit_db_path = db_path

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        data["db_path"] = self._explicit_db_path or config.database_path
        return await handler(event, data)
