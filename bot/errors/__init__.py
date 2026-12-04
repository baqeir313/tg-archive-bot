from aiogram import Dispatcher, Router

try:
    from .handlers import router as error_router
except ImportError:
    try:
        from bot.errors.handlers import router as error_router
    except ImportError:
        error_router = Router(name="error_router")

router = error_router

__all__ = [
    "router",
    "error_router",
    "register_error_handlers",
]


def register_error_handlers(dp: Dispatcher) -> None:
    if isinstance(error_router, Router):
        dp.include_router(error_router)