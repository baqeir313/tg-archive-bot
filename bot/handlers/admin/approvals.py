import html
import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import config, is_owner
from database import approvals as approval_db
from bot.services import approval_services


logger = logging.getLogger(__name__)
router = Router(name="owner_approval_router")


class ApprovalStates(StatesGroup):
    waiting_reject_reason = State()


def _request_id(data: str | None) -> int:
    try:
        return int(str(data or "").rsplit(":", 1)[1])
    except (TypeError, ValueError, IndexError):
        return 0


async def _owner_only(callback: CallbackQuery) -> bool:
    if callback.from_user and is_owner(callback.from_user.id):
        return True
    await callback.answer("هذا القرار متاح للمالك فقط.", show_alert=True)
    return False


@router.callback_query(F.data.startswith("approval:approve:"))
async def approve_request(callback: CallbackQuery, bot: Bot) -> None:
    if not await _owner_only(callback):
        return
    request_id = _request_id(callback.data)
    request = await approval_db.claim_request(config.database_path, request_id, callback.from_user.id)
    if not request:
        await callback.answer("تمت معالجة هذا الطلب مسبقاً.", show_alert=True)
        return
    await callback.answer("جارٍ تنفيذ الطلب...")
    try:
        result_text = await approval_services.execute_request(bot, request)
        request = await approval_db.finish_request(
            config.database_path,
            request_id,
            "approved",
            callback.from_user.id,
        ) or request
    except Exception as error:
        logger.exception("Approved deletion request failed: %s", request_id)
        request = await approval_db.finish_request(
            config.database_path,
            request_id,
            "failed",
            callback.from_user.id,
            error_text=str(error),
        ) or request
        if callback.message:
            await callback.message.edit_text(
                f"❌ <b>تعذر تنفيذ طلب الحذف #{request_id}</b>\n<code>{html.escape(str(error))}</code>",
                parse_mode="HTML",
            )
        await approval_services.notify_requester(
            bot,
            request,
            f"❌ تعذر تنفيذ طلب الحذف رقم <code>{request_id}</code>. راجع المالك.",
        )
        return
    if callback.message:
        await callback.message.edit_text(
            f"✅ <b>تمت الموافقة والتنفيذ</b>\nطلب رقم <code>{request_id}</code>\n{html.escape(result_text)}",
            parse_mode="HTML",
        )
    await approval_services.notify_requester(
        bot,
        request,
        f"✅ وافق المالك على طلب الحذف رقم <code>{request_id}</code> وتم تنفيذه بنجاح.",
    )


@router.callback_query(F.data.startswith("approval:reject:"))
async def ask_reject_reason(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _owner_only(callback):
        return
    request_id = _request_id(callback.data)
    request = await approval_db.get_request(config.database_path, request_id)
    if not request or request.get("status") != "pending":
        await callback.answer("تمت معالجة هذا الطلب مسبقاً.", show_alert=True)
        return
    await state.set_state(ApprovalStates.waiting_reject_reason)
    await state.update_data(approval_request_id=request_id)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            f"اكتب سبب رفض الطلب <code>#{request_id}</code>، أو اختر الرفض بدون سبب.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="رفض بدون سبب", callback_data=f"approval:reject_now:{request_id}")]
                ]
            ),
            parse_mode="HTML",
        )


async def _reject(bot: Bot, owner_id: int, request_id: int, reason: str) -> dict | None:
    request = await approval_db.finish_request(
        config.database_path,
        request_id,
        "rejected",
        owner_id,
        reason=reason,
    )
    if request:
        suffix = f"\nالسبب: {html.escape(reason)}" if reason else ""
        await approval_services.notify_requester(
            bot,
            request,
            f"❌ رفض المالك طلب الحذف رقم <code>{request_id}</code>.{suffix}",
        )
    return request


@router.callback_query(F.data.startswith("approval:reject_now:"))
async def reject_without_reason(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not await _owner_only(callback):
        return
    request_id = _request_id(callback.data)
    request = await _reject(bot, callback.from_user.id, request_id, "")
    await state.clear()
    if not request:
        await callback.answer("تمت معالجة هذا الطلب مسبقاً.", show_alert=True)
        return
    await callback.answer("تم رفض الطلب.")
    if callback.message:
        await callback.message.edit_text(
            f"❌ تم رفض طلب الحذف رقم <code>{request_id}</code>.",
            parse_mode="HTML",
        )


@router.message(ApprovalStates.waiting_reject_reason, F.text)
async def reject_with_reason(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    data = await state.get_data()
    request_id = int(data.get("approval_request_id") or 0)
    reason = " ".join((message.text or "").split()).strip()[:500]
    request = await _reject(bot, message.from_user.id, request_id, reason)
    await state.clear()
    if not request:
        await message.answer("تمت معالجة هذا الطلب مسبقاً.")
        return
    await message.answer(
        f"❌ تم رفض طلب الحذف رقم <code>{request_id}</code> وإبلاغ المشرف.",
        parse_mode="HTML",
    )


__all__ = ["router"]
