from aiogram import Router, F
from aiogram.types import CallbackQuery, Message

try:
    from .admin import admin_router
except ImportError:
    from .admin import router as admin_router

router = Router(name="root_handlers_router")
router.include_router(admin_router)
from .student import router as student_router
router.include_router(student_router)
from .classroom_review import router as classroom_review_router
router.include_router(classroom_review_router)

fallback_router = Router(name="fallback_router")


@fallback_router.callback_query()
async def handle_unhandled_callbacks(callback: CallbackQuery) -> None:
    try:
        await callback.answer("⚠️ الإجراء غير متاح أو تم تحديث الواجهة.", show_alert=False)
    except Exception:
        pass


@fallback_router.message(F.chat.type == "private")
async def handle_unhandled_private_messages(message: Message) -> None:
    pass


router.include_router(fallback_router)


def setup_routers() -> Router:
    return router
