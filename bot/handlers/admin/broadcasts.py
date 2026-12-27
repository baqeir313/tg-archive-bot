"""
معالج نشر التبليغات للقناة الرئيسية (Admin Broadcasts Handler).
المسؤوليات:
- بدء المسار عبر الأمر /broadcast أو من أزرار لوحة التحكم.
- استقبال كافة أنواع الوسائط والنصوص مع الحفاظ على التنسيقات والروابط.
- نظام مفاتيح التبديل (Toggles):
  * الصوت: [ 🔔 مع إشعار ] ⟷ [ 🔕 صامت ]
  * التثبيت: [ 📌 تثبيت في القناة: نعم ] ⟷ [ 📌 تثبيت في القناة: لا ]
  * النمط: [ 📋 نسخ نظيف ] ⟷ [ 🔄 تحويل رسمي ] (عند توفر مصدر تحويل)
- تنفيذ النشر مع معالجة مستقلة لأخطاء التثبيت حتى لا تفشل العملية عند نقص صلاحية التثبيت.
- تسجيل تفاصيل العملية بدقة في سجل تدقيق المشرفين.
"""

import html
import logging
from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from config import config, is_admin
from bot.utils.telegram import build_post_url

# استيراد آمن لكائنات الملاحة ولوحات المفاتيح
try:
    from bot.keyboards import AdminNav, BroadcastNav, cancel_admin_keyboard
except ImportError:
    try:
        from bot.keyboards.navigation import AdminNav, BroadcastNav
        from bot.keyboards.common import cancel_admin_keyboard
    except ImportError:
        from aiogram.filters.callback_data import CallbackData

        class AdminNav(CallbackData, prefix="adm"):
            action: str
            dept_id: int = 0
            year: int = 0
            course: int = 0
            subject_id: int = 0
            lecture_id: int = 0
            page: int = 1

        class BroadcastNav(CallbackData, prefix="bc"):
            action: str
            target: str = ""
            silent: int = 0

        def cancel_admin_keyboard(back_target: str = "panel") -> InlineKeyboardMarkup:
            return InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="❌ إلغاء والعودة", callback_data=AdminNav(action=back_target).pack())]
                ]
            )

# استيراد آمن لحالات FSM المركزية
try:
    from bot.states.admin_states import BroadcastState
except ImportError:
    from aiogram.fsm.state import State, StatesGroup

    class BroadcastState(StatesGroup):
        waiting_for_content = State()
        confirming_broadcast = State()

# استيراد آمن لسجل العمليات
try:
    from bot.services.tracking_services import log_admin_action
except ImportError:
    try:
        from .common import log_admin_action
    except ImportError:
        async def log_admin_action(*args, **kwargs) -> None:
            pass

logger = logging.getLogger(__name__)

router = Router(name="admin_broadcasts_router")
_broadcasting_users: set[int] = set()


# ==================== بناء كيبورد مفاتيح التبديل (Toggles) ====================


def build_broadcast_toggles_keyboard(
    is_silent: bool,
    is_pinned: bool,
    is_forwarded: bool,
    use_forward_mode: bool,
) -> InlineKeyboardMarkup:
    """بناء لوحة تحكم تفاعلية لتبديل إعدادات النشر قبل الإرسال الفعلي."""
    # زر تبديل وضع الصوت
    sound_icon = "🔕" if is_silent else "🔔"
    sound_text = "الصوت: صامت" if is_silent else "الصوت: مع إشعار"
    sound_btn = InlineKeyboardButton(
        text=f"{sound_icon} {sound_text}",
        callback_data=BroadcastNav(action="toggle_sound", silent=int(is_silent), target="sound").pack(),
    )

    # زر تبديل التثبيت
    pin_icon = "📌" if is_pinned else "📍"
    pin_text = "التثبيت: مفعل" if is_pinned else "التثبيت: معطل"
    pin_btn = InlineKeyboardButton(
        text=f"{pin_icon} {pin_text}",
        callback_data=BroadcastNav(action="toggle_pin", silent=0, target="pin").pack(),
    )

    keyboard: list[list[InlineKeyboardButton]] = [
        [sound_btn, pin_btn],
    ]

    # زر تبديل نمط الإرسال إذا كانت الرسالة الأصلية محولة
    if is_forwarded:
        mode_icon = "🔄" if use_forward_mode else "📋"
        mode_text = "النمط: تحويل رسمي" if use_forward_mode else "النمط: نسخ نظيف"
        keyboard.append([
            InlineKeyboardButton(
                text=f"{mode_icon} {mode_text}",
                callback_data=BroadcastNav(action="toggle_mode", silent=0, target="mode").pack(),
            )
        ])

    # زر التنفيذ النهائي وزر الإلغاء
    keyboard.append([
        InlineKeyboardButton(
            text="🚀 إرسال التبليغ للقناة الآن",
            callback_data=BroadcastNav(action="send", silent=int(is_silent), target="send").pack(),
        )
    ])
    keyboard.append([
        InlineKeyboardButton(
            text="❌ إلغاء التبليغ",
            callback_data=BroadcastNav(action="cancel", silent=0, target="cancel").pack(),
        )
    ])

    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def broadcast_success_keyboard(post_url: str | None = None) -> InlineKeyboardMarkup:
    """كيبورد بعد إتمام النشر في القناة لتسهيل الحركة."""
    buttons: list[list[InlineKeyboardButton]] = []
    if post_url:
        buttons.append([InlineKeyboardButton(text="🔗 فتح التبليغ في القناة", url=post_url)])

    buttons.extend([
        [
            InlineKeyboardButton(
                text="📢 نشر تبليغ آخر",
                callback_data=AdminNav(action="broadcast").pack(),
            )
        ],
        [
            InlineKeyboardButton(
                text="‹ رجوع للوحة التحكم",
                callback_data=AdminNav(action="panel").pack(),
            )
        ],
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


# ==================== تدفق استلام ومعاينة التبليغ ====================


@router.message(Command("broadcast"))
@router.callback_query(AdminNav.filter(F.action.in_({"broadcast", "start_broadcast"})))
@router.callback_query(F.data.in_({"adm_broadcast", "start_broadcast", "broadcast"}))
async def start_broadcast_flow(event: Message | CallbackQuery, state: FSMContext) -> None:
    """نقطة انطلاق تدفق نشر التبليغ."""
    user = event.from_user
    if not user or not is_admin(user.id):
        if isinstance(event, CallbackQuery):
            await event.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    if isinstance(event, CallbackQuery):
        await event.answer()

    await state.clear()
    await state.set_state(BroadcastState.waiting_for_content)

    text = (
        "📢 <b>نظام نشر التبليغات للقناة:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "أرسل الآن المحتوى المطلوب نشره كـ تبليغ:\n\n"
        "• رسالة نصية عادية (مع كامل التنسيقات والروابط)\n"
        "• وسائط (صورة، فيديو، ملف/مستند، مقطع صوتي)\n"
        "• <b>أو قم بتحويل (Forward) أي رسالة</b> من قناة أو محادثة أخرى لنشرها.\n\n"
        "<i>لن يضيف البوت أي كليشة إضافية من عنده على رسالتك.</i>"
    )

    if isinstance(event, CallbackQuery) and event.message and isinstance(event.message, Message):
        await event.message.edit_text(text, reply_markup=cancel_admin_keyboard("panel"), parse_mode="HTML")
    elif isinstance(event, Message):
        await event.answer(text, reply_markup=cancel_admin_keyboard("panel"), parse_mode="HTML")


@router.message(BroadcastState.waiting_for_content)
async def handle_broadcast_content(message: Message, state: FSMContext) -> None:
    """استلام المحتوى وحفظ معرّفاته وتهيئة خيارات التبديل."""
    if not message.from_user or not is_admin(message.from_user.id):
        return

    content_summary = "رسالة نصية"
    if message.text:
        content_summary = f"نص: {message.text[:30]}..." if len(message.text) > 30 else message.text
    elif message.caption:
        content_summary = f"وسائط مع شرح: {message.caption[:30]}..."
    elif message.photo:
        content_summary = "صورة"
    elif message.video:
        content_summary = "فيديو"
    elif message.document:
        content_summary = f"مستند ({message.document.file_name or 'ملف'})"
    elif message.audio or message.voice:
        content_summary = "مقطع صوتي"

    is_forwarded = bool(
        getattr(message, "forward_origin", None)
        or getattr(message, "forward_from", None)
        or getattr(message, "forward_from_chat", None)
    )
    if is_forwarded:
        content_summary = f"رسالة محولة ({content_summary})"

    # القيم الافتراضية
    is_silent = False
    is_pinned = False
    use_forward_mode = is_forwarded

    await state.update_data(
        broadcast_msg_id=message.message_id,
        broadcast_chat_id=message.chat.id,
        content_summary=content_summary,
        is_forwarded=is_forwarded,
        is_silent=is_silent,
        is_pinned=is_pinned,
        use_forward_mode=use_forward_mode,
    )
    await state.set_state(BroadcastState.confirming_broadcast)

    preview_text = (
        "👁️ <b>معاينة وضبط خيارات التبليغ:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "تم استلام المحتوى بنجاح.\n"
        "اضغط على الأزرار أدناه لتفعيل أو تبديل الخيارات المطلوبة، ثم اضغط <b>إرسال التبليغ</b>:"
    )

    await message.reply(
        text=preview_text,
        reply_markup=build_broadcast_toggles_keyboard(
            is_silent=is_silent,
            is_pinned=is_pinned,
            is_forwarded=is_forwarded,
            use_forward_mode=use_forward_mode,
        ),
        parse_mode="HTML",
    )


# ==================== معالجات مفاتيح التبديل (Toggles Handlers) ====================


@router.callback_query(BroadcastState.confirming_broadcast, BroadcastNav.filter(F.action == "toggle_sound"))
async def cb_toggle_broadcast_sound(callback: CallbackQuery, state: FSMContext) -> None:
    """تبديل وضع الإشعار بين صامت ومسموع."""
    data = await state.get_data()
    current_silent = data.get("is_silent", False)
    new_silent = not current_silent
    await state.update_data(is_silent=new_silent)

    status_txt = "تم التبديل: نشر صامت (مكتوم)" if new_silent else "تم التبديل: نشر مع إشعار صوتي"
    await callback.answer(status_txt)

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_reply_markup(
            reply_markup=build_broadcast_toggles_keyboard(
                is_silent=new_silent,
                is_pinned=data.get("is_pinned", False),
                is_forwarded=data.get("is_forwarded", False),
                use_forward_mode=data.get("use_forward_mode", False),
            )
        )


@router.callback_query(BroadcastState.confirming_broadcast, BroadcastNav.filter(F.action == "toggle_pin"))
async def cb_toggle_broadcast_pin(callback: CallbackQuery, state: FSMContext) -> None:
    """تبديل خيار التثبيت في القناة."""
    data = await state.get_data()
    current_pinned = data.get("is_pinned", False)
    new_pinned = not current_pinned
    await state.update_data(is_pinned=new_pinned)

    status_txt = "تم التفعيل: سيتم تثبيت الرسالة في القناة" if new_pinned else "تم التعطيل: لن يتم تثبيت الرسالة"
    await callback.answer(status_txt)

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_reply_markup(
            reply_markup=build_broadcast_toggles_keyboard(
                is_silent=data.get("is_silent", False),
                is_pinned=new_pinned,
                is_forwarded=data.get("is_forwarded", False),
                use_forward_mode=data.get("use_forward_mode", False),
            )
        )


@router.callback_query(BroadcastState.confirming_broadcast, BroadcastNav.filter(F.action == "toggle_mode"))
async def cb_toggle_broadcast_mode(callback: CallbackQuery, state: FSMContext) -> None:
    """تبديل نمط الإرسال بين نسخ نظيف وتحويل رسمي."""
    data = await state.get_data()
    current_mode = data.get("use_forward_mode", False)
    new_mode = not current_mode
    await state.update_data(use_forward_mode=new_mode)

    status_txt = "تم التبديل: تحويل رسمي من المصدر" if new_mode else "تم التبديل: نسخ نظيف بدون رأس تحويل"
    await callback.answer(status_txt)

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_reply_markup(
            reply_markup=build_broadcast_toggles_keyboard(
                is_silent=data.get("is_silent", False),
                is_pinned=data.get("is_pinned", False),
                is_forwarded=data.get("is_forwarded", False),
                use_forward_mode=new_mode,
            )
        )


# ==================== تنفيذ الإرسال النهائي للتبليغ ====================


@router.callback_query(BroadcastState.confirming_broadcast, BroadcastNav.filter(F.action == "send"))
async def execute_broadcast(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
) -> None:
    """إرسال التبليغ للقناة وتطبيق الخيارات المحددة."""
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    user_id = callback.from_user.id
    if user_id in _broadcasting_users:
        await callback.answer("⏳ جاري نشر التبليغ بالفعل...", show_alert=False)
        return

    _broadcasting_users.add(user_id)
    try:
        data = await state.get_data()
        msg_id = data.get("broadcast_msg_id")
        from_chat = data.get("broadcast_chat_id")
        content_summary = data.get("content_summary", "تبليغ عام")
        is_silent = data.get("is_silent", False)
        is_pinned = data.get("is_pinned", False)
        use_forward_mode = data.get("use_forward_mode", False)

        if not msg_id or not from_chat:
            await callback.answer("انتهت جلسة التبليغ، يرجى إعادة المحاولة.", show_alert=True)
            await state.clear()
            return

        main_ch = getattr(config, "main_channel_id", None)
        if not main_ch:
            await callback.answer("⚠️ لم يتم تحديد معرّف القناة الرئيسية (main_channel_id) في ملف config!", show_alert=True)
            return

        main_username = getattr(config, "main_channel_username", None)
        await state.clear()
        await callback.answer("⏳ جاري نشر التبليغ للقناة...")

        try:
            if use_forward_mode:
                sent_msg = await bot.forward_message(
                    chat_id=main_ch,
                    from_chat_id=from_chat,
                    message_id=msg_id,
                    disable_notification=is_silent,
                )
                sent_msg_id = sent_msg.message_id
            else:
                copied = await bot.copy_message(
                    chat_id=main_ch,
                    from_chat_id=from_chat,
                    message_id=msg_id,
                    disable_notification=is_silent,
                )
                sent_msg_id = copied.message_id

            if not sent_msg_id:
                if callback.message and isinstance(callback.message, Message):
                    await callback.message.edit_text("⚠️ فشل إرسال التبليغ للقناة. تأكد من صلاحيات المشرف.")
                return

            # معالجة التثبيت المستقلة
            pin_success = False
            if is_pinned:
                try:
                    await bot.pin_chat_message(
                        chat_id=main_ch,
                        message_id=sent_msg_id,
                        disable_notification=is_silent,
                    )
                    pin_success = True
                except TelegramBadRequest as pin_err:
                    logger.warning("تعذر تثبيت رسالة التبليغ في القناة %s: %s", main_ch, pin_err)

            post_url = build_post_url(main_ch, main_username, sent_msg_id)

            # صياغة وصف الحالة
            mode_labels: list[str] = []
            mode_labels.append("صامت" if is_silent else "مع إشعار")
            if is_pinned:
                mode_labels.append("مثبت" if pin_success else "تثبيت معلق/بدون صلاحية")
            if use_forward_mode:
                mode_labels.append("تحويل رسمي")

            action_desc = f"نشر تبليغ ({', '.join(mode_labels)})"

            await log_admin_action(
                admin_id=callback.from_user.id,
                admin_name=callback.from_user.full_name,
                action_type=action_desc,
                details=f"القناة: {main_ch} | {content_summary}",
            )

            # شارة النجاح
            badges: list[str] = []
            badges.append("🔕 نُشر بصمت" if is_silent else "🔔 نُشر مع إشعار")
            if is_pinned:
                badges.append("📌 مثبت بالقناة" if pin_success else "⚠️ نُشر بدون تثبيت (تحقق من الصلاحية)")
            if use_forward_mode:
                badges.append("🔄 تحويل رسمي")

            badge_line = " • ".join(badges)

            success_text = (
                f"✅ <b>تم نشر التبليغ بنجاح!</b>\n"
                f"<b>الحالة:</b> {badge_line}\n"
                "━━━━━━━━━━━━━━━━━━━━━\n"
                f"• القناة: <code>{main_ch}</code>\n"
                f"• رقم الرسالة: <code>#{sent_msg_id}</code>\n"
                f"• المحتوى: <i>{html.escape(content_summary)}</i>\n\n"
                f"🔗 <a href=\"{post_url}\">عرض المنشور في القناة الرئيسية</a>"
            )

            if callback.message and isinstance(callback.message, Message):
                await callback.message.edit_text(
                    text=success_text,
                    reply_markup=broadcast_success_keyboard(post_url),
                    parse_mode="HTML",
                    disable_web_page_preview=False,
                )

        except TelegramForbiddenError:
            logger.error("Forbidden: bot cannot post in channel %s", main_ch)
            if callback.message and isinstance(callback.message, Message):
                await callback.message.edit_text(
                    "⚠️ خطأ: البوت ليس مشرفاً في القناة أو ليس لديه صلاحية نشر الرسائل.",
                    reply_markup=cancel_admin_keyboard("panel"),
                )
        except TelegramBadRequest as e:
            logger.error("Telegram error in broadcast: %s", e)
            if callback.message and isinstance(callback.message, Message):
                await callback.message.edit_text(
                    f"⚠️ خطأ من تيليجرام: {html.escape(str(e.message))}",
                    reply_markup=cancel_admin_keyboard("panel"),
                    parse_mode="HTML",
                )
        except Exception as e:
            logger.error("Unexpected error in broadcast: %s", e)
            if callback.message and isinstance(callback.message, Message):
                await callback.message.edit_text(
                    "⚠️ حدث خطأ غير متوقع أثناء نشر التبليغ.",
                    reply_markup=cancel_admin_keyboard("panel"),
                )
    finally:
        _broadcasting_users.discard(user_id)


@router.callback_query(BroadcastNav.filter(F.action == "cancel"))
async def cancel_broadcast(callback: CallbackQuery, state: FSMContext) -> None:
    """إلغاء عملية نشر التبليغ والرجوع للوحة التحكم."""
    if not callback.from_user or not is_admin(callback.from_user.id):
        return

    await callback.answer("تم إلغاء التبليغ.")
    await state.clear()

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            "❌ تم إلغاء نشر التبليغ بنجاح.",
            reply_markup=cancel_admin_keyboard("panel"),
        )