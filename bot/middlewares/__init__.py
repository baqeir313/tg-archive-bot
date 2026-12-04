from aiogram import Dispatcher

try:
    from .logging import LoggingMiddleware
except ImportError:
    try:
        from bot.middlewares.logging import LoggingMiddleware
    except ImportError:
        LoggingMiddleware = None

try:
    from .database import DatabaseMiddleware
except ImportError:
    try:
        from bot.middlewares.database import DatabaseMiddleware
    except ImportError:
        DatabaseMiddleware = None

try:
    from .user import UserActivityMiddleware
except ImportError:
    try:
        from bot.middlewares.user import UserActivityMiddleware
    except ImportError:
        UserActivityMiddleware = None

__all__ = [
    "LoggingMiddleware",
    "DatabaseMiddleware",
    "UserActivityMiddleware",
    "register_middlewares",
]


def register_middlewares(dp: Dispatcher) -> None:
    if LoggingMiddleware:
        dp.update.outer_middleware(LoggingMiddleware())
    if DatabaseMiddleware:
        dp.update.outer_middleware(DatabaseMiddleware())
    if UserActivityMiddleware:
        dp.update.outer_middleware(UserActivityMiddleware())