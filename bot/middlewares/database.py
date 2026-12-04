import logging
from typing import Any, Awaitable, Callable, Dict, Optional
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from config import config

try:
    from database.connections import get_db
except ImportError:
    from database.db import get_db

logger = logging.getLogger("bot.middlewares.database")


class DatabaseMiddleware(BaseMiddleware):
    def __init__(self, db_path: Optional[str] = None) -> None:
        super().__init__()
        self.db_path = db_path or config.database_path

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        data["db_path"] = self.db_path
        try:
            async with get_db(self.db_path) as conn:
                data["db_conn"] = conn
                return await handler(event, data)
        except Exception as e:
            logger.error("DatabaseMiddleware transaction error: %s", e)
            raise e