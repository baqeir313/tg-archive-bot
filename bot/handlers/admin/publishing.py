import html
import logging
import math
import re
from typing import Any, Optional
from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from config import config, is_admin
from database import db
from database.message_registry import get_registered_messages, register_message
from bot.services import index_manager, lecture_services, main_index_manager, message_manager
from bot.utils.telegram import build_post_url, get_content_type_label
from bot.keyboards.publishing import replace_fallback_repost_keyboard, replace_mode_keyboard
try:
    from bot.keyboards import AdminNav, PubNav, YEAR_LABELS, COURSE_LABELS, KIND_LABELS, cancel_admin_keyboard
except ImportError:
    from bot.keyboards.navigation import AdminNav, PubNav
    from bot.keyboards.common import YEAR_LABELS, COURSE_LABELS, KIND_LABELS, cancel_admin_keyboard
async def get_admin_pref(user_id: int) -> dict:
    raw = {}
    try:
        from bot.handlers.admin.common import get_admin_pref as _common_get_pref
        raw = await _common_get_pref(user_id)
    except Exception:
        pass
    if not raw and hasattr(db, 'get_admin_preferences'):
        try:
            raw = await db.get_admin_preferences(config.database_path, user_id)
        except Exception:
            pass
    if not raw:
        try:
            from bot.services import setting_services
            if hasattr(setting_services, 'get_admin_preferences'):
                res = await setting_services.get_admin_preferences(user_id)
                raw = res if isinstance(res, dict) else getattr(res, '__dict__', {})
            elif hasattr(setting_services, 'get_admin_pref'):
                raw = await setting_services.get_admin_pref(user_id)
        except Exception:
            pass
    if not isinstance(raw, dict):
        raw = {}
    dept_id = int(raw.get('department_id') or 0)
    course = int(raw.get('current_course') or 0)
    stages_raw = raw.get('selected_stages', [])
    stages: list[int] = []
    if isinstance(stages_raw, str):
        for part in stages_raw.replace('[', '').replace(']', '').split(','):
            part = part.strip()
            if part.isdigit():
                stages.append(int(part))
    elif isinstance(stages_raw, (list, tuple, set)):
        for item in stages_raw:
            if str(item).strip().isdigit():
                stages.append(int(str(item).strip()))
    return {'department_id': dept_id, 'selected_stages': stages, 'current_course': course}
try:
    from bot.services.tracking_services import log_admin_action
except ImportError:

    async def log_admin_action(*args, **kwargs) -> None:
        pass
try:
    from database.templates import get_resolved_template
except ImportError:

    async def get_resolved_template(*args, **kwargs) -> dict:
        return {}
try:
    from database.pinning import set_message_pinned
except ImportError:

    async def set_message_pinned(*args, **kwargs) -> bool:
        return False
logger = logging.getLogger(__name__)
router = Router(name='admin_publishing_router')
_publishing_users: set[int] = set()

class PublishStates(StatesGroup):
    waiting_for_file = State()
    selecting_department = State()
    selecting_year = State()
    selecting_course = State()
    selecting_subject = State()
    adding_subject_on_fly = State()
    selecting_content_kind = State()
    selecting_number = State()
    handling_duplicate = State()
    confirming_publish = State()

def years_keyboard(dept_id: int, allowed_years: list[int] | None=None) -> InlineKeyboardMarkup:
    years_to_show = allowed_years if allowed_years else [1, 2, 3, 4]
    buttons: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for y in years_to_show:
        row.append(InlineKeyboardButton(text=YEAR_LABELS.get(y, f'المرحلة {y}'), callback_data=PubNav(action='year', dept_id=dept_id, year=y).pack()))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton(text='‹ رجوع للأقسام', callback_data=PubNav(action='start').pack())])
    buttons.append([InlineKeyboardButton(text='إلغاء', callback_data=PubNav(action='cancel').pack())])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def courses_keyboard(dept_id: int, year: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='الكورس الأول', callback_data=PubNav(action='course', dept_id=dept_id, year=year, course=1).pack()), InlineKeyboardButton(text='الكورس الثاني', callback_data=PubNav(action='course', dept_id=dept_id, year=year, course=2).pack())], [InlineKeyboardButton(text='‹ رجوع للمراحل', callback_data=PubNav(action='dept', dept_id=dept_id).pack())], [InlineKeyboardButton(text='إلغاء', callback_data=PubNav(action='cancel').pack())]])

def subjects_keyboard(subjects: list[dict], dept_id: int, year: int, course: int, page: int=1, per_page: int=8) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(subjects) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = subjects[start_idx:start_idx + per_page]
    buttons: list[list[InlineKeyboardButton]] = []
    for s in current_items:
        buttons.append([InlineKeyboardButton(text=s['name'], callback_data=PubNav(action='subj', dept_id=dept_id, year=year, course=course, subject_id=s['id']).pack())])
    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(InlineKeyboardButton(text='‹ السابق', callback_data=PubNav(action='page_subj', dept_id=dept_id, year=year, course=course, page=page - 1).pack()))
        nav_row.append(InlineKeyboardButton(text=f'{page} / {total_pages}', callback_data='noop'))
        if page < total_pages:
            nav_row.append(InlineKeyboardButton(text='التالي ›', callback_data=PubNav(action='page_subj', dept_id=dept_id, year=year, course=course, page=page + 1).pack()))
        buttons.append(nav_row)
    buttons.append([InlineKeyboardButton(text='➕ إضافة مادة لهذا الكورس', callback_data=PubNav(action='add_subj_on_fly', dept_id=dept_id, year=year, course=course).pack())])
    buttons.append([InlineKeyboardButton(text='‹ رجوع للكورسات', callback_data=PubNav(action='year', dept_id=dept_id, year=year).pack()), InlineKeyboardButton(text='إلغاء', callback_data=PubNav(action='cancel').pack())])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def content_kinds_keyboard(dept_id: int, year: int, course: int, subject_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='📘 محاضرة (Lec)', callback_data=PubNav(action='kind', subject_id=subject_id, content_kind='lecture').pack()), InlineKeyboardButton(text='📗 مختبر (Lab)', callback_data=PubNav(action='kind', subject_id=subject_id, content_kind='lab').pack())], [InlineKeyboardButton(text='📝 ملخص محاضرة', callback_data=PubNav(action='kind', subject_id=subject_id, content_kind='summary').pack()), InlineKeyboardButton(text='🧪 ملخص مختبر', callback_data=PubNav(action='kind', subject_id=subject_id, content_kind='lab_summary').pack())], [InlineKeyboardButton(text='📑 مصدر (Guide)', callback_data=PubNav(action='kind', subject_id=subject_id, content_kind='guide').pack())], [InlineKeyboardButton(text='‹ رجوع للمواد', callback_data=PubNav(action='back_to_subjs', dept_id=dept_id, year=year, course=course).pack())], [InlineKeyboardButton(text='إلغاء', callback_data=PubNav(action='cancel').pack())]])

def number_selection_keyboard(suggested_num: int, content_kind: str='lecture') -> InlineKeyboardMarkup:
    kind_title = 'Lec' if content_kind == 'lecture' else 'Lab' if content_kind == 'lab' else 'ملخص مختبر' if content_kind == 'lab_summary' else 'ملخص'
    label = f'{kind_title} {suggested_num}' if content_kind != 'guide' else str(suggested_num)
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=f'اعتماد الرقم المقترح ({label})', callback_data=PubNav(action='pick_num', item_number=suggested_num).pack())], [InlineKeyboardButton(text='اختيار رقم يدوي (1 - 30)', callback_data=PubNav(action='show_grid').pack())], [InlineKeyboardButton(text='إلغاء', callback_data=PubNav(action='cancel').pack())]])

def numbers_grid_keyboard(max_num: int=30) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for i in range(1, max_num + 1):
        row.append(InlineKeyboardButton(text=str(i), callback_data=PubNav(action='pick_num', item_number=i).pack()))
        if len(row) == 5:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton(text='إلغاء', callback_data=PubNav(action='cancel').pack())])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def duplicate_conflict_keyboard(next_part: int = 2) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f'➕ إضافة كـ Part {next_part}', callback_data=PubNav(action='confirm_part', item_number=next_part).pack())],
        [InlineKeyboardButton(text='🔄 استبدال وتحديث الملف القديم', callback_data=PubNav(action='confirm_replace').pack())],
        [InlineKeyboardButton(text='🔢 اختيار رقم آخر', callback_data=PubNav(action='show_grid').pack())],
        [InlineKeyboardButton(text='❌ إلغاء النشر', callback_data=PubNav(action='cancel').pack())]
    ])

def confirmation_publish_keyboard(is_pinned: bool=False, shared_count: int=1) -> InlineKeyboardMarkup:
    pin_text = '📌 التثبيت بالقناة: مفعل ✅' if is_pinned else '📌 التثبيت بالقناة: معطل ❌'
    share_text = f'🌐 النشر لأقسام أخرى (مادة مشتركة): {shared_count} أقسام' if shared_count > 1 else '🌐 مشاركة مع أقسام أخرى (مادة مشتركة)'
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=share_text, callback_data=PubNav(action='share_menu').pack())], [InlineKeyboardButton(text=pin_text, callback_data=PubNav(action='toggle_pin').pack())], [InlineKeyboardButton(text='🔔 نشر مع إشعار', callback_data=PubNav(action='do_publish', item_number=0).pack()), InlineKeyboardButton(text='🔕 نشر صامت', callback_data=PubNav(action='do_publish', item_number=1).pack())], [InlineKeyboardButton(text='❌ إلغاء النشر', callback_data=PubNav(action='cancel').pack())]])

def publish_success_keyboard(post_url: str, subject_index_url: str | None=None) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = [[InlineKeyboardButton(text='🔗 فتح المنشور في القناة', url=post_url)]]
    if subject_index_url:
        buttons.append([InlineKeyboardButton(text='📑 فتح فهرس المادة', url=subject_index_url)])
    buttons.extend([[InlineKeyboardButton(text='🚀 نشر ملف آخر', callback_data=PubNav(action='start').pack())], [InlineKeyboardButton(text='‹ رجوع للوحة التحكم', callback_data=AdminNav(action='panel').pack())]])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

async def _resolve_caption_template(subject_id: int, dept_id: int) -> dict:
    return await get_resolved_template(config.database_path, subject_id=subject_id, department_id=dept_id)


def render_clean_publication_caption(subject_name: str, content_kind: str, item_number: int, dept_name: str, dept_index_url=None, template=None, part_number: int = 0, dept_links=None) -> str:
    from bot.services.index_renderer import render_lecture_caption
    return render_lecture_caption(subject_name, content_kind, item_number, dept_name,
                                  dept_index_url=dept_index_url, template=template, part_number=part_number, dept_links=dept_links)


@router.message(Command('upload'))
@router.callback_query(PubNav.filter(F.action.in_({'start', 'new'})))
@router.callback_query(F.data.in_({'adm_publish', 'publish_new', 'start_publish'}))
async def start_publish_flow(event: Message | CallbackQuery, state: FSMContext) -> None:
    user_id = event.from_user.id if event.from_user else 0
    if not is_admin(user_id):
        if isinstance(event, CallbackQuery):
            await event.answer('ليس لديك صلاحيات المشرف.', show_alert=True)
        return
    if isinstance(event, CallbackQuery):
        await event.answer()
    await state.clear()
    await state.set_state(PublishStates.waiting_for_file)
    msg_text = '🚀 <b>مسار نشر الملفات الأكاديمية:</b>\n━━━━━━━━━━━━━━━━━━━━━\nأرسل الآن ملف المحاضرة المطلوب نشره:\n<i>(مستند PDF، ملف وورد، مقطع فيديو، صوت، أو صورة)</i>'
    if isinstance(event, CallbackQuery) and event.message and isinstance(event.message, Message):
        await event.message.edit_text(msg_text, reply_markup=cancel_admin_keyboard('panel'), parse_mode='HTML')
    elif isinstance(event, Message):
        await event.answer(msg_text, reply_markup=cancel_admin_keyboard('panel'), parse_mode='HTML')

@router.message(StateFilter(None, PublishStates.waiting_for_file), F.document | F.video | F.audio | F.voice | F.photo)
async def handle_direct_incoming_file(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return
    current_state = await state.get_state()
    if current_state is not None and current_state != PublishStates.waiting_for_file:
        return
    file_id = ''
    content_type = 'document'
    if message.document:
        file_id = message.document.file_id
        content_type = 'document'
    elif message.video:
        file_id = message.video.file_id
        content_type = 'video'
    elif message.audio:
        file_id = message.audio.file_id
        content_type = 'audio'
    elif message.voice:
        file_id = message.voice.file_id
        content_type = 'voice'
    elif message.photo:
        file_id = message.photo[-1].file_id
        content_type = 'photo'
    if not file_id:
        await message.answer('تعذر استخراج معرّف الملف.')
        return
    await state.clear()
    await state.update_data(file_id=file_id, content_type=content_type, item_title='', is_pinned=False)
    prefs = await get_admin_pref(message.from_user.id)
    saved_dept_id = prefs.get('department_id', 0)
    saved_stages = prefs.get('selected_stages', [])
    saved_course = prefs.get('current_course', 0)
    if saved_dept_id:
        dept = await db.get_department_by_id(config.database_path, saved_dept_id)
        if dept:
            await state.update_data(dept_id=dept['id'], dept_name=dept['name'])
            await proceed_to_stage_selection(message, state, dept['id'], dept['name'], saved_stages, saved_course, is_edit=False)
            return
    departments = await db.get_departments(config.database_path)
    if not departments:
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='➕ إضافة قسم جديد', callback_data=AdminNav(action='depts').pack())], [InlineKeyboardButton(text='‹ رجوع للوحة التحكم', callback_data=AdminNav(action='panel').pack())]])
        await message.answer('⚠️ لا توجد أقسام مسجلة في النظام بعد. يرجى إضافة قسم أولاً لتتمكن من نشر الملفات والمحاضرات.', reply_markup=kb)
        return
    await state.set_state(PublishStates.selecting_department)
    buttons = [[InlineKeyboardButton(text=d['name'], callback_data=PubNav(action='dept', dept_id=d['id']).pack())] for d in departments]
    buttons.append([InlineKeyboardButton(text='إلغاء', callback_data=PubNav(action='cancel').pack())])
    await message.answer(f'تم استلام الملف ({get_content_type_label(content_type)}).\nاختر القسم الأكاديمي التابع له:', reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))

@router.callback_query(StateFilter(PublishStates.selecting_department, PublishStates.selecting_course), PubNav.filter(F.action == 'dept'))
async def cb_publish_select_dept(callback: CallbackQuery, callback_data: PubNav, state: FSMContext) -> None:
    await callback.answer()
    current_state = await state.get_state()
    is_back_nav = (current_state == PublishStates.selecting_course.state)
    dept = await db.get_department_by_id(config.database_path, callback_data.dept_id)
    if not dept:
        await callback.answer('القسم غير موجود.', show_alert=True)
        return
    await state.update_data(dept_id=dept['id'], dept_name=dept['name'])
    prefs = await get_admin_pref(callback.from_user.id)
    if callback.message and isinstance(callback.message, Message):
        await proceed_to_stage_selection(
            callback.message, state, dept['id'], dept['name'],
            prefs.get('selected_stages', []), prefs.get('current_course', 0),
            is_edit=True, allow_auto_skip=not is_back_nav
        )

async def proceed_to_stage_selection(message: Message, state: FSMContext, dept_id: int, dept_name: str, saved_stages: list[int], saved_course: int, is_edit: bool=False, allow_auto_skip: bool=True) -> None:
    if allow_auto_skip and len(saved_stages) == 1:
        single_year = saved_stages[0]
        await state.update_data(year=single_year)
        await proceed_to_course_selection(message, state, dept_id, dept_name, single_year, saved_course, is_edit=is_edit, allow_auto_skip=True)
        return
    await state.set_state(PublishStates.selecting_year)
    allowed = saved_stages if len(saved_stages) > 1 else None
    text = f'القسم: <b>{dept_name}</b>\nاختر المرحلة الدراسية:'
    kb = years_keyboard(dept_id, allowed_years=allowed)
    if is_edit:
        await message.edit_text(text, reply_markup=kb, parse_mode='HTML')
    else:
        await message.answer(text, reply_markup=kb, parse_mode='HTML')

@router.callback_query(StateFilter(PublishStates.selecting_year, PublishStates.selecting_subject), PubNav.filter(F.action == 'year'))
async def cb_publish_select_year(callback: CallbackQuery, callback_data: PubNav, state: FSMContext) -> None:
    await callback.answer()
    current_state = await state.get_state()
    is_back_nav = (current_state == PublishStates.selecting_subject.state)
    await state.update_data(year=callback_data.year)
    data = await state.get_data()
    prefs = await get_admin_pref(callback.from_user.id)
    if callback.message and isinstance(callback.message, Message):
        await proceed_to_course_selection(
            callback.message, state, data.get('dept_id', 0), data.get('dept_name', ''),
            callback_data.year, prefs.get('current_course', 0),
            is_edit=True, allow_auto_skip=not is_back_nav
        )

async def proceed_to_course_selection(message: Message, state: FSMContext, dept_id: int, dept_name: str, year: int, saved_course: int, is_edit: bool=False, allow_auto_skip: bool=True) -> None:
    if allow_auto_skip and saved_course in [1, 2]:
        await state.update_data(course=saved_course)
        await proceed_to_subject_selection(message, state, dept_id, dept_name, year, saved_course, page=1, is_edit=is_edit)
        return
    await state.set_state(PublishStates.selecting_course)
    year_str = YEAR_LABELS.get(year, f'المرحلة {year}')
    text = f'القسم: <b>{dept_name}</b>\nالمرحلة: <b>{year_str}</b>\nاختر الكورس الدراسي:'
    kb = courses_keyboard(dept_id, year)
    if is_edit:
        await message.edit_text(text, reply_markup=kb, parse_mode='HTML')
    else:
        await message.answer(text, reply_markup=kb, parse_mode='HTML')

@router.callback_query(PublishStates.selecting_course, PubNav.filter(F.action == 'course'))
async def cb_publish_select_course(callback: CallbackQuery, callback_data: PubNav, state: FSMContext) -> None:
    await callback.answer()
    await state.update_data(course=callback_data.course)
    data = await state.get_data()
    if callback.message and isinstance(callback.message, Message):
        await proceed_to_subject_selection(callback.message, state, data.get('dept_id', 0), data.get('dept_name', ''), data.get('year', 1), callback_data.course, page=1, is_edit=True)

@router.callback_query(PublishStates.selecting_content_kind, PubNav.filter(F.action == 'back_to_subjs'))
async def cb_publish_back_to_subjs(callback: CallbackQuery, callback_data: PubNav, state: FSMContext) -> None:
    await callback.answer()
    data = await state.get_data()
    if callback.message and isinstance(callback.message, Message):
        await proceed_to_subject_selection(callback.message, state, callback_data.dept_id, data.get('dept_name', ''), callback_data.year, callback_data.course, page=1, is_edit=True)

@router.callback_query(PublishStates.selecting_subject, PubNav.filter(F.action == 'page_subj'))
async def cb_publish_paginate_subjects(callback: CallbackQuery, callback_data: PubNav, state: FSMContext) -> None:
    await callback.answer()
    data = await state.get_data()
    if callback.message and isinstance(callback.message, Message):
        await proceed_to_subject_selection(callback.message, state, callback_data.dept_id, data.get('dept_name', ''), callback_data.year, callback_data.course, page=callback_data.page, is_edit=True)

async def proceed_to_subject_selection(message: Message, state: FSMContext, dept_id: int, dept_name: str, year: int, course: int, page: int=1, is_edit: bool=False) -> None:
    await state.set_state(PublishStates.selecting_subject)
    subjects = await db.get_subjects_by_hierarchy(config.database_path, dept_id, year, course)
    year_str = YEAR_LABELS.get(year, f'المرحلة {year}')
    course_str = COURSE_LABELS.get(course, f'الكورس {course}')
    text = f'القسم: <b>{dept_name}</b>\nالمرحلة: <b>{year_str} — {course_str}</b>\n\nاختر المادة الدراسية:'
    if not subjects:
        text += '\n<i>لا توجد مواد مسجلة لهذا الكورس حالياً. يمكنك إضافتها بالزر أدناه:</i>'
    kb = subjects_keyboard(subjects, dept_id, year, course, page=page)
    if is_edit:
        await message.edit_text(text, reply_markup=kb, parse_mode='HTML')
    else:
        await message.answer(text, reply_markup=kb, parse_mode='HTML')

@router.callback_query(PublishStates.selecting_subject, PubNav.filter(F.action == 'add_subj_on_fly'))
async def cb_publish_add_subj_on_fly(callback: CallbackQuery, callback_data: PubNav, state: FSMContext) -> None:
    await callback.answer()
    await state.update_data(dept_id=callback_data.dept_id, year=callback_data.year, course=callback_data.course)
    await state.set_state(PublishStates.adding_subject_on_fly)
    year_str = YEAR_LABELS.get(callback_data.year, f'المرحلة {callback_data.year}')
    course_str = COURSE_LABELS.get(callback_data.course, f'الكورس {callback_data.course}')
    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(f'إضافة مادة جديدة:\n<b>{year_str} — {course_str}</b>\n\nأرسل اسم المادة الآن لمتابعة نشر الملف:', reply_markup=cancel_admin_keyboard('panel'), parse_mode='HTML')

@router.message(PublishStates.adding_subject_on_fly, F.text)
async def msg_publish_save_subj_on_fly(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return
    name = message.text.strip()
    if len(name) < 2 or len(name) > 80:
        await message.answer('اسم المادة يجب أن يكون بين 2 و 80 حرفاً. أعد كتابة الاسم:')
        return
    data = await state.get_data()
    dept_id = data.get('dept_id', 0)
    year = data.get('year', 1)
    course = data.get('course', 1)
    subj_id = await db.add_subject(config.database_path, dept_id, year, course, name)
    if not subj_id:
        existing = await db.get_subjects_by_hierarchy(config.database_path, dept_id, year, course)
        for s in existing:
            if s['name'].lower() == name.lower():
                subj_id = s['id']
                break
    if not subj_id:
        await message.answer('تعذر تسجيل المادة، يرجى المحاولة مرة أخرى:')
        return
    try:
        await index_manager.update_subject_index(bot, subj_id)
        await index_manager.update_department_combined_index(bot, dept_id)
    except Exception:
        pass
    await log_admin_action(message.from_user.id, message.from_user.full_name, 'إضافة مادة أثناء النشر', f'{name} ({year}-{course})')
    await state.update_data(subject_id=subj_id, subject_name=name)
    await state.set_state(PublishStates.selecting_content_kind)
    text = f'تمت إضافة المادة: <b>{html.escape(name)}</b> بنجاح.\nحدد تصنيف هذا الملف:'
    await message.answer(text, reply_markup=content_kinds_keyboard(dept_id, year, course, subj_id), parse_mode='HTML')

@router.callback_query(PublishStates.selecting_subject, PubNav.filter(F.action == 'subj'))
async def cb_publish_select_subject(callback: CallbackQuery, callback_data: PubNav, state: FSMContext) -> None:
    await callback.answer()
    subject = await db.get_subject_by_id(config.database_path, callback_data.subject_id)
    if not subject:
        await callback.answer('المادة غير متوفرة.', show_alert=True)
        return
    await state.update_data(subject_id=subject['id'], subject_name=subject['name'])
    await state.set_state(PublishStates.selecting_content_kind)
    data = await state.get_data()
    text = f"المادة: <b>{html.escape(subject['name'])}</b>\nحدد تصنيف ونوع هذا الملف:"
    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(text, reply_markup=content_kinds_keyboard(data.get('dept_id', 0), data.get('year', 1), data.get('course', 1), subject['id']), parse_mode='HTML')

@router.callback_query(PublishStates.selecting_content_kind, PubNav.filter(F.action == 'kind'))
async def cb_publish_select_kind(callback: CallbackQuery, callback_data: PubNav, state: FSMContext) -> None:
    await callback.answer()
    kind = callback_data.content_kind
    data = await state.get_data()
    subject_id = data.get('subject_id', 0)
    await state.update_data(content_kind=kind)
    if kind == 'guide':
        await state.update_data(item_number=1)
        await show_confirmation_card(callback, state)
        return
    suggested_num = await db.get_next_item_number(config.database_path, subject_id, kind)
    await state.update_data(suggested_num=suggested_num, item_number=suggested_num)
    await state.set_state(PublishStates.selecting_number)
    kind_label = KIND_LABELS.get(kind, kind)
    text = f"المادة: <b>{html.escape(data.get('subject_name', ''))}</b>\nالتصنيف: <b>{kind_label}</b>\n\nالرقم المقترح: <b>{suggested_num}</b>"
    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(text, reply_markup=number_selection_keyboard(suggested_num, kind), parse_mode='HTML')

@router.callback_query(StateFilter(PublishStates.selecting_number, PublishStates.handling_duplicate), PubNav.filter(F.action == 'show_grid'))
async def cb_publish_show_numbers_grid(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(PublishStates.selecting_number)
    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text('اختر الرقم يدوياً:', reply_markup=numbers_grid_keyboard(30))

@router.callback_query(PublishStates.selecting_number, PubNav.filter(F.action == 'pick_num'))
async def cb_publish_pick_number(callback: CallbackQuery, callback_data: PubNav, state: FSMContext) -> None:
    await callback.answer()
    num = callback_data.item_number
    data = await state.get_data()
    existing = await db.get_lecture_by_kind_and_num(config.database_path, data.get('subject_id', 0), data.get('content_kind', 'lecture'), num)
    if existing:
        next_part = 2
        try:
            async with db.get_db(config.database_path) as conn:
                async with conn.execute(
                    "SELECT MAX(COALESCE(part_number, 0)) FROM lectures WHERE subject_id = ? AND (content_kind = ? OR content_type = ?) AND (item_number = ? OR lecture_number = ?);",
                    (data.get('subject_id', 0), data.get('content_kind', 'lecture'), data.get('content_kind', 'lecture'), num, num)
                ) as cur:
                    row = await cur.fetchone()
                    if row and row[0] is not None and row[0] > 0:
                        next_part = int(row[0]) + 1
                    else:
                        next_part = 2
        except Exception:
            next_part = 2

        await state.update_data(
            conflict_num=num,
            next_part=next_part,
            existing_message_id=existing.get('message_id'),
            existing_lecture_id=existing.get('id'),
            existing_channel_id=existing.get('channel_id'),
        )
        await state.set_state(PublishStates.handling_duplicate)
        kind_label = KIND_LABELS.get(data.get('content_kind', 'lecture'), data.get('content_kind', 'lecture'))
        if callback.message and isinstance(callback.message, Message):
            await callback.message.edit_text(
                f'⚠️ تنبيه: {kind_label} #{num} موجودة مسبقاً في القناة والفهرست.\nماذا تريد أن تفعل؟',
                reply_markup=duplicate_conflict_keyboard(next_part=next_part)
            )
        return
    await state.update_data(item_number=num)
    await show_confirmation_card(callback, state)

@router.callback_query(PublishStates.handling_duplicate, PubNav.filter(F.action == 'confirm_part'))
async def cb_publish_part_confirm(callback: CallbackQuery, callback_data: PubNav, state: FSMContext) -> None:
    await callback.answer()
    data = await state.get_data()
    num = data.get('conflict_num', 1)
    part_num = callback_data.item_number or data.get('next_part', 2)
    await state.update_data(item_number=num, part_number=part_num, replace_mode=False, is_part=True)
    await show_confirmation_card(callback, state)


@router.callback_query(PublishStates.handling_duplicate, PubNav.filter(F.action == 'confirm_replace'))
async def cb_publish_replace_confirm(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    data = await state.get_data()
    num = data.get('conflict_num', 1)
    kind_label = KIND_LABELS.get(data.get('content_kind', 'lecture'), data.get('content_kind', 'lecture'))
    await state.update_data(item_number=num, part_number=0, is_part=False)
    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            f'🔄 <b>اختر طريقة استبدال {kind_label} #{num}:</b>\n'
            '━━━━━━━━━━━━━━━━━━━━━\n'
            '• <b>استبدال بنفس الرسالة:</b> يُحدّث الملف داخل نفس الرسالة ويحفظ الرابط والترتيب الأصلي في القناة والفهرس.\n'
            '• <b>حذف وإعادة نشر:</b> يحذف الرسالة القديمة وينشر الملف الجديد برسالة جديدة ويحدّث الفهارس.',
            reply_markup=replace_mode_keyboard(),
            parse_mode='HTML',
        )


@router.callback_query(PublishStates.handling_duplicate, PubNav.filter(F.action == 'replace_in_place'))
async def cb_publish_replace_in_place(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer('ليس لديك صلاحيات المشرف.', show_alert=True)
        return
    user_id = callback.from_user.id
    if user_id in _publishing_users:
        await callback.answer('⏳ عملية استبدال جارية بالفعل...', show_alert=False)
        return
    _publishing_users.add(user_id)
    try:
        data = await state.get_data()
        existing_lecture_id = int(data.get('existing_lecture_id') or 0)
        file_id = str(data.get('file_id') or '')
        content_type = str(data.get('content_type') or 'document')
        if not existing_lecture_id or not file_id:
            await state.clear()
            await callback.answer('بيانات الاستبدال غير مكتملة، يرجى البدء مجدداً.', show_alert=True)
            return

        await callback.answer('⏳ جاري الاستبدال بنفس الرسالة...')
        res = await lecture_services.replace_lecture_in_place(
            bot=bot,
            db_path=config.database_path,
            lecture_id=existing_lecture_id,
            new_file_id=file_id,
            new_content_type=content_type,
            admin_id=user_id,
            admin_name=callback.from_user.full_name,
        )
        if not res.success:
            if callback.message and isinstance(callback.message, Message):
                await callback.message.edit_text(
                    f'⚠️ <b>تعذر الاستبدال في نفس الرسالة:</b>\n{html.escape(res.error_message or "")}\n\n'
                    'يمكنك المتابعة بضغطة واحدة عبر خيار الحذف وإعادة النشر:',
                    reply_markup=replace_fallback_repost_keyboard(),
                    parse_mode='HTML',
                )
            return

        await state.clear()
        post_url = str(res.post_url or '')
        subject_name = str(data.get('subject_name') or '')
        item_num = int(data.get('conflict_num') or data.get('item_number') or 1)
        success_text = (
            '✅ <b>تم استبدال الملف بنفس الرسالة بنجاح (مع حفظ الرابط والترتيب)!</b>\n'
            '━━━━━━━━━━━━━━━━━━━━━\n'
            f'• المادة: <b>{html.escape(subject_name)}</b>\n'
            f'• الرقم: <b>#{item_num}</b>\n'
        )
        if post_url:
            success_text += f'\n🔗 <a href="{html.escape(post_url, quote=True)}">عرض المنشور في القناة</a>'
        if callback.message and isinstance(callback.message, Message):
            kb = (
                publish_success_keyboard(post_url)
                if post_url
                else InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text='🚀 نشر ملف آخر', callback_data=PubNav(action='start').pack())],
                        [InlineKeyboardButton(text='‹ رجوع للوحة التحكم', callback_data=AdminNav(action='panel').pack())],
                    ]
                )
            )
            await callback.message.edit_text(success_text, reply_markup=kb, parse_mode='HTML')
    finally:
        _publishing_users.discard(user_id)


@router.callback_query(PublishStates.handling_duplicate, PubNav.filter(F.action == 'replace_repost'))
async def cb_publish_replace_repost(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    data = await state.get_data()
    num = data.get('conflict_num', 1)
    await state.update_data(item_number=num, part_number=0, replace_mode=True, is_part=False)
    await show_confirmation_card(callback, state)

@router.callback_query(PublishStates.confirming_publish, PubNav.filter(F.action == 'toggle_pin'))
async def cb_publish_toggle_pin(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    data = await state.get_data()
    current_pin = bool(data.get('is_pinned', False))
    await state.update_data(is_pinned=not current_pin)
    await show_confirmation_card(callback, state)

async def show_confirmation_card(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PublishStates.confirming_publish)
    data = await state.get_data()
    is_pinned = bool(data.get('is_pinned', False))
    kind = data.get('content_kind', 'lecture')
    kind_label = KIND_LABELS.get(kind, kind)
    year_label = YEAR_LABELS.get(data.get('year', 1), f"المرحلة {data.get('year', 1)}")
    course_label = COURSE_LABELS.get(data.get('course', 1), f"الكورس {data.get('course', 1)}")
    part_num = int(data.get('part_number') or 0)
    part_suffix = f" (Part {part_num})" if part_num else ""
    num_str = f"#{data.get('item_number', 1)}{part_suffix}" if kind != 'guide' else 'مصدر'
    pin_status = 'مفعل ✅' if is_pinned else 'معطل ❌'
    text = f"<b>تأكيد النشر والفهرسة:</b>\n━━━━━━━━━━━━━━━━━━━━━\n🏛 القسم: <b>{html.escape(data.get('dept_name', ''))}</b>\n📚 المرحلة: <b>{year_label} — {course_label}</b>\n• المادة: <b>{html.escape(data.get('subject_name', ''))}</b>\n• التصنيف: <b>{kind_label}</b>\n• الرقم: <b>{num_str}</b>\n• التثبيت بالقناة: <b>{pin_status}</b>\n━━━━━━━━━━━━━━━━━━━━━\nاختر طريقة النشر في القناة:"
    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(text, reply_markup=confirmation_publish_keyboard(is_pinned=is_pinned), parse_mode='HTML')

@router.callback_query(PublishStates.confirming_publish, PubNav.filter(F.action == 'do_publish'))
async def cb_execute_final_publish(callback: CallbackQuery, callback_data: PubNav, state: FSMContext, bot: Bot) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        return
    user_id = callback.from_user.id
    if user_id in _publishing_users:
        await callback.answer('⏳ عملية نشر جارية بالفعل...', show_alert=False)
        return
    _publishing_users.add(user_id)
    try:
        await _execute_final_publish_locked(callback, callback_data, state, bot)
    finally:
        _publishing_users.discard(user_id)


async def _execute_final_publish_locked(callback: CallbackQuery, callback_data: PubNav, state: FSMContext, bot: Bot) -> None:
    is_silent = bool(callback_data.item_number == 1)
    status_msg = 'جاري النشر الصامت...' if is_silent else 'جاري النشر مع إشعار...'
    data = await state.get_data()
    file_id = data.get('file_id')
    if not file_id:
        await callback.answer('بيانات الملف مفقودة، يرجى البدء مجدداً.', show_alert=True)
        await state.clear()
        return
    library_ch = getattr(config, 'index_channel_id', None) or index_manager.get_main_channel()
    main_ch = getattr(config, 'main_channel_id', None)
    if not library_ch or not main_ch:
        await callback.answer('⚠️ يجب ضبط MAIN_CHANNEL_ID وINDEX_CHANNEL_ID في الإعدادات.', show_alert=True)
        return
    content_type = data.get('content_type', 'document')
    subject_id = data.get('subject_id', 0)
    dept_id = data.get('dept_id', 0)
    subject_name = data.get('subject_name', '')
    dept_name = data.get('dept_name', '')
    content_kind = data.get('content_kind', 'lecture')
    item_number = data.get('item_number', 1)
    replace_mode = data.get('replace_mode', False)
    is_pinned = bool(data.get('is_pinned', False))
    shared_targets = list(data.get('shared_targets') or [])
    dept_combined_url = await index_manager.get_department_index_url(bot, dept_id)
    dept_links = [(dept_name, dept_combined_url)]
    for st in shared_targets:
        dept_links.append((st['dept_name'], await index_manager.get_department_index_url(bot, int(st['dept_id']))))
    all_dept_names = ' • '.join(x[0] for x in dept_links if x[0])
    tmpl = await _resolve_caption_template(subject_id=subject_id, dept_id=dept_id)
    try:
        caption = render_clean_publication_caption(subject_name=subject_name, content_kind=content_kind, item_number=item_number, dept_name=all_dept_names or dept_name, dept_index_url=dept_combined_url, template=tmpl, part_number=int(data.get('part_number') or 0), dept_links=dept_links if len(dept_links) > 1 else None)
    except ValueError as error:
        await callback.answer('تعذر تجهيز كابشن الملف.', show_alert=True)
        if callback.message:
            await callback.message.answer(html.escape(str(error)), parse_mode='HTML')
        return
    await state.clear()
    await callback.answer(status_msg, show_alert=False)
    library_user = getattr(config, 'index_channel_username', None)
    old_locations: set[tuple[str, int]] = set()
    if replace_mode and data.get('existing_message_id'):
        existing_lecture_id = int(data.get('existing_lecture_id') or 0)
        if existing_lecture_id:
            for record in await get_registered_messages(
                config.database_path,
                'lecture',
                existing_lecture_id,
            ):
                if int(record.get('message_id') or 0) > 0:
                    old_locations.add(
                        (str(record.get('channel_id') or ''), int(record['message_id']))
                    )
        old_locations.add(
            (
                str(data.get('existing_channel_id') or library_ch),
                int(data['existing_message_id']),
            )
        )
    sent_msg = await message_manager.send_file(bot=bot, chat_id=library_ch, file_id=file_id, content_type=content_type, caption=caption, parse_mode='HTML', silent=is_silent)
    if not sent_msg:
        if callback.message and isinstance(callback.message, Message):
            fail_kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='‹ رجوع للوحة التحكم', callback_data=AdminNav(action='panel').pack())]])
            await callback.message.edit_text('⚠️ فشل النشر: تحقق من صلاحيات البوت في قناة المكتبة.', reply_markup=fail_kb)
        return
    post_url = build_post_url(library_ch, library_user, sent_msg.message_id)
    lecture_id = 0
    part_number = int(data.get('part_number') or 0)
    is_part = bool(data.get('is_part', False))
    if hasattr(db, 'add_or_replace_lecture') and not (is_part or part_number > 0):
        try:
            lecture_id = await db.add_or_replace_lecture(db_path=config.database_path, subject_id=subject_id, content_kind=content_kind, item_number=item_number, file_id=file_id, content_type=content_type, message_id=sent_msg.message_id, post_url=post_url, title='')
        except TypeError:
            try:
                lecture_id = await db.add_or_replace_lecture(db_path=config.database_path, subject_id=subject_id, content_kind=content_kind, item_number=item_number, file_id=file_id, content_type=content_type, message_id=sent_msg.message_id, post_url=post_url)
            except Exception as e:
                logger.warning('db.add_or_replace_lecture call failed: %s', e)
        except Exception as e:
            logger.warning('db.add_or_replace_lecture failed: %s', e)
    if not lecture_id:
        async with db.get_db(config.database_path) as conn:
            async with conn.execute('PRAGMA table_info(lectures);') as cur:
                cols = {r[1] if isinstance(r, tuple) else r['name'] for r in await cur.fetchall()}
            col_kind = 'content_kind' if 'content_kind' in cols else 'content_type'
            col_num = 'item_number' if 'item_number' in cols else 'lecture_number'
            col_url = 'post_url' if 'post_url' in cols else 'url'
            async with conn.execute(f'SELECT id FROM lectures WHERE subject_id = ? AND {col_kind} = ? AND {col_num} = ? LIMIT 1;', (subject_id, content_kind, item_number)) as cur:
                exist_row = await cur.fetchone()
            part_number = int(data.get('part_number') or 0)
            is_part = bool(data.get('is_part', False))
            has_part_col = 'part_number' in cols

            if replace_mode and data.get('existing_lecture_id'):
                lecture_id = int(data.get('existing_lecture_id'))
                await conn.execute(
                    f'UPDATE lectures SET {col_url} = ?, file_id = ?, content_type = ?, message_id = ? WHERE id = ?;',
                    (post_url, file_id, content_type, sent_msg.message_id, lecture_id),
                )
                await conn.execute(
                    "DELETE FROM message_registry WHERE entity_type = 'lecture' AND entity_id = ?;",
                    (lecture_id,),
                )
            elif is_part or (has_part_col and part_number > 0):
                if has_part_col:
                    await conn.execute(
                        f"UPDATE lectures SET part_number = 1, variant_key = 'part_1' WHERE subject_id = ? AND {col_kind} = ? AND {col_num} = ? AND (part_number IS NULL OR part_number = 0);",
                        (subject_id, content_kind, item_number)
                    )
                    cur_ins = await conn.execute(
                        f'INSERT INTO lectures (subject_id, {col_kind}, {col_num}, {col_url}, file_id, message_id, part_number, variant_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?);',
                        (subject_id, content_kind, item_number, post_url, file_id, sent_msg.message_id, part_number, f'part_{part_number}')
                    )
                else:
                    cur_ins = await conn.execute(
                        f'INSERT INTO lectures (subject_id, {col_kind}, {col_num}, {col_url}, file_id, message_id) VALUES (?, ?, ?, ?, ?, ?);',
                        (subject_id, content_kind, item_number, post_url, file_id, sent_msg.message_id)
                    )
                lecture_id = cur_ins.lastrowid
            elif exist_row:
                lecture_id = exist_row['id']
                await conn.execute(f'UPDATE lectures SET {col_url} = ?, file_id = ?, message_id = ? WHERE id = ?;', (post_url, file_id, sent_msg.message_id, lecture_id))
            else:
                cur_ins = await conn.execute(f'INSERT INTO lectures (subject_id, {col_kind}, {col_num}, {col_url}, file_id, message_id) VALUES (?, ?, ?, ?, ?, ?);', (subject_id, content_kind, item_number, post_url, file_id, sent_msg.message_id))
                lecture_id = cur_ins.lastrowid
            await conn.commit()
    if lecture_id:
        try:
            async with db.get_db(config.database_path) as conn:
                await conn.execute(
                    'UPDATE lectures SET channel_id = ? WHERE id = ?;',
                    (str(library_ch), lecture_id),
                )
                await conn.commit()
            await register_message(
                db_path=config.database_path,
                entity_type='lecture',
                entity_id=lecture_id,
                channel_id=library_ch,
                message_id=sent_msg.message_id,
                message_type=content_type,
            )
        except Exception:
            pass

    mirrored_message_id = 0
    mirror_warning = False
    if content_kind in ('summary', 'lab_summary') and str(main_ch) != str(library_ch):
        try:
            copied = await bot.copy_message(
                chat_id=main_ch,
                from_chat_id=library_ch,
                message_id=sent_msg.message_id,
                disable_notification=True,
            )
            mirrored_message_id = int(copied.message_id)
            if lecture_id:
                await register_message(
                    db_path=config.database_path,
                    entity_type='lecture',
                    entity_id=lecture_id,
                    channel_id=main_ch,
                    message_id=mirrored_message_id,
                    message_type='summary_copy',
                )
        except Exception as error:
            mirror_warning = True
            logger.warning('Published summary in library but main-channel copy failed: %s', error)
    # Replacement becomes destructive only after the new canonical post and
    # its database record exist, so a send failure never loses the old file.
    for old_channel, old_message in old_locations:
        main_aliases = {str(main_ch)}
        main_username = getattr(config, 'main_channel_username', None)
        if main_username:
            main_aliases.add('@' + str(main_username).lstrip('@'))
        if (
            mirror_warning
            and content_kind in ('summary', 'lab_summary')
            and old_channel in main_aliases
        ):
            if lecture_id:
                await register_message(
                    db_path=config.database_path,
                    entity_type='lecture',
                    entity_id=lecture_id,
                    channel_id=old_channel,
                    message_id=old_message,
                    message_type='summary_copy_stale',
                )
            continue
        parsed_channel: str | int = old_channel
        if old_channel.lstrip('-').isdigit():
            parsed_channel = int(old_channel)
        try:
            await bot.unpin_chat_message(chat_id=parsed_channel, message_id=old_message)
        except Exception:
            pass
        try:
            await message_manager.delete_message(bot, parsed_channel, old_message)
        except Exception:
            pass
    if is_pinned:
        try:
            await bot.pin_chat_message(chat_id=library_ch, message_id=sent_msg.message_id, disable_notification=is_silent)
            if lecture_id:
                await set_message_pinned(db_path=config.database_path, target_type='lecture', target_id=lecture_id, channel_id=library_ch, message_id=sent_msg.message_id, is_pinned=1)
        except Exception as e:
            logger.warning('Failed to pin message: %s', e)
    subject_index_url = await index_manager.update_subject_index(bot, subject_id)
    await index_manager.update_department_combined_index(bot, dept_id)
    for st in shared_targets:
        st_sid, st_did = int(st['subject_id']), int(st['dept_id'])
        st_lid = await db.add_or_replace_lecture(db_path=config.database_path, subject_id=st_sid, content_kind=content_kind, item_number=item_number, file_id=file_id, content_type=content_type, message_id=sent_msg.message_id, post_url=post_url, title='')
        if st_lid:
            await register_message(db_path=config.database_path, entity_type='lecture', entity_id=st_lid, channel_id=library_ch, message_id=sent_msg.message_id, message_type=content_type)
            if mirrored_message_id: await register_message(db_path=config.database_path, entity_type='lecture', entity_id=st_lid, channel_id=main_ch, message_id=mirrored_message_id, message_type='summary_copy')
        try:
            await index_manager.update_subject_index(bot, st_sid)
            await index_manager.update_department_combined_index(bot, st_did)
        except Exception: pass
    if content_kind in ('summary', 'lab_summary'):
        try:
            from bot.services.exam_hub import sync_stage_course_bundles
            await sync_stage_course_bundles(bot, config.database_path, int(data.get('year') or 1), int(data.get('course') or 1))
        except Exception: pass
    try:
        await main_index_manager.sync_main_index(bot, force_recreate=False)
    except Exception:
        pass
    action_label = 'نشر صامت' if is_silent else 'نشر مع إشعار'
    if replace_mode:
        action_label = f'استبدال ملف ({action_label})'
    if is_pinned:
        action_label += ' [مثبت]'
    await log_admin_action(callback.from_user.id, callback.from_user.full_name, action_label, f'{subject_name} / {content_kind} #{item_number}')
    await state.clear()
    kind_prefix = 'Lec' if content_kind == 'lecture' else 'Lab' if content_kind == 'lab' else 'ملخص مختبر' if content_kind == 'lab_summary' else 'ملخص' if content_kind == 'summary' else 'مصدر'
    mode_text = '🔕 نُشر بصمت' if is_silent else '🔔 نُشر مع إشعار'
    pinned_text = ' • 📌 مثبت بالقناة' if is_pinned else ''
    success_text = f'✅ <b>تم النشر بنجاح ({mode_text}{pinned_text}) وتحديث الفهارس!</b>\n━━━━━━━━━━━━━━━━━━━━━\n• المادة: <b>{html.escape(subject_name)}</b>\n• الملف: <b>{kind_prefix} #{item_number}</b>\n\n🔗 <a href="{post_url}">عرض الأصل في قناة المكتبة</a>\n'
    if mirrored_message_id:
        main_url = build_post_url(
            main_ch,
            getattr(config, 'main_channel_username', None),
            mirrored_message_id,
        )
        success_text += f'🔗 <a href="{main_url}">عرض نسخة الملخص في القناة الرئيسية</a>\n'
    elif mirror_warning:
        success_text += '⚠️ تعذر نسخ الملخص إلى القناة الرئيسية؛ بقيت النسخة السابقة محفوظة إن كانت موجودة.\n'
    if subject_index_url:
        success_text += f'🔗 <a href="{subject_index_url}">عرض رسالة فهرس المادة</a>'
    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(success_text, reply_markup=publish_success_keyboard(post_url, subject_index_url), parse_mode='HTML', disable_web_page_preview=False)

@router.callback_query(PubNav.filter(F.action == 'cancel'))
async def cb_cancel_publish(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer('تم إلغاء النشر.')
    await state.clear()
    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text('❌ تم إلغاء عملية النشر.', reply_markup=cancel_admin_keyboard('panel'))

@router.callback_query(PublishStates.confirming_publish, PubNav.filter(F.action == 'share_menu'))
async def cb_publish_share_menu(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    data = await state.get_data()
    primary_dept_id = int(data.get('dept_id') or 0)
    primary_subj_name = str(data.get('subject_name') or '').strip()
    year, course = int(data.get('year') or 1), int(data.get('course') or 1)
    shared_targets = list(data.get('shared_targets') or [])
    departments = await db.get_departments(config.database_path)
    rows = [[InlineKeyboardButton(text=f"🔒 {data.get('dept_name')} — {primary_subj_name} (الأساسي)", callback_data='noop')]]
    for d in departments:
        did = int(d['id'])
        if did == primary_dept_id: continue
        subjs = await db.get_subjects_by_hierarchy(config.database_path, did, year, course)
        matched = next((s for s in subjs if s['name'].strip().lower() == primary_subj_name.lower()), None)
        chosen = next((t for t in shared_targets if int(t['dept_id']) == did), None)
        if chosen:
            rows.append([InlineKeyboardButton(text=f"✅ {d['name']} — {chosen['subject_name']}", callback_data=f"pubsh_rm:{did}")])
        elif matched:
            rows.append([InlineKeyboardButton(text=f"☑️ {d['name']} — {matched['name']}", callback_data=f"pubsh_add:{did}:{matched['id']}")])
        else:
            rows.append([InlineKeyboardButton(text=f"➕ {d['name']} (اختر مادة)", callback_data=f"pubsh_pick:{did}")])
    rows.append([InlineKeyboardButton(text='✅ اعتماد الأقسام والعودة للنشر', callback_data='pubsh_done')])
    if callback.message:
        await callback.message.edit_text("🌐 <b>حدد الأقسام المشتركة لنشر هذا الملف لها جميعاً في نفس الوقت:</b>", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode='HTML')

@router.callback_query(PublishStates.confirming_publish, F.data.startswith('pubsh_add:'))
async def cb_pubsh_add(callback: CallbackQuery, state: FSMContext) -> None:
    _, d_str, s_str = callback.data.split(':')
    did, sid = int(d_str), int(s_str)
    dept, subj = await db.get_department_by_id(config.database_path, did), await db.get_subject_by_id(config.database_path, sid)
    if dept and subj:
        data = await state.get_data()
        shared = [t for t in (data.get('shared_targets') or []) if int(t['dept_id']) != did]
        shared.append({'dept_id': did, 'dept_name': dept['name'], 'subject_id': sid, 'subject_name': subj['name']})
        await state.update_data(shared_targets=shared)
    await cb_publish_share_menu(callback, state)

@router.callback_query(PublishStates.confirming_publish, F.data.startswith('pubsh_rm:'))
async def cb_pubsh_rm(callback: CallbackQuery, state: FSMContext) -> None:
    did = int(callback.data.split(':')[1])
    data = await state.get_data()
    await state.update_data(shared_targets=[t for t in (data.get('shared_targets') or []) if int(t['dept_id']) != did])
    await cb_publish_share_menu(callback, state)

@router.callback_query(PublishStates.confirming_publish, F.data.startswith('pubsh_pick:'))
async def cb_pubsh_pick(callback: CallbackQuery, state: FSMContext) -> None:
    did = int(callback.data.split(':')[1])
    data = await state.get_data()
    subjs = await db.get_subjects_by_hierarchy(config.database_path, did, int(data.get('year') or 1), int(data.get('course') or 1))
    rows = [[InlineKeyboardButton(text=f"📚 {s['name']}", callback_data=f"pubsh_add:{did}:{s['id']}")] for s in subjs]
    rows.append([InlineKeyboardButton(text='‹ رجوع', callback_data=PubNav(action='share_menu').pack())])
    await callback.answer()
    if callback.message:
        await callback.message.edit_text("📘 <b>اختر المادة المقابلة من هذا القسم:</b>", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode='HTML')

@router.callback_query(PublishStates.confirming_publish, F.data == 'pubsh_done')
async def cb_pubsh_done(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer('تم اعتماد الأقسام المشتركة ✅')
    await show_confirmation_card(callback, state)
