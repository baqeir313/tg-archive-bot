import logging
from bot.services import lecture_services
logger = logging.getLogger(__name__)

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
from database.message_registry import get_registered_messages
from bot.services import index_manager, index_renderer, main_index_manager, message_manager
from bot.services.approval_services import request_deletion
from bot.utils.telegram import get_content_type_label

try:
    from database.templates import get_resolved_template
except ImportError:
    async def get_resolved_template(*args, **kwargs) -> dict:
        return {}

try:
    from database.pinning import set_message_pinned, is_message_pinned
except ImportError:
    async def set_message_pinned(*args, **kwargs) -> bool:
        return False
    async def is_message_pinned(*args, **kwargs) -> bool:
        return False

from .common import (
    AdminNav,
    YEAR_LABELS,
    COURSE_LABELS,
    KIND_LABELS,
    cancel_admin_keyboard,
    log_admin_action,
)

logger = logging.getLogger(__name__)

router = Router(name="admin_lectures")


class EditLectureState(StatesGroup):
    entering_new_num = State()
    entering_new_title = State()
    entering_custom_symbol = State()
    selecting_symbol_scope = State()
    waiting_replacement_file = State()
    choosing_replace_mode = State()


async def _edit_all_lecture_captions(
    bot: Bot,
    lecture_id: int,
    caption: str,
    fallback_channel: str | int = "",
    fallback_message_id: int = 0,
) -> None:
    locations: set[tuple[str, int]] = set()
    for record in await get_registered_messages(
        config.database_path,
        "lecture",
        int(lecture_id),
    ):
        if int(record.get("message_id") or 0) > 0:
            locations.add((str(record.get("channel_id") or ""), int(record["message_id"])))
    if fallback_channel and int(fallback_message_id or 0) > 0:
        locations.add((str(fallback_channel), int(fallback_message_id)))
    for channel_id, message_id in locations:
        parsed_channel: str | int = channel_id
        if channel_id.lstrip("-").isdigit():
            parsed_channel = int(channel_id)
        await message_manager.edit_caption(
            bot,
            parsed_channel,
            message_id,
            caption,
            parse_mode="HTML",
        )


def lectures_departments_keyboard(
    departments: list[dict], page: int = 1, per_page: int = 8
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(departments) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = departments[start_idx : start_idx + per_page]

    buttons: list[list[InlineKeyboardButton]] = []
    for d in current_items:
        buttons.append([
            InlineKeyboardButton(
                text=f"🏛️ {d['name']}",
                callback_data=AdminNav(action="pick_dept_lects", dept_id=d["id"]).pack(),
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="‹ السابق",
                    callback_data=AdminNav(action="manage_hierarchy", page=page - 1).pack(),
                )
            )
        nav_row.append(InlineKeyboardButton(text=f"{page} / {total_pages}", callback_data="noop"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="التالي ›",
                    callback_data=AdminNav(action="manage_hierarchy", page=page + 1).pack(),
                )
            )
        buttons.append(nav_row)

    buttons.append([InlineKeyboardButton(text="‹ رجوع للوحة التحكم", callback_data=AdminNav(action="panel").pack())])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def lectures_subjects_keyboard(
    subjects: list[dict], dept_id: int, page: int = 1, per_page: int = 8
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(subjects) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = subjects[start_idx : start_idx + per_page]

    buttons: list[list[InlineKeyboardButton]] = []
    for s in current_items:
        year_val = s.get("academic_year", 1)
        course_val = s.get("course", 1)
        year_str = YEAR_LABELS.get(year_val, f"المرحلة {year_val}")
        course_str = COURSE_LABELS.get(course_val, f"كورس {course_val}")
        buttons.append([
            InlineKeyboardButton(
                text=f"📚 {s['name']} ({year_str} - {course_str})",
                callback_data=AdminNav(
                    action="pick_subj_lects",
                    dept_id=dept_id,
                    subject_id=s["id"],
                ).pack(),
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="‹ السابق",
                    callback_data=AdminNav(
                        action="pick_dept_lects",
                        dept_id=dept_id,
                        page=page - 1,
                    ).pack(),
                )
            )
        nav_row.append(InlineKeyboardButton(text=f"{page} / {total_pages}", callback_data="noop"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="التالي ›",
                    callback_data=AdminNav(
                        action="pick_dept_lects",
                        dept_id=dept_id,
                        page=page + 1,
                    ).pack(),
                )
            )
        buttons.append(nav_row)

    buttons.append([InlineKeyboardButton(text="‹ رجوع للأقسام", callback_data=AdminNav(action="manage_hierarchy").pack())])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def lectures_list_keyboard(
    lectures: list[dict],
    dept_id: int,
    subject_id: int,
    page: int = 1,
    per_page: int = 8,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(lectures) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = lectures[start_idx : start_idx + per_page]

    buttons: list[list[InlineKeyboardButton]] = []
    for l in current_items:
        kind = l["content_kind"]
        prefix = "Lec" if kind == "lecture" else "Lab" if kind == "lab" else "ملخص مختبر" if kind == "lab_summary" else "ملخص" if kind == "summary" else "دليل"
        item_label = f"📄 {prefix} #{l['item_number']}" if kind != "guide" else f"📄 {prefix}"
        if l.get("title"):
            item_label += f" - {l['title'][:20]}"
        if l.get("custom_symbol"):
            item_label = f"{l['custom_symbol']} {item_label}"
        buttons.append([
            InlineKeyboardButton(
                text=item_label,
                callback_data=AdminNav(action="lect_detail", lecture_id=l["id"]).pack(),
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="‹ السابق",
                    callback_data=AdminNav(
                        action="pick_subj_lects",
                        dept_id=dept_id,
                        subject_id=subject_id,
                        page=page - 1,
                    ).pack(),
                )
            )
        nav_row.append(InlineKeyboardButton(text=f"{page} / {total_pages}", callback_data="noop"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="التالي ›",
                    callback_data=AdminNav(
                        action="pick_subj_lects",
                        dept_id=dept_id,
                        subject_id=subject_id,
                        page=page + 1,
                    ).pack(),
                )
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(
            text="‹ رجوع للمواد",
            callback_data=AdminNav(action="pick_dept_lects", dept_id=dept_id).pack(),
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def lecture_detail_keyboard(
    lecture_id: int,
    dept_id: int,
    subject_id: int,
    post_url: str,
    has_custom_symbol: bool = False,
    is_pinned: bool = False,
    owner: bool = False,
) -> InlineKeyboardMarkup:
    buttons = []
    if post_url:
        buttons.append([InlineKeyboardButton(text="🔗 فتح المنشور في القناة", url=post_url)])

    row_custom = [
        InlineKeyboardButton(
            text="🎨 تخصيص الرمز (Emoji)",
            callback_data=AdminNav(action="edit_sym", lecture_id=lecture_id).pack(),
        )
    ]
    if has_custom_symbol:
        row_custom.append(
            InlineKeyboardButton(
                text="🔄 إعادة الرمز للافتراضي",
                callback_data=AdminNav(action="reset_sym", lecture_id=lecture_id).pack(),
            )
        )
    if owner:
        buttons.append(row_custom)

    pin_label = "📌 إلغاء تثبيت المنشور" if is_pinned else "📌 تثبيت المنشور بالقناة"

    buttons.extend([
        [
            InlineKeyboardButton(
                text="✏️ تعديل عنوان/اسم الملف",
                callback_data=AdminNav(action="edit_title", lecture_id=lecture_id).pack(),
            ),
            InlineKeyboardButton(
                text="🔢 تعديل الرقم",
                callback_data=AdminNav(action="edit_num", lecture_id=lecture_id).pack(),
            ),
        ],
        [
            InlineKeyboardButton(
                text="🔄 استبدال الملف",
                callback_data=AdminNav(action="replace_lect", lecture_id=lecture_id).pack(),
            )
        ],
        [
            InlineKeyboardButton(
                text=pin_label,
                callback_data=AdminNav(action="toggle_lect_pin", lecture_id=lecture_id).pack(),
            )
        ],
        [
            InlineKeyboardButton(
                text="🗑️ طلب حذف الملف",
                callback_data=AdminNav(action="del_ask", lecture_id=lecture_id).pack(),
            )
        ],
        [
            InlineKeyboardButton(
                text="‹ رجوع لقائمة الملفات",
                callback_data=AdminNav(
                    action="pick_subj_lects",
                    dept_id=dept_id,
                    subject_id=subject_id,
                ).pack(),
            )
        ],
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def symbol_selection_keyboard(lecture_id: int) -> InlineKeyboardMarkup:
    quick_emojis = ["⭐", "🔥", "📌", "⚡", "⚠️", "💡"]
    emoji_row = [
        InlineKeyboardButton(text=em, callback_data=f"set_sym_val:{lecture_id}:{em}")
        for em in quick_emojis
    ]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            emoji_row,
            [
                InlineKeyboardButton(
                    text="❌ إلغاء والعودة للبطاقة",
                    callback_data=AdminNav(action="lect_detail", lecture_id=lecture_id).pack(),
                )
            ],
        ]
    )


def symbol_scope_keyboard(lecture_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📑 في الفهرست فقط", callback_data=f"set_scope_val:{lecture_id}:index"),
                InlineKeyboardButton(text="📢 في كابشن القناة فقط", callback_data=f"set_scope_val:{lecture_id}:caption"),
            ],
            [
                InlineKeyboardButton(text="✨ في الفهرست وكابشن القناة معاً", callback_data=f"set_scope_val:{lecture_id}:both"),
            ],
            [
                InlineKeyboardButton(
                    text="❌ إلغاء",
                    callback_data=AdminNav(action="lect_detail", lecture_id=lecture_id).pack(),
                )
            ],
        ]
    )


@router.callback_query(AdminNav.filter(F.action.in_({"manage_hierarchy", "manage_lectures", "lectures"})))
async def cb_manage_hierarchy(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext) -> None:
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
            await callback.message.edit_text("لا توجد أقسام مسجلة في النظام بعد.", reply_markup=empty_kb)
        return

    kb = lectures_departments_keyboard(departments, page=callback_data.page, per_page=8)

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            "🗂️ <b>إدارة الملفات والمحاضرات المنشورة:</b>\n━━━━━━━━━━━━━━━━━━━━━\nاختر القسم المطلوب لإدارة ملفاته ومواده:",
            reply_markup=kb,
            parse_mode="HTML",
        )


@router.callback_query(AdminNav.filter(F.action == "pick_dept_lects"))
async def cb_manage_pick_dept(callback: CallbackQuery, callback_data: AdminNav) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer()
    dept = await db.get_department_by_id(config.database_path, callback_data.dept_id)
    if not dept:
        await callback.answer("القسم المحدد غير موجود.", show_alert=True)
        return

    subjects = await db.get_all_subjects_for_department(config.database_path, callback_data.dept_id)
    if not subjects:
        empty_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="➕ إضافة مادة لهذا القسم",
                        callback_data=AdminNav(action="pick_dept_for_subj", dept_id=dept["id"]).pack(),
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="‹ رجوع للأقسام",
                        callback_data=AdminNav(action="manage_hierarchy").pack(),
                    )
                ],
            ]
        )
        if callback.message and isinstance(callback.message, Message):
            await callback.message.edit_text(
                f"🏛️ قسم: <b>{html.escape(dept['name'])}</b>\nلا توجد مواد دراسية مسجلة له حتى الآن.",
                reply_markup=empty_kb,
                parse_mode="HTML",
            )
        return

    kb = lectures_subjects_keyboard(subjects, dept["id"], page=callback_data.page, per_page=8)

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            f"🏛️ قسم: <b>{html.escape(dept['name'])}</b>\n━━━━━━━━━━━━━━━━━━━━━\nاختر المادة الدراسية لعرض وإدارة ملفاتها:",
            reply_markup=kb,
            parse_mode="HTML",
        )


@router.callback_query(AdminNav.filter(F.action == "pick_subj_lects"))
async def cb_manage_pick_subject(callback: CallbackQuery, callback_data: AdminNav) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer()
    subject = await db.get_subject_by_id(config.database_path, callback_data.subject_id)
    if not subject:
        await callback.answer("المادة المحددة غير موجودة.", show_alert=True)
        return

    lectures = await db.get_lectures_for_subject(config.database_path, callback_data.subject_id)
    if not lectures:
        empty_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="‹ رجوع للمواد",
                        callback_data=AdminNav(
                            action="pick_dept_lects",
                            dept_id=subject["department_id"],
                        ).pack(),
                    )
                ]
            ]
        )
        if callback.message and isinstance(callback.message, Message):
            await callback.message.edit_text(
                f"📚 مادة: <b>{html.escape(subject['name'])}</b>\n━━━━━━━━━━━━━━━━━━━━━\n<i>لا توجد ملفات أو محاضرات منشورة لهذه المادة بعد.</i>",
                reply_markup=empty_kb,
                parse_mode="HTML",
            )
        return

    kb = lectures_list_keyboard(
        lectures=lectures,
        dept_id=subject["department_id"],
        subject_id=subject["id"],
        page=callback_data.page,
        per_page=8,
    )

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            f"📚 مادة: <b>{html.escape(subject['name'])}</b>\n"
            f"إجمالي الملفات المنشورة: <b>{len(lectures)}</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━\n"
            "اختر الملف المطلوب لإدارته:",
            reply_markup=kb,
            parse_mode="HTML",
        )


@router.callback_query(AdminNav.filter(F.action == "lect_detail"))
async def cb_manage_lecture_detail(callback: CallbackQuery, callback_data: AdminNav) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer()
    lecture = await db.get_lecture_by_id(config.database_path, callback_data.lecture_id)
    if not lecture:
        await callback.answer("الملف غير متوفر أو تم حذفه مسبقاً.", show_alert=True)
        return

    lecture_channel = lecture.get("channel_id") or getattr(config, "index_channel_id", "")
    pinned = await is_message_pinned(
        config.database_path,
        "lecture",
        lecture["id"],
        lecture_channel,
    )

    kind_label = KIND_LABELS.get(lecture["content_kind"], lecture["content_kind"])
    year_str = YEAR_LABELS.get(lecture.get("academic_year", 1), f"المرحلة {lecture.get('academic_year', 1)}")
    course_str = COURSE_LABELS.get(lecture.get("course", 1), f"الكورس {lecture.get('course', 1)}")
    num_str = f"#{lecture['item_number']}" if lecture["content_kind"] != "guide" else "دليل كامل"

    custom_sym = lecture.get("custom_symbol")
    sym_scope = lecture.get("symbol_scope", "both")
    scope_text = "الفهرست والكابشن" if sym_scope == "both" else "الفهرست فقط" if sym_scope == "index" else "كابشن القناة فقط"
    symbol_display = f"{custom_sym} (نطاقه: {scope_text})" if custom_sym else "الرمز الافتراضي للمادة (-)"

    title_display = lecture.get("title") or "بدون عنوان مخصص"

    text = (
        "📄 <b>بطاقة تفاصيل الملف:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"🏛 القسم: <b>{html.escape(str(lecture.get('department_name', '')))}</b>\n"
        f"• المادة: <b>{html.escape(str(lecture.get('subject_name', '')))}</b>\n"
        f"📚 المرحلة والكورس: <b>{year_str} - {course_str}</b>\n"
        f"• التصنيف: <b>{kind_label}</b>\n"
        f"• الرقم: <b>{num_str}</b>\n"
        f"• العنوان: <b>{html.escape(title_display)}</b>\n"
    )
    if is_owner(callback.from_user.id):
        text += (
            f"• الرمز المميز: <b>{symbol_display}</b>\n"
            f"• حالة التثبيت: <b>{'مثبت بالقناة ✅' if pinned else 'غير مثبت ❌'}</b>\n"
        )
    text += (
        f"• نوع المحتوى: <b>{get_content_type_label(lecture.get('content_type', 'document'))}</b>\n"
        f"• المعرف بالقناة: <code>{lecture.get('message_id', 'يدوي/أرشيفي')}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━"
    )

    kb = lecture_detail_keyboard(
        lecture_id=lecture["id"],
        dept_id=lecture["department_id"],
        subject_id=lecture["subject_id"],
        post_url=lecture.get("post_url", ""),
        has_custom_symbol=bool(custom_sym),
        is_pinned=pinned,
        owner=is_owner(callback.from_user.id),
    )

    if callback.message and isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(
                text=text,
                reply_markup=kb,
                parse_mode="HTML",
                disable_web_page_preview=False,
            )
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e).lower():
                logger.error("Failed to render lecture detail: %s", e)


@router.callback_query(AdminNav.filter(F.action == "toggle_lect_pin"))
async def cb_toggle_lect_pin(callback: CallbackQuery, callback_data: AdminNav, bot: Bot) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        return

    lecture = await db.get_lecture_by_id(config.database_path, callback_data.lecture_id)
    if not lecture or not lecture.get("message_id"):
        await callback.answer("⚠️ المنشور غير مسجل برقم رسالة صالح في القناة لتثبيته.", show_alert=True)
        return

    target_ch = lecture.get("channel_id") or getattr(config, "index_channel_id", "")
    if not target_ch:
        await callback.answer("⚠️ قناة المكتبة غير محددة في الإعدادات.", show_alert=True)
        return

    msg_id = int(lecture["message_id"])
    currently_pinned = await is_message_pinned(config.database_path, "lecture", lecture["id"], target_ch)

    try:
        if currently_pinned:
            await bot.unpin_chat_message(chat_id=target_ch, message_id=msg_id)
            await set_message_pinned(config.database_path, "lecture", lecture["id"], target_ch, msg_id, is_pinned=0)
            await callback.answer("تم إلغاء تثبيت المنشور من القناة.")
        else:
            await bot.pin_chat_message(chat_id=target_ch, message_id=msg_id, disable_notification=True)
            await set_message_pinned(config.database_path, "lecture", lecture["id"], target_ch, msg_id, is_pinned=1)
            await callback.answer("تم تثبيت المنشور في القناة بنجاح.")
    except Exception as e:
        logger.error("Failed to toggle lecture pin: %s", e)
        await callback.answer(f"تعذر تبديل التثبيت: {e}", show_alert=True)

    await cb_manage_lecture_detail(callback, callback_data)


@router.callback_query(AdminNav.filter(F.action == "edit_title"))
async def cb_edit_lecture_title_prompt(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        return

    await callback.answer()
    lecture = await db.get_lecture_by_id(config.database_path, callback_data.lecture_id)
    if not lecture:
        await callback.answer("الملف غير متوفر.", show_alert=True)
        return

    await state.set_state(EditLectureState.entering_new_title)
    await state.update_data(
        lecture_id=lecture["id"],
        subject_id=lecture["subject_id"],
        department_id=lecture["department_id"],
        content_kind=lecture["content_kind"],
        item_number=lecture["item_number"],
        subject_name=lecture["subject_name"],
        department_name=lecture["department_name"],
        message_id=lecture.get("message_id"),
        channel_id=lecture.get("channel_id"),
    )

    text = (
        f"✏️ <b>تعديل عنوان ملف #{lecture['item_number']} ({html.escape(lecture['subject_name'])}):</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"العنوان الحالي: <b>{html.escape(lecture.get('title') or 'بدون عنوان')}</b>\n\n"
        "أرسل الآن العنوان الجديد للملف:\n"
        "<i>(مثال: Array Operations & Pointers أو Lec 1 - النسخة القديمة)</i>\n\n"
        "لحذف العنوان تماماً أرسل كلمة: <code>مسح</code>"
    )

    cancel_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="❌ إلغاء والعودة للبطاقة",
                    callback_data=AdminNav(action="lect_detail", lecture_id=lecture["id"]).pack(),
                )
            ]
        ]
    )

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=cancel_kb, parse_mode="HTML")


@router.message(EditLectureState.entering_new_title, F.text)
async def msg_save_new_lecture_title(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return

    text_input = (message.text or "").strip()
    data = await state.get_data()
    lecture_id = data.get("lecture_id")

    final_title = "" if text_input in ("مسح", "حذف", "none", "clear") else text_input

    try:
        await db.update_lecture_title(config.database_path, lecture_id, final_title)
    except Exception:
        async with db.get_db(config.database_path) as conn:
            await conn.execute("UPDATE lectures SET title = ? WHERE id = ?;", (final_title, lecture_id))
            await conn.commit()

    subject_id = data["subject_id"]
    dept_id = data["department_id"]

    try:
        await index_manager.update_subject_index(bot, subject_id)
        await index_manager.update_department_combined_index(bot, dept_id)
    except Exception as e:
        logger.error("Failed to update index after title edit: %s", e)

    if data.get("message_id"):
        lecture = await db.get_lecture_by_id(config.database_path, lecture_id)
        dept_combined_url = await index_manager.get_department_index_url(bot, dept_id)
        tmpl = await get_resolved_template(config.database_path, subject_id=subject_id)

        new_caption = index_renderer.render_lecture_caption(
            subject_name=data["subject_name"],
            content_kind=data["content_kind"],
            item_number=data["item_number"],
            dept_name=data["department_name"],
            dept_index_url=dept_combined_url,
            template=tmpl,
            title=final_title,
            custom_symbol=lecture.get("custom_symbol") if lecture else None,
            symbol_scope=lecture.get("symbol_scope", "both") if lecture else "both",
        )
        await _edit_all_lecture_captions(
            bot,
            lecture_id,
            new_caption,
            fallback_channel=data.get("channel_id") or config.index_channel_id,
            fallback_message_id=int(data.get("message_id") or 0),
        )

    await log_admin_action(
        admin_id=message.from_user.id,
        admin_name=message.from_user.full_name,
        action_type="تعديل عنوان ملف",
        details=f"{data['subject_name']} / #{data['item_number']} -> '{final_title}'",
    )

    await state.clear()

    success_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📄 عرض بطاقة الملف",
                    callback_data=AdminNav(action="lect_detail", lecture_id=lecture_id).pack(),
                )
            ]
        ]
    )

    await message.answer(
        f"✅ تم تحديث عنوان الملف بنجاح إلى: <b>'{html.escape(final_title or 'بدون عنوان')}'</b> وتحديث الكابشن والفهارس!",
        reply_markup=success_kb,
        parse_mode="HTML",
    )


@router.callback_query(AdminNav.filter(F.action == "edit_sym"))
async def cb_edit_sym_prompt(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return

    await callback.answer()
    lecture = await db.get_lecture_by_id(config.database_path, callback_data.lecture_id)
    if not lecture:
        await callback.answer("الملف غير متوفر.", show_alert=True)
        return

    await state.set_state(EditLectureState.entering_custom_symbol)
    await state.update_data(lecture_id=lecture["id"])

    text = (
        f"🎨 <b>تخصيص رمز لمحاضرة #{lecture['item_number']} ({html.escape(lecture['subject_name'])}):</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "اختر أحد الرموز السريعة أدناه، أو أرسل الإيموجي/الرمز الذي تريده بالرسائل النصية:\n"
        "<i>(مثال: ⭐ أو 🔥 أو 📌 أو 💡)</i>"
    )

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=text,
            reply_markup=symbol_selection_keyboard(lecture["id"]),
            parse_mode="HTML",
        )


@router.callback_query(F.data.startswith("set_sym_val:"))
async def cb_pick_sym_val(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        await callback.answer("هذا الإجراء متاح للمالك فقط.", show_alert=True)
        return
    parts = callback.data.split(":")
    lecture_id = int(parts[1])
    chosen_symbol = parts[2]

    await callback.answer()
    await state.set_state(EditLectureState.selecting_symbol_scope)
    await state.update_data(lecture_id=lecture_id, chosen_symbol=chosen_symbol)

    text = (
        f"الرمز المختار: <b>{chosen_symbol}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "أين تريد تطبيق هذا الرمز؟\n\n"
        "• <b>في الفهرست فقط:</b> يظهر الرمز في رسالة فهرس المادة بالقناة الفرعية.\n"
        "• <b>في كابشن القناة فقط:</b> يظهر في منشور الملف بالقناة الرئيسية.\n"
        "• <b>في الاثنين معاً:</b> يطبق على الفهرست والمنشور فوراً."
    )

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=text,
            reply_markup=symbol_scope_keyboard(lecture_id),
            parse_mode="HTML",
        )


@router.message(EditLectureState.entering_custom_symbol, F.text)
async def msg_save_custom_symbol_text(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return

    sym = message.text.strip()
    if len(sym) > 10:
        await message.answer("⚠️ يرجى إرسال رمز أو إيموجي قصير (حتى 10 خانات كحد أقصى):")
        return

    data = await state.get_data()
    lecture_id = data.get("lecture_id")

    await state.set_state(EditLectureState.selecting_symbol_scope)
    await state.update_data(chosen_symbol=sym)

    text = (
        f"الرمز المختار: <b>{sym}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "أين تريد تطبيق هذا الرمز؟"
    )

    await message.answer(
        text=text,
        reply_markup=symbol_scope_keyboard(lecture_id),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("set_scope_val:"))
async def cb_save_symbol_scope(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        await callback.answer("هذا الإجراء متاح للمالك فقط.", show_alert=True)
        return
    parts = callback.data.split(":")
    lecture_id = int(parts[1])
    scope = parts[2]

    data = await state.get_data()
    chosen_symbol = data.get("chosen_symbol", "⭐")

    await callback.answer("⏳ جاري تطبيق الرمز وتحديث القنوات...")

    await db.update_lecture_symbol(config.database_path, lecture_id, chosen_symbol, scope=scope)
    lecture = await db.get_lecture_by_id(config.database_path, lecture_id)

    if lecture:
        try:
            await index_manager.update_subject_index(bot, lecture["subject_id"])
        except Exception as e:
            logger.error("Failed to update index after setting symbol: %s", e)

        if scope in ("caption", "both") and lecture.get("message_id"):
            dept_combined_url = await index_manager.get_department_index_url(bot, lecture["department_id"])
            tmpl = await get_resolved_template(config.database_path, subject_id=lecture["subject_id"])
            new_caption = index_renderer.render_lecture_caption(
                subject_name=lecture["subject_name"],
                content_kind=lecture["content_kind"],
                item_number=lecture["item_number"],
                dept_name=lecture["department_name"],
                dept_index_url=dept_combined_url,
                template=tmpl,
                title=lecture.get("title", ""),
                custom_symbol=chosen_symbol,
                symbol_scope=scope,
            )
            await _edit_all_lecture_captions(
                bot,
                lecture_id,
                new_caption,
                fallback_channel=lecture.get("channel_id") or config.index_channel_id,
                fallback_message_id=int(lecture.get("message_id") or 0),
            )

    await state.clear()
    callback_data = AdminNav(action="lect_detail", lecture_id=lecture_id)
    await cb_manage_lecture_detail(callback, callback_data)


@router.callback_query(AdminNav.filter(F.action == "reset_sym"))
async def cb_reset_lecture_symbol(callback: CallbackQuery, callback_data: AdminNav, bot: Bot) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return

    await callback.answer("⏳ جاري إعادة الرمز للافتراضي...")
    lecture_id = callback_data.lecture_id

    await db.reset_lecture_symbol(config.database_path, lecture_id)
    lecture = await db.get_lecture_by_id(config.database_path, lecture_id)

    if lecture:
        try:
            await index_manager.update_subject_index(bot, lecture["subject_id"])
        except Exception as e:
            logger.error("Failed to update index after resetting symbol: %s", e)

        if lecture.get("message_id"):
            dept_combined_url = await index_manager.get_department_index_url(bot, lecture["department_id"])
            tmpl = await get_resolved_template(config.database_path, subject_id=lecture["subject_id"])
            new_caption = index_renderer.render_lecture_caption(
                subject_name=lecture["subject_name"],
                content_kind=lecture["content_kind"],
                item_number=lecture["item_number"],
                dept_name=lecture["department_name"],
                dept_index_url=dept_combined_url,
                template=tmpl,
                title=lecture.get("title", ""),
                custom_symbol=None,
            )
            await _edit_all_lecture_captions(
                bot,
                lecture_id,
                new_caption,
                fallback_channel=lecture.get("channel_id") or config.index_channel_id,
                fallback_message_id=int(lecture.get("message_id") or 0),
            )

    await cb_manage_lecture_detail(callback, callback_data)


@router.callback_query(AdminNav.filter(F.action == "del_ask"))
async def cb_delete_lecture_prompt(callback: CallbackQuery, callback_data: AdminNav) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer()
    lecture = await db.get_lecture_by_id(config.database_path, callback_data.lecture_id)
    if not lecture:
        await callback.answer("الملف غير متوفر.", show_alert=True)
        return

    if not is_owner(callback.from_user.id):
        request, created = await request_deletion(
            callback.bot,
            request_type="delete_lecture",
            target_id=int(lecture["id"]),
            target_label=(
                f"{lecture.get('subject_name') or 'مادة'} / "
                f"{lecture.get('content_kind') or 'ملف'} #{lecture.get('item_number') or ''}"
            ),
            requested_by=callback.from_user.id,
            requested_name=callback.from_user.full_name,
        )
        status = (
            "تم رفع طلب الحذف إلى المالك، وسيتم التنفيذ فور الموافقة."
            if created
            else "يوجد طلب حذف معلّق لهذا الملف بالفعل."
        )
        if callback.message:
            await callback.message.answer(
                f"✅ {status}\nرقم الطلب: <code>{request['id']}</code>",
                parse_mode="HTML",
            )
        return

    kind_label = KIND_LABELS.get(lecture["content_kind"], lecture["content_kind"])
    num_str = f"#{lecture['item_number']}" if lecture["content_kind"] != "guide" else ""

    text = (
        "⚠️ <b>تأكيد حذف الملف:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• المادة: <b>{html.escape(str(lecture['subject_name']))}</b>\n"
        f"• الملف: <b>{kind_label} {num_str}</b>\n\n"
        "<b>تنبيه أمان:</b> سيتم فك تثبيت وحذف المنشور من القناة الرئيسية وتحديث رسائل الفهرست الخاصة بالقسم والمادة فوراً.\n\n"
        "هل أنت متأكد من الحذف النهائي؟"
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🗑️ نعم، حذف نهائي الآن",
                    callback_data=AdminNav(action="del_confirm", lecture_id=lecture["id"]).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ تراجع وإلغاء",
                    callback_data=AdminNav(action="lect_detail", lecture_id=lecture["id"]).pack(),
                )
            ],
        ]
    )

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(AdminNav.filter(F.action == "del_confirm"))
async def cb_delete_lecture_confirm(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext, bot: Bot = None) -> None:
    if hasattr(config, "admin_ids") and config.admin_ids and callback.from_user.id not in config.admin_ids:
        await callback.answer("⚠️ ليس لديك صلاحية تنفيذ هذا الإجراء.", show_alert=True)
        return

    lecture_id = int(callback_data.lecture_id or 0)
    target_subj_id = int(callback_data.subject_id or 0)
    dept_id = int(callback_data.dept_id or 0)
    page_num = max(int(callback_data.page or 1), 1)

    chan_id, msg_id = None, None
    the_bot = bot or callback.bot

    # 1. استخراج بيانات المادة والقناة قبل الحذف لضمان الوجهة
    try:
        import aiosqlite
        async with aiosqlite.connect(config.database_path) as conn:
            conn.row_factory = aiosqlite.Row
            if lecture_id:
                async with conn.execute("SELECT * FROM lectures WHERE id = ?", (lecture_id,)) as cur:
                    r = await cur.fetchone()
                    if r:
                        if not target_subj_id and r["subject_id"]:
                            target_subj_id = int(r["subject_id"])
                        chan_id = r["channel_id"]
                        msg_id = r["message_id"]

            if target_subj_id:
                async with conn.execute("SELECT department_id FROM subjects WHERE id = ?", (target_subj_id,)) as cur:
                    sr = await cur.fetchone()
                    if sr and sr["department_id"]:
                        dept_id = int(sr["department_id"])
    except Exception as e:
        logger.warning(f"Pre-delete context error: {e}")

    # 2. تنفيذ الحذف الذري من قاعدة البيانات
    from bot.services import lecture_services
    deleted = await lecture_services.delete_lecture(
        db_path=config.database_path,
        lecture_id=lecture_id,
        admin_id=callback.from_user.id,
        bot=the_bot
    )

    # 3. حذف رسالة الملف من القناة إن وجدت
    if chan_id and msg_id:
        try:
            await the_bot.delete_message(chat_id=int(chan_id), message_id=int(msg_id))
        except Exception:
            pass

    # 4. تحديث فهارس القناة تلقائياً
    try:
        if target_subj_id:
            await index_manager.update_subject_index(the_bot, target_subj_id)
        if dept_id:
            await index_manager.update_department_combined_index(the_bot, dept_id)
    except Exception:
        pass

    await callback.answer("✅ تم حذف الملف وتحديث القناة بنجاح.", show_alert=False)

    # 5. البقاء في نفس المادة عبر استدعاء pick_subj_lects
    if target_subj_id:
        copy_fn = getattr(callback_data, "model_copy", None) or getattr(callback_data, "copy")
        new_nav = copy_fn(update={
            "action": "pick_subj_lects",
            "dept_id": dept_id,
            "subject_id": target_subj_id,
            "lecture_id": 0,
            "page": page_num
        })

        try:
            await cb_manage_pick_subject(callback, new_nav, state)
            return
        except TypeError:
            try:
                await cb_manage_pick_subject(callback, new_nav)
                return
            except Exception:
                pass
        except Exception as ex:
            logger.warning(f"Failed direct return to pick_subj_lects: {ex}")

        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📂 العودة لمحاضرات المادة", callback_data=new_nav.pack())],
            [InlineKeyboardButton(text="‹ لوحة التحكم", callback_data=AdminNav(action="panel").pack())]
        ])
        await callback.message.edit_text("✅ <b>تم حذف المحاضرة وتحديث الفهارس بنجاح.</b>", reply_markup=kb, parse_mode="HTML")
        return

    await callback.message.answer("✅ تم الحذف بنجاح.")


@router.callback_query(AdminNav.filter(F.action == "edit_num"))
async def cb_edit_lecture_num_prompt(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer()
    lecture = await db.get_lecture_by_id(config.database_path, callback_data.lecture_id)
    if not lecture:
        await callback.answer("الملف غير متوفر.", show_alert=True)
        return

    await state.set_state(EditLectureState.entering_new_num)
    await state.update_data(
        lecture_id=lecture["id"],
        subject_id=lecture["subject_id"],
        content_kind=lecture["content_kind"],
        subject_name=lecture["subject_name"],
        department_name=lecture["department_name"],
        department_id=lecture["department_id"],
        message_id=lecture.get("message_id"),
        channel_id=lecture.get("channel_id"),
        post_url=lecture.get("post_url"),
    )

    kind_label = KIND_LABELS.get(lecture["content_kind"], lecture["content_kind"])

    text = (
        "✏️ <b>تعديل رقم الملف:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• المادة: <b>{html.escape(str(lecture['subject_name']))}</b>\n"
        f"• التصنيف: <b>{kind_label}</b>\n"
        f"• الرقم الحالي: <b>#{lecture['item_number']}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "أرسل الرقم الجديد المطلوب تعيينه الآن:"
    )

    cancel_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="❌ إلغاء والعودة للبطاقة",
                    callback_data=AdminNav(action="lect_detail", lecture_id=lecture["id"]).pack(),
                )
            ]
        ]
    )

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=text,
            reply_markup=cancel_kb,
            parse_mode="HTML",
        )


@router.message(EditLectureState.entering_new_num, F.text)
async def msg_save_new_lecture_num(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return

    text = (message.text or "").strip()
    data = await state.get_data()
    lecture_id = data.get("lecture_id")

    cancel_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="❌ إلغاء والعودة للبطاقة",
                    callback_data=AdminNav(action="lect_detail", lecture_id=lecture_id or 0).pack(),
                )
            ]
        ]
    )

    if not text.isdigit() or int(text) <= 0:
        await message.answer(
            "⚠️ يرجى إرسال رقم صحيح موجب فقط (مثال: 5):",
            reply_markup=cancel_kb,
        )
        return

    new_num = int(text)
    subject_id = data["subject_id"]
    content_kind = data["content_kind"]

    existing = await db.get_lecture_by_kind_and_num(config.database_path, subject_id, content_kind, new_num)
    if existing and existing["id"] != lecture_id:
        kind_label = KIND_LABELS.get(content_kind, content_kind)
        await message.answer(
            f"⚠️ يوجد بالفعل عنصر بنفس الرقم ({kind_label} #{new_num}) في هذه المادة.\nاختر رقماً آخر غير مكرر:",
            reply_markup=cancel_kb,
        )
        return

    if hasattr(db, "update_lecture_number"):
        await db.update_lecture_number(config.database_path, lecture_id, new_num)
    elif hasattr(db, "update_lecture_num"):
        await db.update_lecture_num(config.database_path, lecture_id, new_num)
    else:
        async with db.get_db(config.database_path) as conn:
            await conn.execute("UPDATE lectures SET item_number = ? WHERE id = ?;", (new_num, lecture_id))
            await conn.commit()

    dept_combined_url = await index_manager.get_department_index_url(bot, data["department_id"])
    tmpl = await get_resolved_template(config.database_path, subject_id=subject_id)

    lecture = await db.get_lecture_by_id(config.database_path, lecture_id)
    custom_sym = lecture.get("custom_symbol") if lecture else None
    sym_scope = lecture.get("symbol_scope", "both") if lecture else "both"
    title_val = lecture.get("title", "") if lecture else ""

    new_caption = index_renderer.render_lecture_caption(
        subject_name=data["subject_name"],
        content_kind=content_kind,
        item_number=new_num,
        dept_name=data["department_name"],
        dept_index_url=dept_combined_url,
        template=tmpl,
        title=title_val,
        custom_symbol=custom_sym,
        symbol_scope=sym_scope,
    )

    if data.get("message_id"):
        await _edit_all_lecture_captions(
            bot,
            lecture_id,
            new_caption,
            fallback_channel=data.get("channel_id") or config.index_channel_id,
            fallback_message_id=int(data.get("message_id") or 0),
        )

    try:
        await index_manager.update_subject_index(bot, subject_id)
    except Exception as e:
        logger.error("Failed to update subject index: %s", e)

    try:
        await index_manager.update_department_combined_index(bot, data["department_id"])
    except Exception as e:
        logger.error("Failed to update department index: %s", e)

    await log_admin_action(
        admin_id=message.from_user.id,
        admin_name=message.from_user.full_name,
        action_type="تعديل رقم ملف",
        details=f"{data['subject_name']} -> {content_kind} #{new_num}",
    )

    await state.clear()

    success_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📄 عرض بطاقة الملف",
                    callback_data=AdminNav(action="lect_detail", lecture_id=lecture_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ رجوع لقائمة الملفات",
                    callback_data=AdminNav(
                        action="pick_subj_lects",
                        dept_id=data["department_id"],
                        subject_id=subject_id,
                    ).pack(),
                )
            ],
            [InlineKeyboardButton(text="‹ لوحة التحكم", callback_data=AdminNav(action="panel").pack())],
        ]
    )

    await message.answer(
        f"✅ <b>تم تعديل الرقم بنجاح إلى #{new_num} وتحديث الفهارس والكابشن في القناة.</b>",
        reply_markup=success_kb,
        parse_mode="HTML",
    )


# =====================================================================
# DUAL-MODE LECTURE REPLACEMENT (from Lecture Detail Card)
# =====================================================================
def _lecture_replace_mode_keyboard(lecture_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔄 استبدال بنفس الرسالة (حفظ الرابط والترتيب)",
                    callback_data=f"lrep:inplace:{lecture_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🗑 حذف وإعادة نشر برسالة جديدة",
                    callback_data=f"lrep:repost:{lecture_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="❌ إلغاء والعودة للبطاقة",
                    callback_data=AdminNav(action="lect_detail", lecture_id=lecture_id).pack(),
                )
            ],
        ]
    )


@router.callback_query(AdminNav.filter(F.action == "replace_lect"))
async def cb_replace_lecture_prompt(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return
    await callback.answer()
    lecture = await db.get_lecture_by_id(config.database_path, callback_data.lecture_id)
    if not lecture:
        await callback.answer("الملف غير متوفر.", show_alert=True)
        return

    await state.set_state(EditLectureState.waiting_replacement_file)
    await state.update_data(replace_lecture_id=int(lecture["id"]))
    cancel_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="❌ إلغاء والعودة للبطاقة",
                    callback_data=AdminNav(action="lect_detail", lecture_id=int(lecture["id"])).pack(),
                )
            ]
        ]
    )
    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            f"🔄 <b>استبدال ملف #{lecture['item_number']} ({html.escape(str(lecture.get('subject_name') or ''))}):</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━\n"
            "أرسل الآن الملف البديل الجديد (مستند، فيديو، صوت، أو صورة):",
            reply_markup=cancel_kb,
            parse_mode="HTML",
        )


@router.message(EditLectureState.waiting_replacement_file, F.document | F.video | F.audio | F.voice | F.photo)
async def msg_receive_replacement_file(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return
    data = await state.get_data()
    lecture_id = int(data.get("replace_lecture_id") or 0)
    if not lecture_id:
        await state.clear()
        return

    new_file_id = ""
    new_content_type = "document"
    if message.document:
        new_file_id = message.document.file_id
        new_content_type = "document"
    elif message.video:
        new_file_id = message.video.file_id
        new_content_type = "video"
    elif message.audio:
        new_file_id = message.audio.file_id
        new_content_type = "audio"
    elif message.voice:
        new_file_id = message.voice.file_id
        new_content_type = "voice"
    elif message.photo:
        new_file_id = message.photo[-1].file_id
        new_content_type = "photo"

    if not new_file_id:
        await message.answer("⚠️ تعذر استخراج معرّف الملف، حاول مرة أخرى.")
        return

    await state.update_data(
        replace_new_file_id=new_file_id,
        replace_new_content_type=new_content_type,
    )
    await state.set_state(EditLectureState.choosing_replace_mode)
    await message.answer(
        f"✅ تم استلام الملف الجديد ({get_content_type_label(new_content_type)}).\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "اختر طريقة الاستبدال:",
        reply_markup=_lecture_replace_mode_keyboard(lecture_id),
        parse_mode="HTML",
    )


@router.callback_query(EditLectureState.choosing_replace_mode, F.data.startswith("lrep:inplace:"))
async def cb_lecture_replace_in_place(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return
    lecture_id = int(callback.data.split(":")[2])
    data = await state.get_data()
    new_file_id = str(data.get("replace_new_file_id") or "")
    new_content_type = str(data.get("replace_new_content_type") or "document")
    if not new_file_id:
        await state.clear()
        await callback.answer("انتهت جلسة الاستبدال، يرجى المحاولة من جديد.", show_alert=True)
        return

    await callback.answer("⏳ جاري الاستبدال بنفس الرسالة...")
    res = await lecture_services.replace_lecture_in_place(
        bot=bot,
        db_path=config.database_path,
        lecture_id=lecture_id,
        new_file_id=new_file_id,
        new_content_type=new_content_type,
        admin_id=callback.from_user.id,
        admin_name=callback.from_user.full_name,
    )
    if not res.success:
        fallback_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="🗑 حذف وإعادة نشر برسالة جديدة",
                        callback_data=f"lrep:repost:{lecture_id}",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="❌ إلغاء والعودة للبطاقة",
                        callback_data=AdminNav(action="lect_detail", lecture_id=lecture_id).pack(),
                    )
                ],
            ]
        )
        if callback.message and isinstance(callback.message, Message):
            await callback.message.edit_text(
                f"⚠️ <b>تعذر الاستبدال في نفس الرسالة:</b>\n{html.escape(res.error_message or '')}\n\n"
                "يمكنك المتابعة مباشرة بالزر أدناه:",
                reply_markup=fallback_kb,
                parse_mode="HTML",
            )
        return

    await state.clear()
    rows: list[list[InlineKeyboardButton]] = []
    if res.post_url:
        rows.append([InlineKeyboardButton(text="🔗 فتح المنشور في القناة", url=res.post_url)])
    rows.append(
        [
            InlineKeyboardButton(
                text="📄 عرض بطاقة الملف",
                callback_data=AdminNav(action="lect_detail", lecture_id=lecture_id).pack(),
            )
        ]
    )
    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            "✅ <b>تم استبدال الملف بنفس الرسالة بنجاح (مع حفظ الرابط والترتيب)!</b>",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
            parse_mode="HTML",
        )


@router.callback_query(EditLectureState.choosing_replace_mode, F.data.startswith("lrep:repost:"))
async def cb_lecture_replace_repost(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return
    lecture_id = int(callback.data.split(":")[2])
    data = await state.get_data()
    new_file_id = str(data.get("replace_new_file_id") or "")
    new_content_type = str(data.get("replace_new_content_type") or "document")
    if not new_file_id:
        await state.clear()
        await callback.answer("انتهت جلسة الاستبدال، يرجى المحاولة من جديد.", show_alert=True)
        return

    await state.clear()
    await callback.answer("⏳ جاري الحذف وإعادة النشر وتحديث الفهارس...")
    res = await lecture_services.replace_lecture_delete_repost(
        bot=bot,
        db_path=config.database_path,
        lecture_id=lecture_id,
        new_file_id=new_file_id,
        new_content_type=new_content_type,
        admin_id=callback.from_user.id,
        admin_name=callback.from_user.full_name,
        is_silent=True,
    )
    if not res.success:
        if callback.message and isinstance(callback.message, Message):
            await callback.message.edit_text(
                f"❌ <b>فشلت عملية إعادة النشر:</b> {html.escape(res.error_message or '')}",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(
                                text="📄 عرض بطاقة الملف",
                                callback_data=AdminNav(action="lect_detail", lecture_id=lecture_id).pack(),
                            )
                        ]
                    ]
                ),
                parse_mode="HTML",
            )
        return

    rows: list[list[InlineKeyboardButton]] = []
    if res.post_url:
        rows.append([InlineKeyboardButton(text="🔗 فتح المنشور الجديد في القناة", url=res.post_url)])
    if res.subject_index_url:
        rows.append([InlineKeyboardButton(text="📑 فتح فهرس المادة", url=res.subject_index_url)])
    rows.append(
        [
            InlineKeyboardButton(
                text="📄 عرض بطاقة الملف",
                callback_data=AdminNav(action="lect_detail", lecture_id=lecture_id).pack(),
            )
        ]
    )
    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            "✅ <b>تم حذف المنشور القديم وإعادة نشر الملف الجديد وتحديث الفهارس بنجاح!</b>",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
            parse_mode="HTML",
        )
