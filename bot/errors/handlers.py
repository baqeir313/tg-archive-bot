import html
import hashlib
import logging
import traceback
from datetime import datetime, timezone
from typing import Any, Optional
from aiogram import Bot, Router
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.types import CallbackQuery, Message, Update
from aiogram.types.error_event import ErrorEvent

from config import config

logger = logging.getLogger("bot.errors")

router = Router(name="global_errors_router")


def get_super_admin_id() -> Optional[int]:
    super_admin = getattr(config, "owner_id", None) or getattr(config, "super_admin_id", None)
    if super_admin and str(super_admin).lstrip("-").isdigit():
        return int(super_admin)
    admin_ids = getattr(config, "admin_ids", [])
    if isinstance(admin_ids, int):
        return admin_ids
    if isinstance(admin_ids, (list, set, tuple)) and admin_ids:
        first = next(iter(admin_ids))
        if str(first).lstrip("-").isdigit():
            return int(first)
    return None


def _escape_and_fit(raw: str, max_len: int) -> str:
    if max_len <= 0:
        return ""
    escaped = html.escape(raw)
    if len(escaped) <= max_len:
        return escaped
    out = escaped[:max_len]
    last_amp = out.rfind("&")
    if last_amp != -1 and ";" not in out[last_amp:]:
        out = out[:last_amp]
    return out


def _truncate_escaped_tail(escaped: str, max_len: int) -> str:
    if max_len <= 0:
        return ""
    if len(escaped) <= max_len:
        return escaped
    tail = escaped[-max_len:]
    semi_idx = tail.find(";")
    amp_idx = tail.find("&")
    if semi_idx != -1 and semi_idx < 10 and (amp_idx == -1 or semi_idx < amp_idx):
        tail = tail[semi_idx + 1:]
    return tail


async def notify_super_admin_critical_error(
    bot: Bot,
    exception: Exception,
    update: Optional[Update],
) -> tuple[bool, str]:
    fingerprint = hashlib.sha1(
        f"{type(exception).__name__}:{exception}:{datetime.now(timezone.utc).isoformat()}".encode("utf-8")
    ).hexdigest()[:10].upper()
    super_id = get_super_admin_id()
    if not super_id:
        return False, fingerprint

    tb_str = "".join(traceback.format_exception(type(exception), exception, exception.__traceback__))
    truncated_tb = tb_str[-2500:]

    update_dump = "Unknown Update"
    user_info = "Unknown User"

    if update:
        user = None
        if update.message and update.message.from_user:
            user = update.message.from_user
            update_dump = f"Message: {update.message.text or update.message.caption or update.message.content_type}"
        elif update.callback_query and update.callback_query.from_user:
            user = update.callback_query.from_user
            update_dump = f"Callback: {update.callback_query.data}"

        if user:
            safe_name = _escape_and_fit(user.full_name or "بدون اسم", 200)
            safe_username = _escape_and_fit(user.username or "none", 64)
            user_info = f"{safe_name} (@{safe_username}) [<code>{user.id}</code>]"

    error_name = _escape_and_fit(exception.__class__.__name__, 150)
    error_msg = _escape_and_fit(str(exception)[:300], 600)
    safe_update = _escape_and_fit(update_dump[:100], 200)

    max_alert_len = 4000
    header = (
        "🚨 <b>تقرير خطأ برمجي حرج (System Exception):</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• رقم المتابعة: <code>{fingerprint}</code>\n"
        f"• نوع الاستثناء: <code>{error_name}</code>\n"
        f"• رسالة الخطأ: <i>{error_msg}</i>\n"
        f"• المستخدم: {user_info}\n"
        f"• الحدث: <code>{safe_update}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
    )
    pre_open = '<pre><code class="language-python">'
    pre_close = "</code></pre>"
    tb_budget = max(0, max_alert_len - len(header) - len(pre_open) - len(pre_close))
    safe_tb = _truncate_escaped_tail(html.escape(truncated_tb), tb_budget)
    alert_text = f"{header}{pre_open}{safe_tb}{pre_close}"

    try:
        await bot.send_message(
            chat_id=super_id,
            text=alert_text,
            parse_mode="HTML",
        )
        return True, fingerprint
    except Exception as e:
        logger.error("Failed sending error alert to super admin: %s", e)
        return False, fingerprint


@router.error()
async def global_error_handler(event: ErrorEvent, bot: Bot) -> bool:
    exception = event.exception
    update = event.update

    if isinstance(exception, TelegramBadRequest):
        err_lower = str(exception).lower()

        if "message is not modified" in err_lower:
            return True

        if "query is too old" in err_lower:
            return True

        if any(term in err_lower for term in ["message to edit not found", "message not found", "message_id_invalid"]):
            logger.warning("Target message not found during Telegram API call: %s", exception)
            if update and update.callback_query:
                try:
                    await update.callback_query.answer("⚠️ الرسالة المستهدفة تم حذفها من القناة.", show_alert=True)
                except Exception:
                    pass
            return True

        if "can't parse entities" in err_lower:
            logger.error("HTML entity parsing error in bot message: %s", exception)
            return True

    if isinstance(exception, TelegramForbiddenError):
        logger.warning("Bot was blocked by user or lacks channel permissions: %s", exception)
        return True

    if isinstance(exception, TelegramRetryAfter):
        logger.warning("Flood control exceeded in handler level. Sleep: %ss", exception.retry_after)
        if update and update.callback_query:
            try:
                await update.callback_query.answer(
                    f"⏳ يرجى الانتظار {exception.retry_after} ثانية لتفادي قيود تيليجرام.",
                    show_alert=True,
                )
            except Exception:
                pass
        return True

    logger.error(
        "CRITICAL UNHANDLED ERROR in bot execution: %s",
        exception,
        exc_info=(type(exception), exception, exception.__traceback__),
    )

    delivered, reference = await notify_super_admin_critical_error(
        bot=bot,
        exception=exception,
        update=update,
    )

    if update:
        delivery_line = (
            "تم إرسال التفاصيل إلى المالك."
            if delivered
            else "تم حفظ التفاصيل في سجل التشغيل، وتعذر إرسالها إلى المالك حالياً."
        )
        if update.callback_query:
            try:
                await update.callback_query.answer(
                    f"❌ حدث خطأ غير متوقع. رقم المتابعة: {reference}",
                    show_alert=True,
                )
            except Exception:
                pass
        elif update.message and update.message.chat.type == "private":
            try:
                await update.message.answer(
                    "❌ <b>حدث خطأ غير متوقع أثناء معالجة طلبك.</b>\n"
                    f"{delivery_line}\n"
                    f"رقم المتابعة: <code>{reference}</code>",
                    parse_mode="HTML",
                )
            except Exception:
                pass

    return True
