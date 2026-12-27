import html
import math
import logging
from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.exceptions import TelegramBadRequest

from config import config, is_admin, is_owner
from database import db
from bot.services import index_manager, index_renderer, main_index_manager
from bot.services.approval_services import delete_now, request_deletion

try:
    from bot.keyboards import AdminNav, cancel_admin_keyboard, YEAR_LABELS, COURSE_LABELS
except ImportError:
    from .common import AdminNav, cancel_admin_keyboard, YEAR_LABELS, COURSE_LABELS

try:
    from bot.services.tracking_services import log_admin_action
except ImportError:
    async def log_admin_action(*args, **kwargs) -> None:
        pass

try:
    from database.pinning import set_message_pinned, is_message_pinned
except ImportError:
    async def set_message_pinned(*args, **kwargs) -> bool:
        return False
    async def is_message_pinned(*args, **kwargs) -> bool:
        return False

try:
    from database.message_registry import get_subject_lecture_messages
except ImportError:
    async def get_subject_lecture_messages(*args, **kwargs) -> list:
        return []

try:
    from database.captions import upsert_caption_template, get_resolved_caption
except ImportError:
    async def upsert_caption_template(*args, **kwargs) -> bool:
        return False
    async def get_resolved_caption(*args, **kwargs) -> dict:
        return {}

logger = logging.getLogger(__name__)

router = Router(name="admin_subject_router")


class AddSubjectState(StatesGroup):
    selecting_department = State()
    selecting_year = State()
    selecting_course = State()
    entering_name = State()


class RenameSubjectState(StatesGroup):
    entering_new_name = State()


class SubjectCustomizationState(StatesGroup):
    entering_bulk_symbol = State()
    entering_caption_template = State()


def subject_departments_keyboard(departments: list[dict], page: int = 1, per_page: int = 8) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(departments) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = departments[start_idx : start_idx + per_page]

    buttons: list[list[InlineKeyboardButton]] = []
    for d in current_items:
        buttons.append([
            InlineKeyboardButton(
                text=f"🏛️ {d['name']}",
                callback_data=AdminNav(action="subjs_in_dept", dept_id=d["id"]).pack(),
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="‹ السابق",
                    callback_data=AdminNav(action="subjs", page=page - 1).pack(),
                )
            )
        nav_row.append(InlineKeyboardButton(text=f"{page} / {total_pages}", callback_data="noop"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="التالي ›",
                    callback_data=AdminNav(action="subjs", page=page + 1).pack(),
                )
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(
            text="➕ إضافة مادة جديدة",
            callback_data=AdminNav(action="pick_dept_for_subj").pack(),
        )
    ])
    buttons.append([InlineKeyboardButton(text="‹ رجوع للوحة التحكم", callback_data=AdminNav(action="panel").pack())])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def subjects_by_dept_keyboard(subjects: list[dict], dept_id: int) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = []
    for s in subjects:
        y_str = YEAR_LABELS.get(s["academic_year"], f"سنة {s['academic_year']}")
        c_str = COURSE_LABELS.get(s["course"], f"كورس {s['course']}")
        buttons.append([
            InlineKeyboardButton(
                text=f"📚 {s['name']} ({y_str} - {c_str})",
                callback_data=AdminNav(action="subj_detail", subject_id=s["id"], dept_id=dept_id).pack(),
            )
        ])
    buttons.append([
        InlineKeyboardButton(
            text="➕ إضافة مادة لهذا القسم",
            callback_data=AdminNav(action="adm_pick_dept", dept_id=dept_id).pack(),
        )
    ])
    buttons.append([
        InlineKeyboardButton(
            text="‹ رجوع لقائمة الأقسام",
            callback_data=AdminNav(action="subjs").pack(),
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def subject_detail_keyboard(subject_id: int, dept_id: int, is_pinned: bool = False, owner: bool = False) -> InlineKeyboardMarkup:
    pin_text = "📌 إلغاء تثبيت الفهرس" if is_pinned else "📌 تثبيت الفهرس بالقناة"
    rows = [
            [
                InlineKeyboardButton(
                    text="✏️ تعديل اسم المادة ومزامنة القناة",
                    callback_data=AdminNav(action="rename_subj_ask", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ],
        ]
    if owner:
        rows.extend([
            [
                InlineKeyboardButton(
                    text="🎨 تخصيص رمز جماعي لمحاضرات المادة",
                    callback_data=AdminNav(action="bulk_sym_ask", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="📝 تخصيص كابشن ملفات المادة",
                    callback_data=AdminNav(action="subj_caption_ask", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ],
        ])
    rows.extend([
            [
                InlineKeyboardButton(
                    text=pin_text,
                    callback_data=AdminNav(action="toggle_subj_pin", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="📂 استعراض وإدارة المحاضرات",
                    callback_data=AdminNav(action="pick_subj_lects", dept_id=dept_id, subject_id=subject_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔄 تحديث رسالة الفهرس بالقناة",
                    callback_data=AdminNav(action="sync_subj_idx", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="🗑️ طلب حذف مادة/شامل",
                    callback_data=AdminNav(action="del_subj_ask", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ رجوع لمواد القسم",
                    callback_data=AdminNav(action="subjs_in_dept", dept_id=dept_id).pack(),
                )
            ],
        ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def subject_years_keyboard(dept_id: int) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for y in [1, 2, 3, 4]:
        row.append(
            InlineKeyboardButton(
                text=YEAR_LABELS.get(y, f"المرحلة {y}"),
                callback_data=AdminNav(action="subj_pick_year", dept_id=dept_id, year=y).pack(),
            )
        )
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)

    buttons.append([InlineKeyboardButton(text="‹ رجوع للأقسام", callback_data=AdminNav(action="pick_dept_for_subj").pack())])
    buttons.append([InlineKeyboardButton(text="إلغاء", callback_data=AdminNav(action="panel").pack())])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def subject_courses_keyboard(dept_id: int, year: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="الكورس الأول",
                    callback_data=AdminNav(action="subj_pick_course", dept_id=dept_id, year=year, course=1).pack(),
                ),
                InlineKeyboardButton(
                    text="الكورس الثاني",
                    callback_data=AdminNav(action="subj_pick_course", dept_id=dept_id, year=year, course=2).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="‹ رجوع للمراحل",
                    callback_data=AdminNav(action="adm_pick_dept", dept_id=dept_id).pack(),
                )
            ],
            [InlineKeyboardButton(text="إلغاء", callback_data=AdminNav(action="panel").pack())],
        ]
    )


@router.callback_query(AdminNav.filter(F.action.in_({"subjs", "subjects", "manage_subjs"})))
@router.callback_query(F.data.in_({"subjs", "adm_subjs", "adm_subjects", "manage_subjs"}))
async def cb_manage_subjs_hub(callback: CallbackQuery, callback_data: AdminNav | None = None, state: FSMContext | None = None) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer()
    if state:
        await state.clear()

    departments = await db.get_departments(config.database_path)

    if not departments:
        empty_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="➕ إضافة قسم أولاً", callback_data=AdminNav(action="add_dept").pack())],
                [InlineKeyboardButton(text="‹ رجوع للوحة التحكم", callback_data=AdminNav(action="panel").pack())],
            ]
        )
        if callback.message and isinstance(callback.message, Message):
            await callback.message.edit_text(
                "⚠️ <b>لا توجد أقسام مسجلة في النظام حتى الآن.</b>\n"
                "يرجى إضافة قسم أولاً لتتمكن من إضافة وإدارة المواد الدراسية التابعة له.",
                reply_markup=empty_kb,
                parse_mode="HTML",
            )
        return

    page = 1
    if callback_data and hasattr(callback_data, "page") and callback_data.page:
        page = callback_data.page

    kb = subject_departments_keyboard(departments, page=page, per_page=8)

    text = (
        "📚 <b>إدارة المواد الدراسية:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "اختر القسم المطلوب لعرض مواده، أو تعديل أسمائها، أو إضافة مادة جديدة:"
    )

    if callback.message and isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e).lower():
                logger.error("Error editing subjects hub: %s", e)


@router.callback_query(AdminNav.filter(F.action == "subjs_in_dept"))
async def cb_subjs_in_dept(callback: CallbackQuery, callback_data: AdminNav) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        return

    await callback.answer()
    dept = await db.get_department_by_id(config.database_path, callback_data.dept_id)
    if not dept:
        await callback.answer("القسم غير موجود.", show_alert=True)
        return

    subjects = await db.get_all_subjects_for_department(config.database_path, dept["id"])

    if not subjects:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="➕ إضافة أول مادة لهذا القسم",
                        callback_data=AdminNav(action="adm_pick_dept", dept_id=dept["id"]).pack(),
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="‹ رجوع لقائمة الأقسام",
                        callback_data=AdminNav(action="subjs").pack(),
                    )
                ],
            ]
        )
        if callback.message and isinstance(callback.message, Message):
            await callback.message.edit_text(
                f"🏛️ قسم <b>{html.escape(dept['name'])}</b>\n<i>لا توجد مواد مسجلة له حتى الآن.</i>",
                reply_markup=kb,
                parse_mode="HTML",
            )
        return

    text = (
        f"🏛️ <b>مواد قسم {html.escape(dept['name'])}:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"إجمالي المواد: <b>{len(subjects)}</b>\n"
        "اضغط على أي مادة لعرض تفاصيلها وإدارتها:"
    )

    kb = subjects_by_dept_keyboard(subjects, dept["id"])

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(AdminNav.filter(F.action == "subj_detail"))
async def cb_subj_detail(callback: CallbackQuery, callback_data: AdminNav) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        return

    await callback.answer()
    subject = await db.get_subject_by_id(config.database_path, callback_data.subject_id)
    if not subject:
        await callback.answer("المادة غير موجودة أو تم حذفها.", show_alert=True)
        return

    dept = await db.get_department_by_id(config.database_path, subject["department_id"])
    dept_name = dept["name"] if dept else "غير محدد"
    lectures = await db.get_lectures_for_subject(config.database_path, subject["id"])

    index_ch = getattr(config, "index_channel_id", "")
    pinned = await is_message_pinned(config.database_path, "subject", subject["id"], index_ch)

    year_str = YEAR_LABELS.get(subject["academic_year"], f"المرحلة {subject['academic_year']}")
    course_str = COURSE_LABELS.get(subject["course"], f"كورس {subject['course']}")
    index_status = "منشور ومفعل ✅" if subject.get("index_message_id") else "غير منشور بعد ⚠️"
    pin_status = "مثبت ✅" if pinned else "غير مثبت ❌"

    text = (
        f"📚 <b>تفاصيل المادة: {html.escape(subject['name'])}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"🏛 القسم: <b>{html.escape(dept_name)}</b>\n"
        f"📚 المرحلة والكورس: <b>{year_str} — {course_str}</b>\n"
        f"• عدد الملفات المنشورة: <b>{len(lectures)}</b>\n"
        f"• حالة الفهرست بالقناة: <b>{index_status}</b>\n"
        f"• حالة التثبيت: <b>{pin_status}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━"
    )

    kb = subject_detail_keyboard(
        subject["id"],
        subject["department_id"],
        is_pinned=pinned,
        owner=is_owner(callback.from_user.id),
    )

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(AdminNav.filter(F.action == "toggle_subj_pin"))
async def cb_toggle_subj_pin(callback: CallbackQuery, callback_data: AdminNav, bot: Bot) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        return

    index_ch = getattr(config, "index_channel_id", "")
    if not index_ch:
        await callback.answer("⚠️ قناة الفهارس غير محددة في ملف الإعدادات.", show_alert=True)
        return

    subject = await db.get_subject_by_id(config.database_path, callback_data.subject_id)
    if not subject or not subject.get("index_message_id"):
        await callback.answer("⚠️ لا توجد رسالة فهرس منشورة لهذه المادة بعد لتثبيتها.", show_alert=True)
        return

    msg_id = int(subject["index_message_id"])
    currently_pinned = await is_message_pinned(config.database_path, "subject", subject["id"], index_ch)

    try:
        if currently_pinned:
            await bot.unpin_chat_message(chat_id=index_ch, message_id=msg_id)
            await set_message_pinned(config.database_path, "subject", subject["id"], index_ch, msg_id, is_pinned=0)
            await callback.answer("تم إلغاء تثبيت فهرس المادة بالقناة.")
        else:
            await bot.pin_chat_message(chat_id=index_ch, message_id=msg_id, disable_notification=True)
            await set_message_pinned(config.database_path, "subject", subject["id"], index_ch, msg_id, is_pinned=1)
            await callback.answer("تم تثبيت فهرس المادة بالقناة بنجاح.")
    except Exception as e:
        logger.error("Failed to toggle subject pin: %s", e)
        await callback.answer(f"تعذر تبديل التثبيت: {e}", show_alert=True)

    await cb_subj_detail(callback, callback_data)


@router.callback_query(AdminNav.filter(F.action == "bulk_sym_ask"))
async def cb_bulk_sym_ask(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return

    await callback.answer()
    subject = await db.get_subject_by_id(config.database_path, callback_data.subject_id)
    if not subject:
        await callback.answer("المادة غير موجودة.")
        return

    await state.set_state(SubjectCustomizationState.entering_bulk_symbol)
    await state.update_data(subject_id=subject["id"], dept_id=subject["department_id"])

    text = (
        f"🎨 <b>تخصيص رمز جماعي لمحاضرات: {html.escape(subject['name'])}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "أرسل الآن الرمز أو الإيموجي الذي تريده أن يظهر أمام كافة محاضرات هذه المادة:\n"
        "<i>(مثال: 🔹 أو 📚 أو • أو ▫️)</i>\n\n"
        "لإلغاء الرمز المخصص والعودة للافتراضي أرسل كلمة: <code>افتراضي</code>"
    )

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=text,
            reply_markup=cancel_admin_keyboard("subjs"),
            parse_mode="HTML",
        )


@router.message(SubjectCustomizationState.entering_bulk_symbol, F.text)
async def msg_save_bulk_symbol(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return

    sym_input = message.text.strip()
    data = await state.get_data()
    subject_id = data["subject_id"]
    dept_id = data["dept_id"]

    final_symbol = None if sym_input in ("افتراضي", "default", "none", "-") else sym_input

    lectures = await db.get_lectures_for_subject(config.database_path, subject_id)
    for l in lectures:
        try:
            await db.update_lecture_symbol(config.database_path, l["id"], final_symbol, scope="both")
        except Exception:
            pass

    try:
        await db.update_subject_visuals(config.database_path, subject_id, custom_symbol=final_symbol)
    except Exception:
        pass

    try:
        await index_manager.update_subject_index(bot, subject_id)
        await index_manager.update_department_combined_index(bot, dept_id)
    except Exception:
        pass

    await state.clear()
    await log_admin_action(
        message.from_user.id,
        message.from_user.full_name,
        "تخصيص رمز جماعي",
        f"مادة ID {subject_id}: رمز '{sym_input}' لـ {len(lectures)} محاضرة",
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📄 العودة لبطاقة المادة",
                    callback_data=AdminNav(action="subj_detail", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ]
        ]
    )

    await message.answer(
        f"✅ تم تطبيق الرمز الجماعي <b>'{html.escape(sym_input)}'</b> على كافة محاضرات المادة وتحديث الفهارس!",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(AdminNav.filter(F.action == "subj_caption_ask"))
async def cb_subj_caption_ask(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return

    await callback.answer()
    subject = await db.get_subject_by_id(config.database_path, callback_data.subject_id)
    if not subject:
        await callback.answer("المادة غير موجودة.")
        return

    await state.set_state(SubjectCustomizationState.entering_caption_template)
    await state.update_data(subject_id=subject["id"], dept_id=subject["department_id"])

    current_cap = await get_resolved_caption(config.database_path, subject_id=subject["id"])
    tmpl_text = current_cap.get("template_text", "")

    text = (
        f"📝 <b>تخصيص كابشن ملفات مادة: {html.escape(subject['name'])}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "أرسل قالب الكابشن الجديد الخاص بهذه المادة. المتغيرات المتاحة للاستبدال:\n"
        "• <code>{department}</code>: اسم القسم\n"
        "• <code>{subject}</code>: اسم المادة\n"
        "• <code>{stage}</code>: المرحلة الدراسية\n"
        "• <code>{course}</code>: الكورس\n"
        "• <code>{lecture_number}</code>: رقم المحاضرة\n"
        "• <code>{lecture_title}</code>: عنوان المحاضرة\n"
        "• <code>{channel}</code>: معرف القناة\n\n"
        "<b>القالب الفعّال حالياً:</b>\n"
        f"<code>{html.escape(tmpl_text)}</code>"
    )

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=text,
            reply_markup=cancel_admin_keyboard("subjs"),
            parse_mode="HTML",
        )


@router.message(SubjectCustomizationState.entering_caption_template, F.text)
async def msg_save_subj_caption(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return

    caption_tmpl = message.text.strip()
    data = await state.get_data()
    subject_id = data["subject_id"]
    dept_id = data["dept_id"]

    await upsert_caption_template(
        config.database_path,
        target_type="subject",
        target_id=subject_id,
        template_text=caption_tmpl,
    )

    await state.clear()
    await log_admin_action(
        message.from_user.id,
        message.from_user.full_name,
        "تخصيص كابشن مادة",
        f"مادة ID {subject_id}",
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📄 العودة لبطاقة المادة",
                    callback_data=AdminNav(action="subj_detail", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ]
        ]
    )

    await message.answer(
        "✅ تم حفظ وتخصيص قالب الكابشن لهذه المادة بنجاح!",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(AdminNav.filter(F.action == "rename_subj_ask"))
async def cb_rename_subj_ask(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        return

    await callback.answer()
    subject = await db.get_subject_by_id(config.database_path, callback_data.subject_id)
    if not subject:
        await callback.answer("المادة غير موجودة.", show_alert=True)
        return

    await state.set_state(RenameSubjectState.entering_new_name)
    await state.update_data(
        subject_id=subject["id"],
        old_name=subject["name"],
        dept_id=subject["department_id"],
        academic_year=subject["academic_year"],
        course=subject["course"],
    )

    cancel_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="❌ إلغاء والعودة للبطاقة",
                    callback_data=AdminNav(
                        action="subj_detail",
                        subject_id=subject["id"],
                        dept_id=subject["department_id"],
                    ).pack(),
                )
            ]
        ]
    )

    text = (
        f"✏️ <b>تعديل اسم مادة: {html.escape(subject['name'])}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "أرسل الآن الاسم الجديد الصحيح للمادة:\n"
        "<i>(مثال: Introduction to Programming)</i>\n\n"
        "💡 <b>ملاحظة فائقة الأهمية:</b>\n"
        "سيقوم البوت فوراً بتحديث الاسم في قاعدة البيانات، ورسائل فهارس القناة، و<b>تعديل كابشن جميع الملفات المنشورة سابقاً في القناة الرئيسية</b> التي تخص هذه المادة!"
    )

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=cancel_kb, parse_mode="HTML")


@router.message(RenameSubjectState.entering_new_name, F.text)
async def msg_save_renamed_subject(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return

    new_name = message.text.strip()
    data = await state.get_data()
    subject_id = data.get("subject_id")
    old_name = data.get("old_name", "")
    dept_id = data.get("dept_id")
    academic_year = data.get("academic_year")
    course = data.get("course")

    cancel_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="❌ إلغاء والعودة للبطاقة",
                    callback_data=AdminNav(action="subj_detail", subject_id=subject_id or 0, dept_id=dept_id or 0).pack(),
                )
            ]
        ]
    )

    if len(new_name) < 2 or len(new_name) > 80:
        await message.answer("⚠️ اسم المادة يجب أن يكون بين 2 و 80 حرفاً. أعد كتابة الاسم:", reply_markup=cancel_kb)
        return

    success = await db.rename_subject(config.database_path, subject_id, new_name)
    if not success:
        await message.answer(
            f"⚠️ يوجد بالفعل مادة أخرى باسم <b>'{html.escape(new_name)}'</b> في هذا القسم لنفس المرحلة والكورس.\nاختر اسماً آخر:",
            reply_markup=cancel_kb,
            parse_mode="HTML",
        )
        return

    try:
        await index_manager.update_subject_index(bot, subject_id)
    except Exception as e:
        logger.error("Failed to update subject index after rename: %s", e)

    try:
        await index_manager.update_department_combined_index(bot, dept_id)
    except Exception as e:
        logger.error("Failed to update dept combined index after rename: %s", e)

    try:
        await main_index_manager.sync_main_index(bot, force_recreate=False)
    except Exception as e:
        logger.warning("Main index sync after subject rename failed: %s", e)

    updated_posts_count = 0
    try:
        registered_lects = await get_subject_lecture_messages(config.database_path, subject_id)
        dept_combined_url = await index_manager.get_department_index_url(bot, dept_id)
        tmpl = await index_renderer.get_resolved_template(config.database_path, subject_id=subject_id)

        for rec in registered_lects:
            ch_id = rec.get("channel_id")
            m_id = rec.get("message_id")
            if not ch_id or not m_id:
                continue

            new_caption = index_renderer.render_lecture_caption(
                subject_name=new_name,
                content_kind=rec.get("content_kind", "lecture"),
                item_number=rec.get("item_number", 1),
                dept_name=data.get("dept_name", ""),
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
                updated_posts_count += 1
            except TelegramBadRequest as edit_err:
                if "message is not modified" not in str(edit_err).lower():
                    logger.warning("Could not update caption for msg %s: %s", m_id, edit_err)
            except Exception:
                pass
    except Exception as sync_err:
        logger.error("Error during backward channel captions sync: %s", sync_err)

    await log_admin_action(
        admin_id=message.from_user.id,
        admin_name=message.from_user.full_name,
        action_type="تعديل اسم مادة",
        details=f"تعديل مادة ID {subject_id}: '{old_name}' -> '{new_name}' (تحديث {updated_posts_count} منشور بالقناة)",
    )

    await state.clear()

    success_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📄 عرض بطاقة المادة",
                    callback_data=AdminNav(action="subj_detail", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ رجوع لمواد القسم",
                    callback_data=AdminNav(action="subjs_in_dept", dept_id=dept_id).pack(),
                )
            ],
            [InlineKeyboardButton(text="‹ لوحة التحكم", callback_data=AdminNav(action="panel").pack())],
        ]
    )

    await message.answer(
        f"✅ <b>تم تعديل اسم المادة بنجاح!</b>\n"
        f"• الاسم السابق: <s>{html.escape(old_name)}</s>\n"
        f"• الاسم الجديد: <b>{html.escape(new_name)}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"📢 <b>حالة القناة:</b> تم تحديث الفهارس بنجاح، وتعديل كابشن <b>{updated_posts_count}</b> منشور قديم في القناة الرئيسية.",
        reply_markup=success_kb,
        parse_mode="HTML",
    )


@router.callback_query(AdminNav.filter(F.action == "sync_subj_idx"))
async def cb_sync_subj_index(callback: CallbackQuery, callback_data: AdminNav, bot: Bot) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        return

    await callback.answer("⏳ جاري تحديث فهرس المادة بالقناة...")
    try:
        url = await index_manager.update_subject_index(bot, callback_data.subject_id)
        if url and isinstance(callback.message, Message):
            await callback.message.answer(
                f"✅ تم تحديث فهرس المادة بنجاح.\n🔗 الرابط:\n<code>{html.escape(str(url))}</code>",
                parse_mode="HTML",
            )
        elif isinstance(callback.message, Message):
            await callback.message.answer("⚠️ تم التحديث بنجاح.")
    except Exception as e:
        logger.error("Failed to sync subject index: %s", e)
        if isinstance(callback.message, Message):
            await callback.message.answer(f"⚠️ فشل تحديث الفهرس: {e}")


@router.callback_query(AdminNav.filter(F.action == "del_subj_ask"))
async def cb_del_subj_ask(callback: CallbackQuery, callback_data: AdminNav) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        return

    await callback.answer()
    subject = await db.get_subject_by_id(config.database_path, callback_data.subject_id)
    if not subject:
        await callback.answer("المادة غير موجودة.")
        return

    if not is_owner(callback.from_user.id):
        request, created = await request_deletion(
            callback.bot,
            request_type="delete_subject",
            target_id=int(subject["id"]),
            target_label=f"مادة {subject['name']}",
            requested_by=callback.from_user.id,
            requested_name=callback.from_user.full_name,
            payload={"department_id": int(subject.get("department_id") or 0)},
        )
        status = (
            "تم رفع طلب الحذف إلى المالك، وسيتم التنفيذ فور الموافقة."
            if created
            else "يوجد طلب حذف معلّق لهذه المادة بالفعل."
        )
        if callback.message:
            await callback.message.answer(
                f"✅ {status}\nرقم الطلب: <code>{html.escape(str(request['id']))}</code>",
                parse_mode="HTML",
            )
        return

    text = (
        f"⚠️ <b>تحذير: هل أنت متأكد من حذف مادة '{html.escape(subject['name'])}'؟</b>\n\n"
        "سيؤدي هذا إلى حذف المادة وكافة ملفاتها وسجلاتها من القناة وتحديث الفهارس فوراً."
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔴 نعم، تأكيد الحذف النهائي",
                    callback_data=AdminNav(
                        action="del_subj_do",
                        subject_id=subject["id"],
                        dept_id=subject["department_id"],
                    ).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ تراجع",
                    callback_data=AdminNav(
                        action="subj_detail",
                        subject_id=subject["id"],
                        dept_id=subject["department_id"],
                    ).pack(),
                )
            ],
        ]
    )

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(AdminNav.filter(F.action == "del_subj_do"))
async def cb_del_subj_do(callback: CallbackQuery, callback_data: AdminNav, bot: Bot) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        await callback.answer("التنفيذ متاح للمالك فقط.", show_alert=True)
        return

    subject = await db.get_subject_by_id(config.database_path, callback_data.subject_id)
    subj_name = subject["name"] if subject else str(callback_data.subject_id)
    dept_id = callback_data.dept_id

    await delete_now(bot, "delete_subject", callback_data.subject_id)
    await callback.answer("تم حذف المادة بنجاح.")

    await log_admin_action(
        admin_id=callback.from_user.id,
        admin_name=callback.from_user.full_name,
        action_type="حذف مادة",
        details=f"حذف مادة: {subj_name} (ID: {callback_data.subject_id})",
    )

    subjects = await db.get_all_subjects_for_department(config.database_path, dept_id)
    kb = subjects_by_dept_keyboard(subjects, dept_id)

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            f"✅ تم حذف مادة <b>'{html.escape(subj_name)}'</b> وجميع سجلاتها بنجاح وتحديث فهارس القناة.",
            reply_markup=kb,
            parse_mode="HTML",
        )


@router.callback_query(AdminNav.filter(F.action == "pick_dept_for_subj"))
async def cb_pick_dept_for_subj(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer()
    await state.clear()

    departments = await db.get_departments(config.database_path)
    if not departments:
        empty_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="➕ إضافة قسم أولاً", callback_data=AdminNav(action="add_dept").pack())],
                [InlineKeyboardButton(text="‹ رجوع للوحة التحكم", callback_data=AdminNav(action="panel").pack())],
            ]
        )
        if callback.message and isinstance(callback.message, Message):
            await callback.message.edit_text("⚠️ لا توجد أقسام مسجلة في النظام بعد. أضف قسماً أولاً.", reply_markup=empty_kb)
        return

    await state.set_state(AddSubjectState.selecting_department)
    kb = subject_departments_keyboard(departments, page=callback_data.page, per_page=8)

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            "<b>إضافة مادة دراسية جديدة:</b>\n━━━━━━━━━━━━━━━━━━━━━\nاختر القسم الأكاديمي التابعة له المادة:",
            reply_markup=kb,
            parse_mode="HTML",
        )


@router.callback_query(AdminNav.filter(F.action == "adm_pick_dept"))
async def cb_adm_pick_dept(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer()
    dept = await db.get_department_by_id(config.database_path, callback_data.dept_id)
    if not dept:
        await callback.answer("القسم المحدد غير موجود.", show_alert=True)
        return

    await state.update_data(target_dept_id=dept["id"], target_dept_name=dept["name"])
    await state.set_state(AddSubjectState.selecting_year)

    text = (
        f"القسم المحدد: <b>{html.escape(str(dept['name']))}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "اختر المرحلة الدراسية للمادة:"
    )

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=text,
            reply_markup=subject_years_keyboard(dept["id"]),
            parse_mode="HTML",
        )


@router.callback_query(AdminNav.filter(F.action == "subj_pick_year"))
async def cb_subj_pick_year(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer()
    data = await state.get_data()
    dept_id = data.get("target_dept_id") or callback_data.dept_id
    year = callback_data.year

    if not data.get("target_dept_name"):
        dept = await db.get_department_by_id(config.database_path, dept_id)
        dept_name = dept["name"] if dept else "غير محدد"
        await state.update_data(target_dept_id=dept_id, target_dept_name=dept_name)
    else:
        dept_name = data["target_dept_name"]

    await state.update_data(target_year=year)
    await state.set_state(AddSubjectState.selecting_course)

    year_str = YEAR_LABELS.get(year, f"المرحلة {year}")
    text = (
        f"القسم: <b>{html.escape(str(dept_name))}</b>\n"
        f"المرحلة: <b>{year_str}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "اختر الكورس الدراسي للمادة:"
    )

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=text,
            reply_markup=subject_courses_keyboard(dept_id, year),
            parse_mode="HTML",
        )


@router.callback_query(AdminNav.filter(F.action == "subj_pick_course"))
async def cb_subj_pick_course(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer()
    data = await state.get_data()
    dept_id = data.get("target_dept_id") or callback_data.dept_id
    year = data.get("target_year") or callback_data.year
    course = callback_data.course

    dept_name = data.get("target_dept_name")
    if not dept_name:
        dept = await db.get_department_by_id(config.database_path, dept_id)
        dept_name = dept["name"] if dept else "غير محدد"

    await state.update_data(
        target_dept_id=dept_id,
        target_dept_name=dept_name,
        target_year=year,
        target_course=course,
    )
    await state.set_state(AddSubjectState.entering_name)

    year_str = YEAR_LABELS.get(year, f"المرحلة {year}")
    course_str = COURSE_LABELS.get(course, f"الكورس {course}")

    text = (
        "<b>إدخال اسم المادة:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"🏛 القسم: <b>{html.escape(str(dept_name))}</b>\n"
        f"📚 المرحلة: <b>{year_str}</b>\n"
        f"• الفصل: <b>{course_str}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "أرسل اسم المادة الدراسية الآن بالرسائل النصية:\n"
        "<i>(مثال: هياكل البيانات أو Data Structures)</i>"
    )

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=text,
            reply_markup=cancel_admin_keyboard("panel"),
            parse_mode="HTML",
        )


@router.message(AddSubjectState.entering_name, F.text)
async def msg_save_subject(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return

    name = message.text.strip()
    if len(name) < 2 or len(name) > 80:
        await message.answer(
            "⚠️ اسم المادة يجب أن يكون بين 2 و 80 حرفاً. يرجى إعادة الإرسال:",
            reply_markup=cancel_admin_keyboard("panel"),
        )
        return

    data = await state.get_data()
    dept_id = data.get("target_dept_id")
    year = data.get("target_year")
    course = data.get("target_course")
    dept_name = data.get("target_dept_name", "")

    if not dept_id or not year or not course:
        await state.clear()
        await message.answer(
            "⚠️ حدث نقص في مسار البيانات، يرجى البدء مجدداً من لوحة التحكم.",
            reply_markup=cancel_admin_keyboard("panel"),
        )
        return

    subj_id = await db.add_subject(config.database_path, dept_id, year, course, name)
    await state.clear()

    if not subj_id:
        fail_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="➕ محاولة إضافة اسم آخر",
                        callback_data=AdminNav(action="adm_pick_dept", dept_id=dept_id).pack(),
                    )
                ],
                [InlineKeyboardButton(text="‹ العودة للوحة التحكم", callback_data=AdminNav(action="panel").pack())],
            ]
        )
        await message.answer(
            f"⚠️ المادة <b>'{html.escape(name)}'</b> مسجلة مسبقاً في هذا القسم لنفس المرحلة والكورس.",
            reply_markup=fail_kb,
            parse_mode="HTML",
        )
        return

    try:
        await index_manager.update_subject_index(bot, subj_id)
    except Exception as e:
        logger.error("Failed to update subject index after adding: %s", e)

    try:
        await index_manager.update_department_combined_index(bot, dept_id)
    except Exception as e:
        logger.error("Failed to update dept combined index after adding: %s", e)

    try:
        await main_index_manager.sync_main_index(bot, force_recreate=False)
    except Exception as e:
        logger.warning("Failed to sync main index after adding subject: %s", e)

    year_str = YEAR_LABELS.get(year, f"المرحلة {year}")
    course_str = COURSE_LABELS.get(course, f"الكورس {course}")

    await log_admin_action(
        admin_id=message.from_user.id,
        admin_name=message.from_user.full_name,
        action_type="إضافة مادة",
        details=f"{name} ({dept_name} - {year_str} - {course_str})",
    )

    success_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ إضافة مادة أخرى لهذا القسم",
                    callback_data=AdminNav(action="adm_pick_dept", dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="📚 استعراض مواد القسم",
                    callback_data=AdminNav(action="subjs_in_dept", dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ العودة للوحة التحكم",
                    callback_data=AdminNav(action="panel").pack(),
                )
            ],
        ]
    )

    success_text = (
        "✅ <b>تمت إضافة المادة وتحديث الفهارس بنجاح!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• المادة: <b>{html.escape(name)}</b>\n"
        f"🏛 القسم: <b>{html.escape(dept_name)}</b>\n"
        f"• التفاصيل: <b>{year_str} — {course_str}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>📢 تم تحديث رسائل الفهرست في القنوات فورياً.</i>"
    )

    await message.answer(
        text=success_text,
        reply_markup=success_kb,
        parse_mode="HTML",
    )
