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
    from .user import UserMiddleware
except ImportError:
    try:
        from bot.middlewares.user import UserMiddleware
    except ImportError:
        UserMiddleware = None

UserActivityMiddleware = UserMiddleware

__all__ = [
    "LoggingMiddleware",
    "DatabaseMiddleware",
    "UserMiddleware",
    "UserActivityMiddleware",
    "register_middlewares",
]


def register_middlewares(dp: Dispatcher) -> None:
    if DatabaseMiddleware:
        dp.update.outer_middleware(DatabaseMiddleware())
    if LoggingMiddleware:
        dp.update.outer_middleware(LoggingMiddleware())
    if UserMiddleware:
        dp.update.outer_middleware(UserMiddleware())
