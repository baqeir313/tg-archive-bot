from aiogram import Bot, Router, F
from aiogram.filters import Command, StateFilter
from aiogram.types import CallbackQuery, Message

from config import is_admin

try:
    from .admin import admin_router
except ImportError:
    from .admin import router as admin_router

GROUP_CHAT_TYPES = {"group", "supergroup"}

group_guard_router = Router(name="group_guard_router")


@group_guard_router.message(
    StateFilter("*"),
    F.chat.type.in_(GROUP_CHAT_TYPES),
    Command("chatid", ignore_mention=True),
)
async def handle_group_chatid(message: Message, bot: Bot) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return
    token = (message.text or "").strip().split(maxsplit=1)[0]
    if "@" in token:
        mentioned = token.split("@", 1)[1].strip().lower()
        try:
            me = await bot.me()
            my_username = (getattr(me, "username", None) or "").strip().lower()
        except Exception:
            my_username = ""
        if my_username and mentioned and mentioned != my_username:
            return
    await message.reply(
        f"🆔 معرّف الكروب:\n<code>{message.chat.id}</code>",
        parse_mode="HTML",
    )


@group_guard_router.message(
    StateFilter("*"),
    F.chat.type.in_(GROUP_CHAT_TYPES),
)
async def ignore_group_messages(message: Message) -> None:
    return


router = Router(name="root_handlers_router")
router.include_router(group_guard_router)
router.include_router(admin_router)
from .student import router as student_router
router.include_router(student_router)
from .classroom_review import router as classroom_review_router
router.include_router(classroom_review_router)

fallback_router = Router(name="fallback_router")


@fallback_router.callback_query(F.data == "noop")
async def handle_noop_callbacks(callback: CallbackQuery) -> None:
    try:
        await callback.answer()
    except Exception:
        pass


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
