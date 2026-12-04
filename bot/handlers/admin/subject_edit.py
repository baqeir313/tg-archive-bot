import html
import logging
from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.exceptions import TelegramBadRequest

from config import config, is_admin, is_owner
from database import db
from database.connections import get_db
from database.pinning import is_message_pinned, set_message_pinned
from database.templates import set_subject_template, get_resolved_template
from database.message_registry import get_subject_lecture_messages
from bot.keyboards.navigation import AdminNav
from bot.keyboards.common import cancel_admin_keyboard
from bot.keyboards.subjects import (
    subject_detail_keyboard,
    subject_delete_confirm_keyboard,
    subjects_by_dept_keyboard,
)
from bot.services import index_manager, index_renderer
from bot.services.approval_services import delete_now, request_deletion

try:
    from bot.services.tracking_services import log_admin_action
except ImportError:
    try:
        from bot.handlers.admin.common import log_admin_action
    except ImportError:
        async def log_admin_action(*args, **kwargs) -> None:
            pass

logger = logging.getLogger(__name__)
router = Router(name="admin_subject_edit_router")


class SubjectEditStates(StatesGroup):
    waiting_for_name = State()
    waiting_for_symbol = State()
    waiting_for_caption = State()


@router.callback_query(AdminNav.filter(F.action == "subj_detail"))
async def cb_subject_detail(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await state.clear()
    subject_id = callback_data.subject_id
    dept_id = callback_data.dept_id

    async with get_db(config.database_path) as conn:
        async with conn.execute(
            """
            SELECT s.*, d.name AS dept_name 
            FROM subjects s 
            LEFT JOIN departments d ON s.department_id = d.id 
            WHERE s.id = ?;
            """,
            (subject_id,),
        ) as cur:
            subj = await cur.fetchone()

        if not subj:
            await callback.answer("المادة غير موجودة أو تم حذفها.", show_alert=True)
            return

        async with conn.execute(
            "SELECT COUNT(*) AS total FROM lectures WHERE subject_id = ?;",
            (subject_id,),
        ) as cur:
            row = await cur.fetchone()
            lectures_count = row["total"] if row else 0

    dept_id = subj["department_id"] or dept_id
    is_pinned = await is_message_pinned(config.database_path, "subject", subject_id)

    index_msg_id = subj["index_message_id"]
    index_status = f"منشور برقم #{index_msg_id}" if index_msg_id else "لم يتم النشر بالقناة بعد"

    text = (
        f"📚 <b>بطاقة إدارة مادة: {html.escape(subj['name'])}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• القسم الأكاديمي: <b>{html.escape(subj['dept_name'] or 'غير محدد')}</b>\n"
        f"📚 المرحلة الدراسية: <b>السنة {subj['academic_year']}</b>\n"
        f"• الكورس الدراسي: <b>الكورس {subj['course']}</b>\n"
        f"• إجمالي المحاضرات والملفات: <b>{lectures_count}</b>\n"
        f"• حالة الفهرست بالقناة: <b>{index_status}</b>\n"
        f"• حالة التثبيت: <b>{'مثبتة 📌' if is_pinned else 'غير مثبتة 📍'}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "اختر الإجراء المطلوب تطبيقه على المادة:"
    )

    kb = subject_detail_keyboard(
        subject_id=subject_id,
        dept_id=dept_id,
        is_pinned=is_pinned,
        owner=is_owner(user.id),
    )
    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")
        except TelegramBadRequest:
            pass


@router.callback_query(AdminNav.filter(F.action == "rename_subj_ask"))
async def cb_rename_subject_ask(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    subject_id = callback_data.subject_id
    dept_id = callback_data.dept_id

    async with get_db(config.database_path) as conn:
        async with conn.execute("SELECT name FROM subjects WHERE id = ?;", (subject_id,)) as cur:
            subj = await cur.fetchone()

    if not subj:
        await callback.answer("المادة غير موجودة.", show_alert=True)
        return

    await state.set_state(SubjectEditStates.waiting_for_name)
    await state.update_data(subject_id=subject_id, dept_id=dept_id)

    text = (
        f"✏️ <b>تعديل اسم المادة:</b>\n"
        f"الاسم الحالي: <b>{html.escape(subj['name'])}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "أرسل الآن الاسم الجديد للمادة عبر رسالة نصية:"
    )

    kb = cancel_admin_keyboard(action_tag="subj_detail", subject_id=subject_id, dept_id=dept_id)
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")


@router.message(SubjectEditStates.waiting_for_name, F.text)
async def msg_save_renamed_subject(message: Message, state: FSMContext, bot: Bot) -> None:
    user = message.from_user
    if not user or not is_admin(user.id):
        return

    new_name = message.text.strip()
    if not new_name:
        await message.answer("⚠️ اسم المادة لا يمكن أن يكون فارغاً.")
        return

    data = await state.get_data()
    subject_id = data.get("subject_id")
    dept_id = data.get("dept_id")

    async with get_db(config.database_path) as conn:
        async with conn.execute("SELECT name FROM subjects WHERE id = ?;", (subject_id,)) as cur:
            old_row = await cur.fetchone()
            old_name = old_row["name"] if old_row else ""

        await conn.execute("UPDATE subjects SET name = ? WHERE id = ?;", (new_name, subject_id))
        await conn.commit()

    try:
        await index_manager.update_subject_index(bot, subject_id)
        if dept_id:
            await index_manager.update_department_combined_index(bot, dept_id)
    except Exception:
        pass

    try:
        tmpl = await get_resolved_template(config.database_path, subject_id=subject_id)
        lect_records = await get_subject_lecture_messages(config.database_path, subject_id)
        dept_combined_url = await index_manager.get_department_index_url(bot, dept_id) if dept_id else None

        async with get_db(config.database_path) as conn:
            async with conn.execute("SELECT name FROM departments WHERE id = ?;", (dept_id,)) as cur:
                d_row = await cur.fetchone()
                dept_name = d_row["name"] if d_row else ""

        for rec in lect_records:
            ch_id = rec.get("channel_id")
            m_id = rec.get("message_id")
            if ch_id and m_id:
                new_caption = index_renderer.render_lecture_caption(
                    subject_name=new_name,
                    content_kind=rec.get("content_kind", "lecture"),
                    item_number=rec.get("item_number", 1),
                    dept_name=dept_name,
                    dept_index_url=dept_combined_url,
                    template=tmpl,
                    title=rec.get("title", ""),
                )
                try:
                    await bot.edit_message_caption(chat_id=ch_id, message_id=m_id, caption=new_caption, parse_mode="HTML")
                except Exception:
                    pass
    except Exception:
        pass

    await state.clear()
    await log_admin_action(
        admin_id=user.id,
        admin_name=user.full_name,
        action_type="تعديل اسم مادة",
        details=f"تغيير اسم المادة من '{old_name}' إلى '{new_name}' ومزامنة الفهارس والقناة",
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="‹ العودة لبطاقة المادة",
                    callback_data=AdminNav(action="subj_detail", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ]
        ]
    )
    await message.answer(f"✅ تم تحديث اسم المادة بنجاح إلى: <b>{html.escape(new_name)}</b> وتحديث الفهارس والمنشورات بالقناة!", reply_markup=kb, parse_mode="HTML")


@router.callback_query(AdminNav.filter(F.action == "bulk_sym_ask"))
async def cb_bulk_symbol_ask(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext) -> None:
    user = callback.from_user
    if not user or not is_owner(user.id):
        return

    subject_id = callback_data.subject_id
    dept_id = callback_data.dept_id

    await state.set_state(SubjectEditStates.waiting_for_symbol)
    await state.update_data(subject_id=subject_id, dept_id=dept_id)

    text = (
        "🎨 <b>تخصيص رمز / إيموجي جماعي للمادة:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "أرسل الرمز التعبيري الجديد ليتم اعتماده كبادئة لكافة محاضرات وفهارس هذه المادة:\n"
        "<i>(مثال: 🧪 أو 📘 أو 💻 أو 🔹)</i>"
    )

    kb = cancel_admin_keyboard(action_tag="subj_detail", subject_id=subject_id, dept_id=dept_id)
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")


@router.message(SubjectEditStates.waiting_for_symbol, F.text)
async def msg_save_bulk_symbol(message: Message, state: FSMContext, bot: Bot) -> None:
    user = message.from_user
    if not user or not is_owner(user.id):
        return

    symbol_val = message.text.strip()
    data = await state.get_data()
    subject_id = data.get("subject_id")
    dept_id = data.get("dept_id")

    async with get_db(config.database_path) as conn:
        await conn.execute("UPDATE subjects SET custom_symbol = ? WHERE id = ?;", (symbol_val, subject_id))
        await conn.execute("UPDATE lectures SET custom_symbol = ? WHERE subject_id = ?;", (symbol_val, subject_id))
        await conn.commit()

    try:
        await index_manager.update_subject_index(bot, subject_id)
        if dept_id:
            await index_manager.update_department_combined_index(bot, dept_id)
    except Exception:
        pass

    await state.clear()
    await log_admin_action(
        admin_id=user.id,
        admin_name=user.full_name,
        action_type="تخصيص رمز مادة",
        details=f"تعيين الرمز '{symbol_val}' للمادة #{subject_id} ومحاضراتها",
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="‹ العودة لبطاقة المادة",
                    callback_data=AdminNav(action="subj_detail", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ]
        ]
    )
    await message.answer(f"✅ تم تطبيق الرمز <b>{html.escape(symbol_val)}</b> بنجاح على المادة ومحاضراتها!", reply_markup=kb, parse_mode="HTML")


@router.callback_query(AdminNav.filter(F.action == "subj_caption_ask"))
async def cb_subj_caption_ask(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext) -> None:
    user = callback.from_user
    if not user or not is_owner(user.id):
        return

    subject_id = callback_data.subject_id
    dept_id = callback_data.dept_id

    await state.set_state(SubjectEditStates.waiting_for_caption)
    await state.update_data(subject_id=subject_id, dept_id=dept_id)

    text = (
        "📝 <b>تخصيص قالب كابشن المادة:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "أرسل نص القالب المخصص الذي ترغب باعتماده لملفات هذه المادة:\n\n"
        "المتغيرات المدعومة:\n"
        "• <code>{subject}</code> : اسم المادة\n"
        "• <code>{type}</code> : نوع المحتوى\n"
        "• <code>{number}</code> : تسلسل المحاضرة\n"
        "• <code>{department}</code> : اسم القسم\n"
        "• <code>{index_url}</code> : رابط الفهرست\n"
        "• <code>{title}</code> : عنوان إضافي\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>أرسل كلمة <b>افتراضي</b> لإلغاء القالب المخصص والعودة لقالب النظام.</i>"
    )

    kb = cancel_admin_keyboard(action_tag="subj_detail", subject_id=subject_id, dept_id=dept_id)
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")


@router.message(SubjectEditStates.waiting_for_caption, F.text)
async def msg_save_subj_caption(message: Message, state: FSMContext, bot: Bot) -> None:
    user = message.from_user
    if not user or not is_owner(user.id):
        return

    val = message.text.strip()
    data = await state.get_data()
    subject_id = data.get("subject_id")
    dept_id = data.get("dept_id")

    tmpl_val = "" if val == "افتراضي" else val
    await set_subject_template(config.database_path, subject_id, tmpl_val)

    await state.clear()
    await log_admin_action(
        admin_id=user.id,
        admin_name=user.full_name,
        action_type="تخصيص كابشن مادة",
        details=f"تحديث قالب كابشن المادة #{subject_id}",
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="‹ العودة لبطاقة المادة",
                    callback_data=AdminNav(action="subj_detail", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ]
        ]
    )
    status_str = "تمت استعادة القالب الافتراضي" if not tmpl_val else "تم حفظ قالب الكابشن المخصص للمادة بنجاح"
    await message.answer(f"✅ {status_str}!", reply_markup=kb, parse_mode="HTML")


@router.callback_query(AdminNav.filter(F.action == "toggle_subj_pin"))
async def cb_toggle_subject_pin(callback: CallbackQuery, callback_data: AdminNav, bot: Bot) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    subject_id = callback_data.subject_id
    dept_id = callback_data.dept_id

    index_ch = getattr(config, "index_channel_id", "")
    if not index_ch:
        await callback.answer("⚠️ قناة الفهارس غير محددة بالإعدادات.", show_alert=True)
        return

    async with get_db(config.database_path) as conn:
        async with conn.execute("SELECT index_message_id FROM subjects WHERE id = ?;", (subject_id,)) as cur:
            s_row = await cur.fetchone()
            m_id = s_row["index_message_id"] if s_row else None

    if not m_id:
        await callback.answer("⚠️ لم يتم نشر رسالة فهرس لهذه المادة بعد.", show_alert=True)
        return

    currently_pinned = await is_message_pinned(config.database_path, "subject", subject_id)

    try:
        if currently_pinned:
            await bot.unpin_chat_message(chat_id=index_ch, message_id=int(m_id))
            await set_message_pinned(config.database_path, "subject", subject_id, index_ch, int(m_id), is_pinned=0)
            await callback.answer("📍 تم إلغاء تثبيت فهرس المادة بالقناة.", show_alert=False)
        else:
            await bot.pin_chat_message(chat_id=index_ch, message_id=int(m_id), disable_notification=True)
            await set_message_pinned(config.database_path, "subject", subject_id, index_ch, int(m_id), is_pinned=1)
            await callback.answer("📌 تم تثبيت فهرس المادة في القناة بنجاح!", show_alert=False)
    except TelegramBadRequest as e:
        await callback.answer(f"تعذر تنفيذ العملية بالقناة: {e}", show_alert=True)
        return

    await cb_subject_detail(callback, callback_data, FSMContext)


@router.callback_query(AdminNav.filter(F.action == "sync_subj_idx"))
async def cb_sync_subject_index(callback: CallbackQuery, callback_data: AdminNav, bot: Bot) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    subject_id = callback_data.subject_id
    await callback.answer("⏳ جاري تحديث فهرس المادة بالقناة...", show_alert=False)

    try:
        await index_manager.update_subject_index(bot, subject_id)
        await callback.answer("✅ تم تحديث رسالة الفهرس وروابطها في القناة بنجاح!", show_alert=True)
    except Exception as e:
        await callback.answer(f"⚠️ فشل تحديث الفهرس: {e}", show_alert=True)

    await cb_subject_detail(callback, callback_data, FSMContext)


@router.callback_query(AdminNav.filter(F.action == "del_subj_ask"))
async def cb_delete_subject_ask(callback: CallbackQuery, callback_data: AdminNav) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    subject_id = callback_data.subject_id
    dept_id = callback_data.dept_id

    async with get_db(config.database_path) as conn:
        async with conn.execute("SELECT name FROM subjects WHERE id = ?;", (subject_id,)) as cur:
            row = await cur.fetchone()
            s_name = row["name"] if row else ""

        async with conn.execute("SELECT COUNT(*) AS total FROM lectures WHERE subject_id = ?;", (subject_id,)) as cur:
            l_row = await cur.fetchone()
            lect_count = l_row["total"] if l_row else 0

    if not is_owner(user.id):
        request, created = await request_deletion(
            callback.bot,
            request_type="delete_subject",
            target_id=subject_id,
            target_label=f"مادة {s_name}",
            requested_by=user.id,
            requested_name=user.full_name,
            payload={"department_id": dept_id, "files_count": int(lect_count or 0)},
        )
        status = (
            "تم رفع طلب الحذف إلى المالك، وسيتم التنفيذ فور الموافقة."
            if created
            else "يوجد طلب حذف معلّق لهذه المادة بالفعل."
        )
        if isinstance(callback.message, Message):
            await callback.message.answer(
                f"✅ {status}\nرقم الطلب: <code>{request['id']}</code>",
                parse_mode="HTML",
            )
        return

    text = (
        f"⚠️ <b>تحذير: هل أنت متأكد من حذف مادة: {html.escape(s_name)}؟</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• سيتم حذف كافة ملفاتها ومحاضراتها ({lect_count} ملف).\n"
        "• سيتم حذف الفهرست الخاص بها وتحديث فهرس القسم.\n"
        "• هذه العملية نهائية ولا يمكن التراجع عنها."
    )

    kb = subject_delete_confirm_keyboard(subject_id=subject_id, dept_id=dept_id)
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(AdminNav.filter(F.action == "del_subj_do"))
async def cb_delete_subject_do(callback: CallbackQuery, callback_data: AdminNav, bot: Bot) -> None:
    user = callback.from_user
    if not user or not is_owner(user.id):
        await callback.answer("التنفيذ متاح للمالك فقط.", show_alert=True)
        return

    subject_id = callback_data.subject_id
    dept_id = callback_data.dept_id
    async with get_db(config.database_path) as conn:
        async with conn.execute("SELECT name, index_message_id FROM subjects WHERE id = ?;", (subject_id,)) as cur:
            s_row = await cur.fetchone()
            s_name = s_row["name"] if s_row else ""

    await delete_now(bot, "delete_subject", subject_id)

    await log_admin_action(
        admin_id=user.id,
        admin_name=user.full_name,
        action_type="حذف مادة",
        details=f"حذف مادة '{s_name}' مع كافة ملفاتها ومحاضراتها",
    )

    await callback.answer(f"✅ تم حذف مادة '{s_name}' بنجاح.", show_alert=True)

    subjects = await db.get_all_subjects_for_department(config.database_path, dept_id)
    text = (
        "📚 <b>قائمة المواد الدراسية التابعة للقسم:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• إجمالي المواد المتبقية: <b>{len(subjects)}</b>\n"
        "اختر مادة لإدارتها أو أضف مادة جديدة:"
    )
    kb = subjects_by_dept_keyboard(subjects=subjects, dept_id=dept_id)
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")
