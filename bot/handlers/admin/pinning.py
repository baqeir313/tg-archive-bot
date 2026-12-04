import html
import math
import logging
from aiogram import Router, F, Bot
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from config import config, is_owner
from database import db
from database.pinning import (
    set_message_pinned,
    get_pinned_message,
    is_message_pinned,
    get_all_pinned_by_type,
    set_bulk_pinned_status,
)

try:
    from bot.keyboards import AdminNav, cancel_admin_keyboard
except ImportError:
    from bot.keyboards.navigation import AdminNav
    from bot.keyboards.common import cancel_admin_keyboard

try:
    from bot.services.tracking_services import log_admin_action
except ImportError:
    async def log_admin_action(*args, **kwargs) -> None:
        pass

logger = logging.getLogger(__name__)
router = Router(name="admin_pinning_router")


def pinning_hub_keyboard(
    main_index_pinned: bool,
    pinned_count: int,
) -> InlineKeyboardMarkup:
    main_pin_text = "📌 إلغاء تثبيت الفهرست العام" if main_index_pinned else "📌 تثبيت الفهرست العام بالقناة"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=main_pin_text, callback_data="pin_toggle_main_index"),
            ],
            [
                InlineKeyboardButton(
                    text="🏛️ إدارة تثبيت فهارس الأقسام",
                    callback_data="pin_list_depts_p1",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📚 إدارة تثبيت فهارس المواد",
                    callback_data="pin_list_subjs_p1",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"📑 عرض كافة الرسائل المثبتة ({pinned_count})",
                    callback_data="pin_view_all_pinned",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="⚡ تثبيت كافة فهارس الأقسام دفعة واحدة",
                    callback_data="pin_bulk_all_depts",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="‹ رجوع للوحة التحكم",
                    callback_data=AdminNav(action="panel").pack(),
                ),
            ],
        ]
    )


def departments_pin_keyboard(
    departments: list[dict],
    pinned_map: dict[int, bool],
    page: int = 1,
    per_page: int = 6,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(departments) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = departments[start_idx : start_idx + per_page]

    buttons = []
    for d in current_items:
        is_pin = pinned_map.get(d["id"], False)
        status_icon = "📌 مثبت" if is_pin else "📍 غير مثبت"
        buttons.append([
            InlineKeyboardButton(
                text=f"{status_icon} | {d['name']}",
                callback_data=f"pin_tog_dept_{d['id']}_{page}",
            )
        ])

    if total_pages > 1:
        nav_row = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(text="‹ السابق", callback_data=f"pin_list_depts_p{page - 1}")
            )
        nav_row.append(InlineKeyboardButton(text=f"{page} / {total_pages}", callback_data="noop"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(text="التالي ›", callback_data=f"pin_list_depts_p{page + 1}")
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(text="‹ رجوع لمركز التثبيت", callback_data="pin_hub")
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def subjects_pin_keyboard(
    subjects: list[dict],
    pinned_map: dict[int, bool],
    page: int = 1,
    per_page: int = 6,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(subjects) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = subjects[start_idx : start_idx + per_page]

    buttons = []
    for s in current_items:
        is_pin = pinned_map.get(s["id"], False)
        status_icon = "📌 مثبت" if is_pin else "📍 غير مثبت"
        buttons.append([
            InlineKeyboardButton(
                text=f"{status_icon} | {s['name'][:22]}",
                callback_data=f"pin_tog_subj_{s['id']}_{page}",
            )
        ])

    if total_pages > 1:
        nav_row = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(text="‹ السابق", callback_data=f"pin_list_subjs_p{page - 1}")
            )
        nav_row.append(InlineKeyboardButton(text=f"{page} / {total_pages}", callback_data="noop"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(text="التالي ›", callback_data=f"pin_list_subjs_p{page + 1}")
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(text="‹ رجوع لمركز التثبيت", callback_data="pin_hub")
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


@router.callback_query(AdminNav.filter(F.action.in_({"pinning", "pin_manager"})))
@router.callback_query(F.data.in_({"adm_pinning", "pin_hub", "manage_pins"}))
async def cb_pinning_hub(callback: CallbackQuery) -> None:
    user = callback.from_user
    if not user or not is_owner(user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer()

    main_ch = getattr(config, "main_channel_id", "")
    index_ch = getattr(config, "index_channel_id", "")

    main_index_pinned = await is_message_pinned(config.database_path, "main_index", 0, main_ch)
    all_pinned = await db.get_all_pinned_by_type(config.database_path, target_type="all") if hasattr(db, "get_all_pinned_by_type") else await get_all_pinned_by_type(config.database_path, "all")

    text = (
        "📌 <b>مركز إدارة وتثبيت الرسائل في القنوات:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• حالة تثبيت الفهرست العام: <b>{'مثبت ✅' if main_index_pinned else 'غير مثبت ❌'}</b>\n"
        f"• إجمالي الرسائل المثبتة بالنظام: <b>{len(all_pinned)}</b> رسالة\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"📢 القناة الرئيسية:\n<code>{html.escape(str(main_ch or 'غير محدد'))}</code>\n\n"
        f"📑 قناة الفهارس:\n<code>{html.escape(str(index_ch or 'غير محدد'))}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "تحكم بالتثبيت المباشر لكافة الفهارس والأقسام والمواد:"
    )

    kb = pinning_hub_keyboard(
        main_index_pinned=main_index_pinned,
        pinned_count=len(all_pinned),
    )

    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(
                text=text,
                reply_markup=kb,
                parse_mode="HTML",
            )
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e).lower():
                logger.error("Error editing pinning hub: %s", e)


@router.callback_query(F.data == "pin_toggle_main_index")
async def cb_toggle_main_index_pin(callback: CallbackQuery, bot: Bot) -> None:
    user = callback.from_user
    if not user or not is_owner(user.id):
        return

    main_ch = getattr(config, "main_channel_id", "")
    if not main_ch:
        await callback.answer("⚠️ القناة الرئيسية غير محددة بالإعدادات.", show_alert=True)
        return

    msg_id = await db.get_main_index_message_id(config.database_path)
    if not msg_id:
        await callback.answer("⚠️ لا توجد رسالة منشورة للفهرست العام بالقناة لتثبيتها.", show_alert=True)
        return

    currently_pinned = await is_message_pinned(config.database_path, "main_index", 0, main_ch)

    try:
        if currently_pinned:
            await bot.unpin_chat_message(chat_id=main_ch, message_id=msg_id)
            await set_message_pinned(config.database_path, "main_index", 0, main_ch, msg_id, is_pinned=0)
            await callback.answer("تم إلغاء تثبيت الفهرست العام من القناة.")
        else:
            await bot.pin_chat_message(chat_id=main_ch, message_id=msg_id, disable_notification=True)
            await set_message_pinned(config.database_path, "main_index", 0, main_ch, msg_id, is_pinned=1)
            await callback.answer("تم تثبيت الفهرست العام بالقناة بنجاح.")
    except TelegramBadRequest as e:
        await callback.answer(f"خطأ في الصلاحيات: {e.message}", show_alert=True)
    except Exception as e:
        logger.error("Failed to toggle main index pin: %s", e)
        await callback.answer(f"تعذر تبديل التثبيت: {e}", show_alert=True)

    await cb_pinning_hub(callback)


@router.callback_query(F.data.startswith("pin_list_depts_p"))
async def cb_list_depts_pin(callback: CallbackQuery) -> None:
    user = callback.from_user
    if not user or not is_owner(user.id):
        return

    await callback.answer()
    page_num = int(callback.data.replace("pin_list_depts_p", "") or 1)

    departments = await db.get_departments(config.database_path)
    if not departments:
        await callback.answer("لا توجد أقسام مسجلة بالنظام.", show_alert=True)
        return

    department_ch = getattr(config, "main_channel_id", "")
    pinned_map = {}
    for d in departments:
        pinned_map[d["id"]] = await is_message_pinned(
            config.database_path,
            "department",
            d["id"],
            department_ch,
        )

    text = (
        "🏛️ <b>إدارة تثبيت فهارس الأقسام:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "اضغط على أي قسم لتبديل حالة تثبيت رسالة فهرسه المجمع في القناة الرئيسية:"
    )

    kb = departments_pin_keyboard(departments, pinned_map, page=page_num, per_page=6)

    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("pin_tog_dept_"))
async def cb_toggle_single_dept_pin(callback: CallbackQuery, bot: Bot) -> None:
    user = callback.from_user
    if not user or not is_owner(user.id):
        return

    department_ch = getattr(config, "main_channel_id", "")
    if not department_ch:
        await callback.answer("⚠️ القناة الرئيسية غير محددة بالإعدادات.", show_alert=True)
        return

    parts = callback.data.split("_")
    dept_id = int(parts[3])
    page = int(parts[4]) if len(parts) > 4 else 1

    dept_msg_tag = f"dept_{dept_id}"
    idx_rec = await db.get_index_message(config.database_path, dept_msg_tag)

    if not idx_rec or not idx_rec.get("message_id"):
        await callback.answer("⚠️ لا توجد رسالة فهرس منشورة لهذا القسم بعد لتثبيتها.", show_alert=True)
        return

    msg_id = int(idx_rec["message_id"])
    currently_pinned = await is_message_pinned(
        config.database_path,
        "department",
        dept_id,
        department_ch,
    )

    try:
        if currently_pinned:
            await bot.unpin_chat_message(chat_id=department_ch, message_id=msg_id)
            await set_message_pinned(
                config.database_path,
                "department",
                dept_id,
                department_ch,
                msg_id,
                is_pinned=0,
            )
            await callback.answer("تم إلغاء تثبيت فهرس القسم.")
        else:
            await bot.pin_chat_message(
                chat_id=department_ch,
                message_id=msg_id,
                disable_notification=True,
            )
            await set_message_pinned(
                config.database_path,
                "department",
                dept_id,
                department_ch,
                msg_id,
                is_pinned=1,
            )
            await callback.answer("تم تثبيت فهرس القسم بالقناة بنجاح.")
    except Exception as e:
        logger.error("Failed to pin dept: %s", e)
        await callback.answer(f"تعذر التثبيت: {e}", show_alert=True)

    departments = await db.get_departments(config.database_path)
    pinned_map = {}
    for d in departments:
        pinned_map[d["id"]] = await is_message_pinned(
            config.database_path,
            "department",
            d["id"],
            department_ch,
        )

    kb = departments_pin_keyboard(departments, pinned_map, page=page, per_page=6)
    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_reply_markup(reply_markup=kb)
        except TelegramBadRequest:
            pass


@router.callback_query(F.data.startswith("pin_list_subjs_p"))
async def cb_list_subjs_pin(callback: CallbackQuery) -> None:
    user = callback.from_user
    if not user or not is_owner(user.id):
        return

    await callback.answer()
    page_num = int(callback.data.replace("pin_list_subjs_p", "") or 1)

    subjects = await db.get_all_subjects(config.database_path) if hasattr(db, "get_all_subjects") else []
    if not subjects:
        async with db.get_db(config.database_path) as conn:
            async with conn.execute("SELECT * FROM subjects ORDER BY id DESC;") as cur:
                subjects = [dict(r) for r in await cur.fetchall()]

    if not subjects:
        await callback.answer("لا توجد مواد مسجلة بالنظام.", show_alert=True)
        return

    index_ch = getattr(config, "index_channel_id", "")
    pinned_map = {}
    for s in subjects:
        pinned_map[s["id"]] = await is_message_pinned(config.database_path, "subject", s["id"], index_ch)

    text = (
        "📚 <b>إدارة تثبيت فهارس المواد:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "اضغط على أي مادة لتبديل حالة تثبيت رسالة فهرسها في قناة الفهارس:"
    )

    kb = subjects_pin_keyboard(subjects, pinned_map, page=page_num, per_page=6)

    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("pin_tog_subj_"))
async def cb_toggle_single_subj_pin(callback: CallbackQuery, bot: Bot) -> None:
    user = callback.from_user
    if not user or not is_owner(user.id):
        return

    index_ch = getattr(config, "index_channel_id", "")
    if not index_ch:
        await callback.answer("⚠️ قناة الفهارس غير محددة بالإعدادات.", show_alert=True)
        return

    parts = callback.data.split("_")
    subj_id = int(parts[3])
    page = int(parts[4]) if len(parts) > 4 else 1

    subject = await db.get_subject_by_id(config.database_path, subj_id)
    if not subject or not subject.get("index_message_id"):
        await callback.answer("⚠️ لا توجد رسالة فهرس منشورة لهذه المادة بعد لتثبيتها.", show_alert=True)
        return

    msg_id = int(subject["index_message_id"])
    currently_pinned = await is_message_pinned(config.database_path, "subject", subj_id, index_ch)

    try:
        if currently_pinned:
            await bot.unpin_chat_message(chat_id=index_ch, message_id=msg_id)
            await set_message_pinned(config.database_path, "subject", subj_id, index_ch, msg_id, is_pinned=0)
            await callback.answer("تم إلغاء تثبيت فهرس المادة.")
        else:
            await bot.pin_chat_message(chat_id=index_ch, message_id=msg_id, disable_notification=True)
            await set_message_pinned(config.database_path, "subject", subj_id, index_ch, msg_id, is_pinned=1)
            await callback.answer("تم تثبيت فهرس المادة بالقناة بنجاح.")
    except Exception as e:
        logger.error("Failed to pin subject: %s", e)
        await callback.answer(f"تعذر التثبيت: {e}", show_alert=True)

    async with db.get_db(config.database_path) as conn:
        async with conn.execute("SELECT * FROM subjects ORDER BY id DESC;") as cur:
            subjects = [dict(r) for r in await cur.fetchall()]

    pinned_map = {}
    for s in subjects:
        pinned_map[s["id"]] = await is_message_pinned(config.database_path, "subject", s["id"], index_ch)

    kb = subjects_pin_keyboard(subjects, pinned_map, page=page, per_page=6)
    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_reply_markup(reply_markup=kb)
        except TelegramBadRequest:
            pass


@router.callback_query(F.data == "pin_bulk_all_depts")
async def cb_bulk_pin_all_departments(callback: CallbackQuery, bot: Bot) -> None:
    user = callback.from_user
    if not user or not is_owner(user.id):
        return

    department_ch = getattr(config, "main_channel_id", "")
    if not department_ch:
        await callback.answer("⚠️ القناة الرئيسية غير محددة بالإعدادات.", show_alert=True)
        return

    await callback.answer("⏳ جاري تثبيت فهارس كافة الأقسام...", show_alert=False)

    departments = await db.get_departments(config.database_path)
    pinned_count = 0

    for d in departments:
        dept_msg_tag = f"dept_{d['id']}"
        idx_rec = await db.get_index_message(config.database_path, dept_msg_tag)
        if idx_rec and idx_rec.get("message_id"):
            m_id = int(idx_rec["message_id"])
            try:
                await bot.pin_chat_message(
                    chat_id=department_ch,
                    message_id=m_id,
                    disable_notification=True,
                )
                await set_message_pinned(
                    config.database_path,
                    "department",
                    d["id"],
                    department_ch,
                    m_id,
                    is_pinned=1,
                )
                pinned_count += 1
            except Exception:
                pass

    await log_admin_action(
        admin_id=user.id,
        admin_name=user.full_name,
        action_type="تثبيت جماعي",
        details=f"تثبيت فهارس {pinned_count} قسم في القناة الرئيسية",
    )

    await callback.answer(f"✅ تم تثبيت {pinned_count} فهرس قسم بنجاح في القناة!", show_alert=True)
    await cb_pinning_hub(callback)


@router.callback_query(F.data == "pin_view_all_pinned")
async def cb_view_all_pinned_records(callback: CallbackQuery) -> None:
    user = callback.from_user
    if not user or not is_owner(user.id):
        return

    await callback.answer()
    all_pinned = await get_all_pinned_by_type(config.database_path, "all")

    if not all_pinned:
        text = "📭 <b>لا توجد أي رسائل مسجلة كمثبتة حالياً.</b>"
    else:
        text = (
            f"📑 <b>سجل الرسائل المثبتة حالياً ({len(all_pinned)}):</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━\n\n"
        )
        for p in all_pinned:
            t_type = p.get("target_type", "عام")
            t_id = p.get("target_id", 0)
            m_id = p.get("message_id", 0)
            text += f"• النوع: <code>{t_type}</code> (ID: {t_id}) | الرسالة: <code>#{m_id}</code>\n"

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="‹ رجوع لمركز التثبيت", callback_data="pin_hub")]
        ]
    )

    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")
