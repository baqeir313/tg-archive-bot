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
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.exceptions import TelegramBadRequest

from config import config, is_admin
from database import db
from database.connections import get_db
from database.pinning import set_bulk_pinned_status, is_message_pinned, set_message_pinned
from database.visual_identity import apply_bulk_visuals
from database.message_registry import get_subject_lecture_messages
from database.templates import get_resolved_template
from bot.services import index_manager, index_renderer, main_index_manager, message_manager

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
router = Router(name="admin_bulk_actions_router")


class BulkActionStates(StatesGroup):
    selecting_depts = State()
    selecting_subjs = State()
    entering_bulk_symbol = State()
    entering_bulk_separator = State()


def bulk_hub_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 مزامنة كافة الفهارس بالقنوات", callback_data="ba_sync_all_indexes"),
            ],
            [
                InlineKeyboardButton(text="📌 تثبيت كافة فهارس الأقسام", callback_data="ba_pin_all_depts"),
                InlineKeyboardButton(text="📌 تثبيت كافة فهارس المواد", callback_data="ba_pin_all_subjs"),
            ],
            [
                InlineKeyboardButton(text="📍 إلغاء تثبيت فهارس الأقسام", callback_data="ba_unpin_all_depts"),
                InlineKeyboardButton(text="📍 إلغاء تثبيت فهارس المواد", callback_data="ba_unpin_all_subjs"),
            ],
            [
                InlineKeyboardButton(text="🎨 تعميم رمز / إيموجي جماعي", callback_data="ba_bulk_symbol_start"),
                InlineKeyboardButton(text="➖ تعميم فاصل جماعي", callback_data="ba_bulk_separator_start"),
            ],
            [
                InlineKeyboardButton(text="📢 تحديث كابشن رسائل القناة بأثر رجعي", callback_data="ba_mass_caption_sync"),
            ],
            [
                InlineKeyboardButton(text="‹ رجوع للوحة التحكم", callback_data=AdminNav(action="panel").pack()),
            ],
        ]
    )


def bulk_depts_selection_keyboard(
    departments: list[dict],
    selected_ids: set[int],
    page: int = 1,
    per_page: int = 6,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(departments) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = departments[start_idx : start_idx + per_page]

    buttons = []
    for d in current_items:
        check = "✓ " if d["id"] in selected_ids else "◻️ "
        buttons.append([
            InlineKeyboardButton(
                text=f"{check}{d['name']}",
                callback_data=f"ba_tgdept_{d['id']}_{page}",
            )
        ])

    if total_pages > 1:
        nav_row = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(text="‹ السابق", callback_data=f"ba_depts_p{page - 1}")
            )
        nav_row.append(InlineKeyboardButton(text=f"{page} / {total_pages}", callback_data="noop"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(text="التالي ›", callback_data=f"ba_depts_p{page + 1}")
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(
            text=f"✅ اعتماد الأقسام المحددة ({len(selected_ids)})",
            callback_data="ba_confirm_depts",
        )
    ])
    buttons.append([
        InlineKeyboardButton(text="‹ رجوع للمركز الجماعي", callback_data="ba_hub")
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


@router.callback_query(AdminNav.filter(F.action.in_({"bulk_actions", "bulk_hub"})))
@router.callback_query(F.data.in_({"adm_bulk_actions", "bulk_hub", "bulk_actions"}))
async def cb_bulk_hub(callback: CallbackQuery, state: FSMContext) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await state.clear()
    await callback.answer()

    departments = await db.get_departments(config.database_path)
    total_depts = len(departments)

    async with get_db(config.database_path) as conn:
        async with conn.execute("SELECT COUNT(*) AS total FROM subjects;") as cur:
            s_row = await cur.fetchone()
            total_subjs = s_row["total"] if s_row else 0
        async with conn.execute("SELECT COUNT(*) AS total FROM lectures;") as cur:
            l_row = await cur.fetchone()
            total_lects = l_row["total"] if l_row else 0

    text = (
        "⚡ <b>المركز الموحد للعمليات الجماعية الشاملة:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• إجمالي الأقسام الأكاديمية: <b>{total_depts}</b>\n"
        f"• إجمالي المواد الدراسية: <b>{total_subjs}</b>\n"
        f"• إجمالي المحاضرات والملفات: <b>{total_lects}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "نفّذ العمليات الكبرى والمزامنة الشاملة لكافة القنوات بضغطة زر واحدة:"
    )

    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(
                text=text,
                reply_markup=bulk_hub_keyboard(),
                parse_mode="HTML",
            )
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e).lower():
                logger.error("Error editing bulk hub: %s", e)


@router.callback_query(F.data == "ba_sync_all_indexes")
async def cb_sync_all_indexes(callback: CallbackQuery, bot: Bot) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    await callback.answer("⏳ جاري بدء المزامنة الشاملة لكافة القنوات...", show_alert=False)

    departments = await db.get_departments(config.database_path)
    synced_depts = 0
    synced_subjs = 0

    for d in departments:
        try:
            await index_manager.update_department_combined_index(bot, d["id"])
            synced_depts += 1
        except Exception:
            pass

        try:
            subjs = await db.get_all_subjects_for_department(config.database_path, d["id"])
            for s in subjs:
                await index_manager.update_subject_index(bot, s["id"])
                synced_subjs += 1
        except Exception:
            pass

    try:
        await main_index_manager.sync_main_index(bot, force_recreate=False)
    except Exception:
        pass

    await log_admin_action(
        admin_id=user.id,
        admin_name=user.full_name,
        action_type="مزامنة شاملة",
        details=f"تحديث {synced_depts} فهارس أقسام و {synced_subjs} فهارس مواد",
    )

    result_text = (
        "✅ <b>اكتملت المزامنة الشاملة بنجاح!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• فهارس الأقسام المحدثة: <b>{synced_depts}</b>\n"
        f"• فهارس المواد المحدثة: <b>{synced_subjs}</b>\n"
        "• الفهرست العام للقناة الرئيسية: <b>تم التحديث ✅</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "تم تحديث كافة الروابط والتنسيقات في القنوات بنجاح."
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="‹ رجوع للمركز الجماعي", callback_data="ba_hub")]
        ]
    )

    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=result_text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.in_({"ba_pin_all_depts", "ba_unpin_all_depts"}))
async def cb_bulk_pin_unpin_depts(callback: CallbackQuery, bot: Bot) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    index_ch = getattr(config, "index_channel_id", "")
    if not index_ch:
        await callback.answer("⚠️ قناة الفهارس غير محددة بالإعدادات.", show_alert=True)
        return

    is_pinning = bool(callback.data == "ba_pin_all_depts")
    action_label = "تثبيت" if is_pinning else "إلغاء تثبيت"

    await callback.answer(f"⏳ جاري {action_label} فهارس الأقسام...", show_alert=False)

    departments = await db.get_departments(config.database_path)
    processed_count = 0

    for d in departments:
        dept_msg_tag = f"dept_{d['id']}"
        idx_rec = await db.get_index_message(config.database_path, dept_msg_tag)
        if idx_rec and idx_rec.get("message_id"):
            m_id = int(idx_rec["message_id"])
            try:
                if is_pinning:
                    await bot.pin_chat_message(chat_id=index_ch, message_id=m_id, disable_notification=True)
                    await set_message_pinned(config.database_path, "department", d["id"], index_ch, m_id, is_pinned=1)
                else:
                    await bot.unpin_chat_message(chat_id=index_ch, message_id=m_id)
                    await set_message_pinned(config.database_path, "department", d["id"], index_ch, m_id, is_pinned=0)
                processed_count += 1
            except Exception:
                pass

    await log_admin_action(
        admin_id=user.id,
        admin_name=user.full_name,
        action_type=f"{action_label} جماعي للأقسام",
        details=f"تم {action_label} فهارس {processed_count} قسم",
    )

    await callback.answer(f"✅ تم {action_label} {processed_count} فهرس قسم بنجاح في القناة!", show_alert=True)
    await cb_bulk_hub(callback, FSMContext)


@router.callback_query(F.data.in_({"ba_pin_all_subjs", "ba_unpin_all_subjs"}))
async def cb_bulk_pin_unpin_subjs(callback: CallbackQuery, bot: Bot) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    index_ch = getattr(config, "index_channel_id", "")
    if not index_ch:
        await callback.answer("⚠️ قناة الفهارس غير محددة بالإعدادات.", show_alert=True)
        return

    is_pinning = bool(callback.data == "ba_pin_all_subjs")
    action_label = "تثبيت" if is_pinning else "إلغاء تثبيت"

    await callback.answer(f"⏳ جاري {action_label} فهارس المواد...", show_alert=False)

    async with get_db(config.database_path) as conn:
        async with conn.execute("SELECT id, index_message_id FROM subjects WHERE index_message_id IS NOT NULL;") as cur:
            subjects = [dict(r) for r in await cur.fetchall()]

    processed_count = 0
    for s in subjects:
        m_id = s.get("index_message_id")
        if m_id:
            try:
                if is_pinning:
                    await bot.pin_chat_message(chat_id=index_ch, message_id=int(m_id), disable_notification=True)
                    await set_message_pinned(config.database_path, "subject", s["id"], index_ch, int(m_id), is_pinned=1)
                else:
                    await bot.unpin_chat_message(chat_id=index_ch, message_id=int(m_id))
                    await set_message_pinned(config.database_path, "subject", s["id"], index_ch, int(m_id), is_pinned=0)
                processed_count += 1
            except Exception:
                pass

    await log_admin_action(
        admin_id=user.id,
        admin_name=user.full_name,
        action_type=f"{action_label} جماعي للمواد",
        details=f"تم {action_label} فهارس {processed_count} مادة",
    )

    await callback.answer(f"✅ تم {action_label} {processed_count} فهرس مادة بنجاح في القناة!", show_alert=True)
    await cb_bulk_hub(callback, FSMContext)


@router.callback_query(F.data == "ba_bulk_symbol_start")
async def cb_bulk_symbol_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    departments = await db.get_departments(config.database_path)
    if not departments:
        await callback.answer("لا توجد أقسام مسجلة.", show_alert=True)
        return

    await state.set_state(BulkActionStates.selecting_depts)
    await state.update_data(target_action="symbol", selected_dept_ids=[])

    text = (
        "🎨 <b>تعميم رمز أو إيموجي جماعي:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "حدد الأقسام التي ترغب في تطبيق الرمز الجديد على كافة فهارسها وموادها:"
    )

    kb = bulk_depts_selection_keyboard(departments, set(), page=1, per_page=6)
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "ba_bulk_separator_start")
async def cb_bulk_separator_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    departments = await db.get_departments(config.database_path)
    if not departments:
        await callback.answer("لا توجد أقسام مسجلة.", show_alert=True)
        return

    await state.set_state(BulkActionStates.selecting_depts)
    await state.update_data(target_action="separator", selected_dept_ids=[])

    text = (
        "➖ <b>تعميم فاصل جماعي:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "حدد الأقسام التي ترغب في توحيد الفاصل لكافة فهارسها وموادها:"
    )

    kb = bulk_depts_selection_keyboard(departments, set(), page=1, per_page=6)
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("ba_tgdept_"))
async def cb_toggle_dept_selection(callback: CallbackQuery, state: FSMContext) -> None:
    parts = callback.data.split("_")
    dept_id = int(parts[2])
    page = int(parts[3])

    data = await state.get_data()
    selected_ids = set(data.get("selected_dept_ids", []))

    if dept_id in selected_ids:
        selected_ids.remove(dept_id)
        await callback.answer("تم إلغاء التحديد")
    else:
        selected_ids.add(dept_id)
        await callback.answer("تم التحديد ✓")

    await state.update_data(selected_dept_ids=list(selected_ids))

    departments = await db.get_departments(config.database_path)
    kb = bulk_depts_selection_keyboard(departments, selected_ids, page=page, per_page=6)

    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_reply_markup(reply_markup=kb)
        except TelegramBadRequest:
            pass


@router.callback_query(F.data == "ba_confirm_depts")
async def cb_confirm_depts_for_theming(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    selected_ids = data.get("selected_dept_ids", [])

    if not selected_ids:
        await callback.answer("يرجى تحديد قسم واحد على الأقل للمتابعة.", show_alert=True)
        return

    await callback.answer()
    target_action = data.get("target_action", "symbol")

    if target_action == "symbol":
        await state.set_state(BulkActionStates.entering_bulk_symbol)
        text = (
            "🎨 <b>إدخال الرمز النقطي أو الإيموجي:</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━\n"
            "أرسل الآن الرمز أو الإيموجي المطلوب تعميمه:\n"
            "<i>(مثال: 🔹 أو ⭐ أو 💎 أو •)</i>"
        )
    else:
        await state.set_state(BulkActionStates.entering_bulk_separator)
        text = (
            "➖ <b>إدخال الفاصل الجديد:</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━\n"
            "أرسل الفاصل المطلوب تعميمه:\n"
            "<i>(مثال: ━━━━━━━━━━━━━━━━━━━━━)</i>"
        )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ إلغاء والعودة", callback_data="ba_hub")]
        ]
    )

    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")


@router.message(BulkActionStates.entering_bulk_symbol, F.text)
async def msg_apply_bulk_symbol(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return

    val = message.text.strip()
    data = await state.get_data()
    dept_ids = data.get("selected_dept_ids", [])

    await apply_bulk_visuals(config.database_path, target_type="department", target_ids=dept_ids, symbol=val)

    for did in dept_ids:
        try:
            subjs = await db.get_all_subjects_for_department(config.database_path, did)
            subj_ids = [s["id"] for s in subjs]
            await apply_bulk_visuals(config.database_path, target_type="subject", target_ids=subj_ids, symbol=val)
            await index_manager.update_department_combined_index(bot, did)
            for sid in subj_ids:
                await index_manager.update_subject_index(bot, sid)
        except Exception:
            pass

    await state.clear()
    await log_admin_action(
        admin_id=message.from_user.id,
        admin_name=message.from_user.full_name,
        action_type="تخصيص رمز جماعي",
        details=f"تطبيق رمز '{val}' على {len(dept_ids)} قسم",
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="‹ رجوع للمركز الجماعي", callback_data="ba_hub")]
        ]
    )
    await message.answer(f"✅ تم تعميم الرمز <b>{html.escape(val)}</b> على كافة الأقسام المحددة وموادها وتحديث القنوات!", reply_markup=kb, parse_mode="HTML")


@router.message(BulkActionStates.entering_bulk_separator, F.text)
async def msg_apply_bulk_separator(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return

    val = message.text.strip()
    data = await state.get_data()
    dept_ids = data.get("selected_dept_ids", [])

    await apply_bulk_visuals(config.database_path, target_type="department", target_ids=dept_ids, separator=val)

    for did in dept_ids:
        try:
            subjs = await db.get_all_subjects_for_department(config.database_path, did)
            subj_ids = [s["id"] for s in subjs]
            await apply_bulk_visuals(config.database_path, target_type="subject", target_ids=subj_ids, separator=val)
            await index_manager.update_department_combined_index(bot, did)
            for sid in subj_ids:
                await index_manager.update_subject_index(bot, sid)
        except Exception:
            pass

    await state.clear()
    await log_admin_action(
        admin_id=message.from_user.id,
        admin_name=message.from_user.full_name,
        action_type="تخصيص فاصل جماعي",
        details=f"تطبيق فاصل جديد على {len(dept_ids)} قسم",
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="‹ رجوع للمركز الجماعي", callback_data="ba_hub")]
        ]
    )
    await message.answer(f"✅ تم تعميم الفاصل الجديد على كافة الأقسام المحددة وموادها بنجاح!", reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "ba_mass_caption_sync")
async def cb_mass_caption_sync(callback: CallbackQuery, bot: Bot) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    await callback.answer("⏳ جاري فحص وتحديث كابشن المنشورات في القناة...", show_alert=False)

    departments = await db.get_departments(config.database_path)
    total_updated_messages = 0

    for d in departments:
        dept_combined_url = await index_manager.get_department_index_url(bot, d["id"])
        subjs = await db.get_all_subjects_for_department(config.database_path, d["id"])

        for s in subjs:
            tmpl = await get_resolved_template(config.database_path, subject_id=s["id"])
            lect_records = await get_subject_lecture_messages(config.database_path, s["id"])

            for rec in lect_records:
                ch_id = rec.get("channel_id")
                m_id = rec.get("message_id")
                if not ch_id or not m_id:
                    continue

                new_caption = index_renderer.render_lecture_caption(
                    subject_name=s["name"],
                    content_kind=rec.get("content_kind", "lecture"),
                    item_number=rec.get("item_number", 1),
                    dept_name=d["name"],
                    dept_index_url=dept_combined_url,
                    template=tmpl,
                    title=rec.get("title", ""),
                )

                try:
                    await bot.edit_message_caption(
                        chat_id=ch_id,
                        message_id=m_id,
                        caption=new_caption,
                        parse_mode="HTML",
                    )
                    total_updated_messages += 1
                except TelegramBadRequest as err:
                    if "message is not modified" not in str(err).lower():
                        pass
                except Exception:
                    pass

    await log_admin_action(
        admin_id=user.id,
        admin_name=user.full_name,
        action_type="تحديث كابشن جماعي",
        details=f"تعديل كابشن {total_updated_messages} منشور في القناة الرئيسية",
    )

    text = (
        "✅ <b>اكتمل تحديث كابشن المنشورات في القناة الرئيسية!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• إجمالي المنشورات التي تم تعديل كابشنها: <b>{total_updated_messages}</b> منشور\n"
        "• تمت مزامنة كافة النصوص والروابط مع القوالب النشطة حالياً."
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="‹ رجوع للمركز الجماعي", callback_data="ba_hub")]
        ]
    )

    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")